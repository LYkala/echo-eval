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
import java.util.Iterator;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.UUID;
import java.util.concurrent.CompletionStage;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.SynchronousQueue;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;
import org.json.JSONArray;
import org.json.JSONObject;

/** Shares the existing assistant process. Each job uses only its private SDK session. */
public final class S50Batch extends Instrumentation {
    private static final String MODE = "echo_eval_background_fixed_rate_v2";
    private static final long LEASE_MS = 25_000;
    private static final int MAX_UNREPORTED_ROUNDS = 180;
    private final Bundle result = new Bundle();
    private volatile String phase = "setup";
    private Bundle args;
    private File control;
    private File status;
    private SessionApi sessions;
    private List<JSONObject> templates;
    private int timeout;
    private long intervalMs;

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
            publish(new JSONObject().put("state", "ready"));
            runLoop();
            ok = true;
        } catch (Throwable problem) {
            try {
                publish(new JSONObject().put("state", "error").put("failure", failureText(problem)));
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
        int interval = data.getInt("interval");
        intervalMs = interval * 1000L;
        JSONArray packets = data.getJSONArray("packets");
        if (interval < 1 || interval > 60 || timeout < 3 || timeout > 90 || packets.length() < 1 || packets.length() > 10) {
            throw new IllegalArgumentException("Invalid background interval, batch size or timeout");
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
        int launched = 0;
        long nextSend = 0;
        boolean wasActive = false;
        List<Batch> inFlight = new ArrayList<>();
        Map<Integer, JSONArray> completed = new TreeMap<>();
        Set<String> sessionIds = new HashSet<>();
        int workers = templates.size();
        ThreadPoolExecutor pool = new ThreadPoolExecutor(
                workers, workers, 0L, TimeUnit.MILLISECONDS, new SynchronousQueue<>());
        pool.prestartAllCoreThreads();
        phase = "fixed_rate_sending";
        try {
            while (true) {
                JSONObject command = command();
                boolean stop = command == null || command.getBoolean("stop");
                boolean active = !stop && command.getBoolean("active");
                int acknowledged = command == null ? 0 : command.getInt("acknowledged");
                boolean changed = completed.keySet().removeIf(round -> round <= acknowledged);
                long now = SystemClock.elapsedRealtime();
                for (Iterator<Batch> batches = inFlight.iterator(); batches.hasNext();) {
                    Batch batch = batches.next();
                    if (!active || now >= batch.deadline || batch.lanes.stream().allMatch(lane -> lane.terminal)) {
                        completed.put(batch.round, batch.finish(!active, sessionIds));
                        batches.remove();
                        changed = true;
                    }
                }
                if (active && (!wasActive || now >= nextSend)) {
                    if (launched - acknowledged >= MAX_UNREPORTED_ROUNDS) {
                        throw new IllegalStateException("Background telemetry was not acknowledged");
                    }
                    // Advance from the time of this tick, without replaying missed ticks in a burst.
                    nextSend = now + intervalMs;
                    Batch batch = new Batch(++launched, now + timeout * 1000L);
                    inFlight.add(batch);
                    batch.send(pool, sessionIds);
                    changed = true;
                }
                wasActive = active;
                if (changed || stop) {
                    JSONArray batches = new JSONArray();
                    for (int round = acknowledged + 1; completed.containsKey(round); round++) {
                        batches.put(new JSONObject().put("round", round).put("outcomes", completed.get(round)));
                    }
                    publish(new JSONObject().put("state", stop ? "ended" : "running")
                            .put("launched", launched).put("batches", batches));
                }
                if (stop) return;
                SystemClock.sleep(active ? Math.max(1, Math.min(50, nextSend - SystemClock.elapsedRealtime())) : 50);
            }
        } finally {
            for (Batch batch : inFlight) batch.finish(true, sessionIds);
            pool.shutdownNow();
        }
    }

    private final class Batch {
        final int round;
        final long deadline;
        final List<Lane> lanes = new ArrayList<>();

        Batch(int round, long deadline) throws Exception {
            this.round = round;
            this.deadline = deadline;
            for (JSONObject packet : templates) lanes.add(new Lane(packet));
        }

        void send(ThreadPoolExecutor pool, Set<String> sessionIds) {
            // The SDK reserves sessions sequentially. Only the writes use parallel workers.
            for (Lane lane : lanes) lane.reserve(sessionIds);
            for (Lane lane : lanes) {
                if (lane.terminal) continue;
                try {
                    pool.execute(lane::send);
                } catch (RejectedExecutionException error) {
                    // Do not queue writes behind a blocked SDK call and send stale traffic later.
                    lane.fail("tool_error");
                }
            }
        }

        JSONArray finish(boolean cancelled, Set<String> sessionIds) {
            JSONArray result = new JSONArray();
            for (Lane lane : lanes) result.put(lane.close(cancelled, sessionIds));
            return result;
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
            if (id == null || cancelled || terminal) return;
            try {
                if (!sessions.sendMessage(id, request)) fail("no_tx");
            } catch (RuntimeException error) {
                fail("tool_error");
            }
        }

        synchronized void fail(String value) {
            if (cancelled || terminal) return;
            outcome = value;
            terminal = true;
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

        String close(boolean interrupted, Set<String> sessionIds) {
            String id;
            String result;
            synchronized (this) {
                result = interrupted && !terminal && !"output".equals(outcome) ? "cancelled" : outcome;
                cancelled = true;
                id = session;
                session = null;
            }
            if (id != null && !id.isEmpty()) {
                try { sessions.destroySession(id); } catch (RuntimeException ignored) { }
                finally { sessionIds.remove(id); }
            }
            return result;
        }
    }

    private JSONObject command() throws Exception {
        if (!control.isFile() || System.currentTimeMillis() - control.lastModified() > LEASE_MS) return null;
        return new JSONObject(read(control));
    }

    private String read(File file) throws Exception {
        return new String(Files.readAllBytes(file.toPath()), StandardCharsets.UTF_8);
    }

    private void publish(JSONObject data) throws Exception {
        if (status == null) return;
        data.put("phase", phase);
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
