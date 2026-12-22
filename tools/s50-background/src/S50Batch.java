package com.huawei.aisf.s50batch;

import android.app.Activity;
import android.app.Instrumentation;
import android.content.pm.ApplicationInfo;
import android.os.Bundle;
import android.os.SystemClock;
import com.huawei.aisf.text.api.SessionApi;
import com.huawei.aisf.text.api.SessionEvent;
import com.huawei.aisf.text.api.bean.SessionRequest;
import com.huawei.aisf.voiceassistant.application.ObservationApplication;
import com.huawei.aisf.voiceassistant.runtime.VoiceRuntimeHost;
import java.io.File;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.StandardCopyOption;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.CompletionStage;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;
import org.json.JSONArray;
import org.json.JSONObject;

/** Shares the existing assistant process. Each job uses only its private SDK session. */
public final class S50Batch extends Instrumentation {
    private static final String MODE = "echo_eval_background_v1";
    private static final long LEASE_MS = 25_000;
    private final Bundle result = new Bundle();
    private volatile String phase = "setup";
    private Bundle args;
    private File control;
    private File status;
    private SessionApi sessions;
    private List<JSONObject> templates;
    private int timeout;

    @Override public void onCreate(Bundle options) {
        super.onCreate(options);
        args = options;
        start();
    }

    @Override public void onStart() {
        boolean ok = false;
        try {
            setup();
            connect();
            publish("ready", 0, null, null);
            runLoop();
            ok = true;
        } catch (Throwable problem) {
            try {
                publish("error", 0, null, problem);
            } catch (Exception ignored) {
                // Instrumentation still returns the safe diagnostic below.
            }
            result.putString("failure", failureText(problem));
        } finally {
            result.putString("phase", phase);
            result.putString("ok", String.valueOf(ok));
            finish(ok ? Activity.RESULT_OK : Activity.RESULT_CANCELED, result);
        }
    }

    private void setup() throws Exception {
        String run = args.getString("run", "");
        if (!MODE.equals(args.getString("mode")) || !run.matches("[a-f0-9]{24}") ||
                (getTargetContext().getApplicationInfo().flags & ApplicationInfo.FLAG_DEBUGGABLE) == 0) {
            throw new IllegalArgumentException("Invalid background test setup");
        }
        File cache = getTargetContext().getCacheDir();
        String prefix = "echo-bg-" + run;
        control = new File(cache, prefix + ".ctl");
        status = new File(cache, prefix + ".out");
        File input = new File(cache, prefix + ".in");
        if (!input.isFile() || input.length() > 10_000_000 || status.exists()) {
            throw new IllegalArgumentException("Invalid background input file");
        }
        JSONObject data = new JSONObject(read(input));
        timeout = data.getInt("timeout");
        JSONArray packets = data.getJSONArray("packets");
        if (timeout < 3 || timeout > 90 || packets.length() < 1 || packets.length() > 10) {
            throw new IllegalArgumentException("Invalid background batch size or timeout");
        }
        templates = new ArrayList<>();
        for (int i = 0; i < packets.length(); i++) {
            JSONObject packet = packets.getJSONObject(i);
            String object = packet.getString("UserInputObject");
            if (!"TaskAssignment".equals(packet.getString("MessageType")) ||
                    !"33".equals(packet.getString("UserIntent")) ||
                    packet.getString("UserInputText").trim().isEmpty() ||
                    object.getBytes(StandardCharsets.UTF_8).length > 950_000 ||
                    new JSONObject(object).getInt("code") != 200101) {
                throw new IllegalArgumentException("Invalid background sample");
            }
            templates.add(packet);
        }
    }

    private void connect() throws Throwable {
        phase = "assistant_get_host";
        ObservationApplication app = (ObservationApplication) getTargetContext().getApplicationContext();
        VoiceRuntimeHost host = app.voice();
        AtomicReference<Throwable> startup = new AtomicReference<>();
        AtomicReference<Throwable> connection = new AtomicReference<>();
        runOnMainSync(() -> {
            try {
                phase = "assistant_acquire_runtime";
                if (host.runtime == null) host.acquireLive(null);
                phase = "assistant_connect_for_wake";
                CompletionStage<?> future = host.connectForWake();
                if (future != null) future.whenComplete((value, error) -> {
                    if (error != null) connection.set(error);
                });
            } catch (Throwable error) {
                startup.set(error);
            }
        });
        if (startup.get() != null) throw startup.get();
        phase = "assistant_get_sessions";
        sessions = host.runtime.sessions();
        phase = "assistant_wait_online";
        long deadline = SystemClock.elapsedRealtime() + 25_000;
        while (!sessions.isOnline()) {
            if (connection.get() != null) throw connection.get();
            if (SystemClock.elapsedRealtime() >= deadline) throw new IllegalStateException("SDK did not become online");
            SystemClock.sleep(50);
        }
    }

    private void runLoop() throws Exception {
        int last = 0;
        ExecutorService pool = Executors.newFixedThreadPool(templates.size());
        try {
            while (true) {
                phase = "waiting_for_round";
                int requested = command();
                if (requested < 0) return;
                if (requested > last) {
                    phase = "background_round";
                    JSONArray outcomes = runRound(pool, requested);
                    publish("batch", requested, outcomes, null);
                    last = requested;
                }
                SystemClock.sleep(150);
            }
        } finally {
            pool.shutdownNow();
        }
    }

    private JSONArray runRound(ExecutorService pool, int round) throws Exception {
        List<Lane> lanes = new ArrayList<>();
        for (JSONObject packet : templates) lanes.add(new Lane(packet));
        Set<String> sessionIds = new HashSet<>();
        CountDownLatch ready = new CountDownLatch(lanes.size());
        CountDownLatch start = new CountDownLatch(1);
        try {
            // Match the SDK tool's lifecycle: reserve sessions in sequence, then send in parallel.
            for (Lane lane : lanes) {
                lane.reserve(sessionIds);
                pool.submit(() -> {
                    ready.countDown();
                    try {
                        start.await();
                        if (!lane.cancelled && !lane.terminal) lane.send();
                    } catch (InterruptedException error) {
                        Thread.currentThread().interrupt();
                    }
                });
            }
            if (!ready.await(4, TimeUnit.SECONDS)) throw new IllegalStateException("Background workers did not start");
            if (command() != round) {
                for (Lane lane : lanes) lane.close();
            }
            long deadline = SystemClock.elapsedRealtime() + timeout * 1000L;
            start.countDown();
            boolean cancelled = false;
            while (lanes.stream().anyMatch(lane -> !lane.terminal) && SystemClock.elapsedRealtime() < deadline) {
                if (command() != round) {
                    cancelled = true;
                    break;
                }
                SystemClock.sleep(100);
            }
            JSONArray result = new JSONArray();
            for (Lane lane : lanes) result.put(cancelled && !lane.terminal ? "cancelled" : lane.outcome);
            return result;
        } finally {
            for (Lane lane : lanes) lane.close();
            start.countDown();
        }
    }

    private final class Lane {
        final SessionRequest request;
        volatile boolean cancelled;
        volatile boolean terminal;
        volatile String outcome = "timeout";
        private volatile String session;

        Lane(JSONObject packet) throws Exception {
            String trace = UUID.randomUUID().toString().replace("-", "");
            request = new SessionRequest.Builder().text(packet.getString("UserInputText")).agent("")
                    .objectJson(packet.getString("UserInputObject"))
                    .headerOverrides(Collections.singletonMap("traceparent",
                        "00-" + trace + "-" + UUID.randomUUID().toString().replace("-", "").substring(0, 16) + "-01"))
                    .dataOverrides(Collections.singletonMap("UserIntent", "33")).build();
        }

        void reserve(Set<String> sessionIds) {
            try {
                String id = sessions.createPrivateSession(this::receive, true);
                if (id == null || id.isEmpty() || !sessionIds.add(id)) {
                    outcome = "no_tx";
                    terminal = true;
                } else {
                    session = id;
                }
            } catch (RuntimeException error) {
                outcome = "tool_error";
                terminal = true;
            }
        }

        void send() {
            String id = session;
            if (id == null) return;
            try {
                if (!sessions.sendMessage(id, request)) {
                    outcome = "no_tx";
                    terminal = true;
                }
            } catch (RuntimeException error) {
                outcome = "tool_error";
                terminal = true;
            }
        }

        synchronized void receive(SessionEvent event) {
            if (cancelled || terminal || session == null || event.session == null ||
                    !session.equals(event.session.sessionId)) return;
            switch (event.type) {
                case NOTIFY:
                    if (event.code == 200101) outcome = "output";
                    break;
                case COMPLETE:
                    if (event.code != 0) outcome = "rejected";
                    else if (!"output".equals(outcome)) outcome = "completed";
                    terminal = true;
                    break;
                case ERROR: case CANCELLED: case CLOSED:
                    if (!"output".equals(outcome)) outcome = "rejected";
                    terminal = true;
                    break;
                default:
                    break;
            }
        }

        void close() {
            String id;
            synchronized (this) {
                cancelled = true;
                id = session;
                session = null;
            }
            if (id != null && !id.isEmpty()) {
                try { sessions.destroySession(id); } catch (RuntimeException ignored) { }
            }
        }
    }

    private int command() throws Exception {
        if (!control.isFile() || System.currentTimeMillis() - control.lastModified() > LEASE_MS) return -1;
        return new JSONObject(read(control)).getInt("round");
    }

    private String read(File file) throws Exception {
        return new String(Files.readAllBytes(file.toPath()), StandardCharsets.UTF_8);
    }

    private void publish(String state, int round, JSONArray outcomes, Throwable problem) throws Exception {
        if (status == null) return;
        JSONObject data = new JSONObject().put("state", state).put("phase", phase).put("round", round);
        if (outcomes != null) data.put("outcomes", outcomes);
        if (problem != null) data.put("failure", failureText(problem));
        File temp = new File(status.getParentFile(), status.getName() + ".tmp");
        Files.write(temp.toPath(), data.toString().getBytes(StandardCharsets.UTF_8));
        Files.move(temp.toPath(), status.toPath(), StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING);
    }

    private static String failureText(Throwable problem) {
        StringBuilder summary = new StringBuilder();
        for (int depth = 0; problem != null && depth < 4; depth++, problem = problem.getCause()) {
            if (depth > 0) summary.append(" <- ");
            summary.append(problem.getClass().getSimpleName());
            StackTraceElement[] stack = problem.getStackTrace();
            if (stack.length > 0) summary.append(" at ").append(stack[0]);
        }
        return summary.toString();
    }
}
