import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { symlink } from "node:fs/promises";
import { createHash } from "node:crypto";
import { mkdir, mkdtemp, readFile, readdir, rm, writeFile } from "node:fs/promises";
import { readFileSync } from "node:fs";
import { registerHooks, stripTypeScriptTypes } from "node:module";
import { tmpdir } from "node:os";
import path from "node:path";
import { test } from "node:test";

const hooks = registerHooks({
  // The runs route also loads JobHistoryError, which uses a TS parameter property.
  load(url, context, next) {
    if (!url.endsWith("/lib/job-history.ts")) return next(url, context);
    const source = stripTypeScriptTypes(readFileSync(new URL(url), "utf8"), { mode: "transform" });
    return { format: "module", source, shortCircuit: true };
  },
  resolve(specifier, context, next) {
    if (specifier === "next/server") return next("next/server.js", context);
    if (specifier.startsWith("@/")) return next(new URL("../src/" + specifier.slice(2) + ".ts", import.meta.url).href, context);
    return next(context.parentURL?.endsWith(".ts") && /^\.\/[\w-]+$/.test(specifier)
      ? specifier + ".ts" : specifier, context);
  },
});
const { POST, GET: download } = await import("../src/app/api/agent/route.ts");
const apkLibrary = await import("../src/app/api/s50-releases/route.ts");
const updates = await import("../src/app/api/assistant-update/route.ts");
const agentConfig = await import("../src/app/api/config/agent/route.ts");
const { updateDir, lastUpdate, maxApkBytes } = await import("../src/lib/assistant-update.ts");
const runs = await import("../src/app/api/runs/route.ts");
const dialogueDatasets = await import("../src/app/api/datasets/dialogue/route.ts");
const runControl = await import("../src/app/api/runs/[id]/route.ts");
const { nextBeijingStart } = await import("../src/lib/run-schedule.ts");
const reruns = await import("../src/app/api/runs/[id]/rerun/route.ts");
const history = await import("../src/app/api/runs/[id]/history/route.ts");
const { datasetsRoot, webDataRoot } = await import("../src/lib/paths.ts");
const { queueAgentEnvCheck } = await import("../src/lib/agent-env-check.ts");
const { createCloudAgent } = await import("../src/lib/cloud-agent-config.ts");
const { cancelJob, jobDir, listJobSummaryPage, readJob, setJobPaused, writeJob } = await import("../src/lib/jobs.ts");
const { completedMetricKey } = await import("../src/lib/job-metric-snapshots.ts");
const { parseRunListQuery, runListHref } = await import("../src/lib/run-list-query.ts");
hooks.deregister();

async function connect(agentId) {
  const { token } = createCloudAgent(agentId, agentId);
  const headers = {
    authorization: "Bearer " + token,
    "x-echo-agent": agentId,
    "x-echo-agent-connection": "test:" + agentId,
    "x-echo-agent-bridge-key": process.env.ECHO_EVAL_AGENT_BRIDGE_KEY,
  };
  async function post(action, data = {}, status = 200) {
    const response = await POST(new Request("http://localhost/api/agent", {
      method: "POST", headers, body: JSON.stringify({ action, deviceOk: true, voiceBatch: true, ...data }),
    }));
    assert.equal(response.status, status, agentId + ": " + action);
    return response.json();
  }
  await post("socket-connect");
  await post("heartbeat");
  post.apk = (job, claim) => download(new Request("http://localhost/api/agent?" +
    new URLSearchParams({ kind: "assistant-apk", job, claim }), { headers }));
  post.noise = (job, name) => download(new Request("http://localhost/api/agent?" +
    new URLSearchParams({kind:"dialogue-noise",job:job.id,claim:job.claimId,name}),{headers}));
  post.fixture = (job, claim, name) => download(new Request("http://localhost/api/agent?" +
    new URLSearchParams({kind:"s50-release",job,claim,name}),{headers}));
  return post;
}

async function queue(id, targetAgentId, taskType) {
  const datasetSourcePath = path.join(jobDir(id), taskType === "dialogue-voice" ? "dataset.zip" : "dataset.xlsx");
  writeJob({
    id, datasetSourcePath, taskType, createdAt: new Date().toISOString(), pauseSupported: true,
    backend: "mock", status: "queued", results: [], remote: { attempt: 1, targetAgentId },
  });
  await writeFile(datasetSourcePath, "");
}

async function devices(t) {
  const root = await mkdtemp(path.join(tmpdir(), "echo-agent-dispatch-"));
  const before = { ...process.env };
  t.after(async () => {
    process.env = before;
    await rm(root, { recursive: true, force: true, maxRetries: 3 });
  });
  Object.assign(process.env, {
    ECHO_EVAL_ROOT: root, ECHO_EVAL_MODE: "cloud", ECHO_EVAL_AGENT_SERVER_ID: "test", ECHO_EVAL_AGENT_BRIDGE_KEY: "test",
  });
  const a = await connect("s50-a");
  const b = await connect("s50-b");
  return { a, b };
}

async function dataset(id) {
  const dir = path.join(datasetsRoot(), id);
  const filename = id === "dialogue-voice" ? "dataset.zip" : "dataset.csv";
  await mkdir(dir, { recursive: true });
  await writeFile(path.join(dir, filename), "test");
  await writeFile(path.join(dir, "meta.json"), JSON.stringify({ id, name: id, kind: id, filename }));
}

const url = "http://localhost/api/runs";
const request = body => new Request(url, { method: "POST", body: JSON.stringify(body) });
const start = (agentId, datasetId = "sec-control") => runs.POST(request({
  agentId, datasetId, backend: "mock", params: { use_text_interface: true },
}));
const rerun = id => reruns.POST(request({ mode: "case", caseId: "one" }), { params: Promise.resolve({ id }) });
const active = async (agentId, id = "") => (await runs.GET(
  new Request(url + "?" + new URLSearchParams({ view: "active", agentId, id })),
)).json();

test("task list paginates after filtering and only loads current-page metrics", async t => {
  await devices(t);
  const idAt = number => `job_${String(number).padStart(2, "0")}`;
  const saved = new Map();
  for (let number = 1; number <= 25; number++) {
    const id = idAt(number);
    const job = {
      id, datasetName: id, createdAt: new Date(Date.UTC(2024, 0, number)).toISOString(),
      taskType: number === 25 ? "agent-task" : number % 2 === 0 ? "dialogue-voice" : "sec-control",
      results: [], status: number === 1 ? "scheduled" : "passed",
      remote: { attempt: 1, targetAgentId: "s50-a" },
      ...(number === 1 ? { scheduledAt: "2024-01-01T00:00:00Z" } : {}),
    };
    saved.set(id, job);
    await mkdir(jobDir(id), { recursive: true });
    await writeFile(path.join(jobDir(id), "job.json"), JSON.stringify(job));
  }

  const first = listJobSummaryPage(parseRunListQuery({}));
  assert.equal(first.total, 24);
  assert.equal(first.totalPages, 3);
  assert.deepEqual(first.items.map(item => item.id), [24, 23, 22, 21, 20, 19, 18, 17, 16, 15].map(idAt));
  const lastDialoguePage = listJobSummaryPage(parseRunListQuery({ label: "dialogue-voice", page: "99" }));
  assert.equal(lastDialoguePage.page, 2);
  assert.equal(lastDialoguePage.total, 12);
  assert.deepEqual(lastDialoguePage.items.map(item => item.id), [4, 2].map(idAt));
  assert.equal(runListHref(parseRunListQuery({ label: "sec-control", pageSize: "20", page: "2" })),
    "/runs?label=sec-control&pageSize=20&page=2");
  assert.deepEqual(parseRunListQuery({ label: "invalid", page: ["1", "2"], pageSize: "999" }),
    {label: "all", page: 1, pageSize: 10});

  const selected = idAt(23);
  await writeFile(path.join(jobDir(selected), "metrics-path-latency.json"), JSON.stringify({
    key: completedMetricKey(saved.get(selected), "path-latency"), value: { fast: { count: 0 } },
  }));
  // A missed appointment would be rewritten if this unrelated job were hydrated.
  const oldId = idAt(1);
  const metric = (view, ids) => runs.GET(new Request(url + "?" + new URLSearchParams({view, ids})));
  assert.deepEqual(await (await metric("path-latency", selected)).json(), {items:{[selected]:{fast:{count:0}}}});
  assert.deepEqual(await (await metric("media-bytes", "")).json(), {items:{}});
  assert.deepEqual(await (await metric("utterance-success", "job_absent")).json(), {items:{}});
  assert.equal((await metric("media-bytes", "../job_01")).status, 400);
  assert.equal((await metric("path-latency", Array(101).fill(selected).join(","))).status, 400);
  assert.equal(JSON.parse(await readFile(path.join(jobDir(oldId), "job.json"), "utf8")).status, "scheduled");
  const largerPage = listJobSummaryPage(parseRunListQuery({ pageSize: "20", page: "2" }));
  assert.deepEqual(largerPage.items.map(item => item.id), [4, 3, 2, 1].map(idAt));
  assert.equal(largerPage.items.at(-1).status, "error");
});

const capability = { s50Ip: "192.168.8.100", assistantUpdateSupported: true };
const apk = Buffer.concat([Buffer.from("504b0304", "hex"), Buffer.alloc(90000, 1)]);
function adminHeaders() {
  Object.assign(process.env, {
    ECHO_EVAL_WEB_USER: "test-admin", ECHO_EVAL_WEB_PASSWORD: "a-long-test-password", ECHO_EVAL_PUBLIC_ORIGIN: "http://localhost",
  });
  return { authorization: "Basic " + btoa("test-admin:a-long-test-password"), origin: "http://localhost" };
}
const upload = (params = {}, body = apk, headers = {}) => updates.POST(
  new Request("http://localhost/api/assistant-update?" + new URLSearchParams({
    agentId: "s50-a", name: "语音助手.apk", s50Ip: capability.s50Ip, ...params,
  }), {
    method: "POST", body, duplex: "half",
    headers: { ...adminHeaders(), "content-type": "application/vnd.android.package-archive", ...headers },
  }),
);
const pendingFiles = async () => (await readdir(updateDir())).filter(name => name.endsWith(".apk"));

test("assistant APK is exclusive to the selected S50 and cannot be installed twice", async t => {
  const { a, b } = await devices(t);
  await dataset("sec-control");
  await a("heartbeat", capability);
  await b("heartbeat", { ...capability, s50Ip: "192.168.8.101" });
  const result = await upload();
  assert.equal(result.status, 201);
  const { item } = await result.json();
  assert.equal(item.status, "queued");
  assert.equal((await upload()).status, 409);
  assert.equal((await start("s50-a")).status, 409);
  assert.equal((await a("signal")).assistantUpdateId, item.id);
  assert.equal((await b("signal")).assistantUpdateId, undefined);
  assert.equal((await b("assistant-claim", { id: item.id })).update, null);
  const { update } = await a("assistant-claim", { id: item.id });
  const { id, claimId } = update;
  assert.equal(update.sha256, createHash("sha256").update(apk).digest("hex"));
  assert.equal(update.s50Ip, capability.s50Ip);
  assert.equal((await a("assistant-claim", { id })).update, null);
  assert.equal((await b.apk(id, claimId)).status, 409);
  assert.equal((await a.apk(id, "other")).status, 409);
  assert.deepEqual(Buffer.from(await (await a.apk(id, claimId)).arrayBuffer()), apk);
  const receipt = { id, claimId, status: "completed", message: "安装成功，当前版本 2.0" };
  assert.equal((await a("assistant-finish", receipt)).ok, false);
  assert.equal((await a("assistant-install", { id, claimId })).ok, true);
  assert.equal((await a("assistant-install", { id, claimId })).ok, false);
  assert.deepEqual(await pendingFiles(), []);
  assert.equal((await a.apk(id, claimId)).status, 409);
  assert.equal((await b("assistant-finish", receipt)).ok, false);
  await a("socket-disconnect");
  assert.equal(lastUpdate("s50-a").status, "installing");
  await a("socket-connect");
  await a("heartbeat", capability);
  assert.equal((await a("signal")).assistantUpdateId, undefined);
  assert.equal((await a("assistant-finish", receipt)).ok, true);
  assert.equal((await a("assistant-finish", receipt)).ok, true);
  const config = await agentConfig.GET(new Request("http://localhost/api/config/agent", { headers: adminHeaders() }));
  const state = (await config.json()).items.find(agent => agent.agentId === "s50-a");
  assert.equal(state.assistantUpdateSupported, true);
  assert.equal(state.assistantUpdate.message, receipt.message);
  assert.equal(state.assistantUpdate.status, "completed");
  assert.equal(state.assistantUpdate.s50Ip, capability.s50Ip);
  assert.equal(state.assistantUpdate.claimId, undefined);
  assert.equal((await start("s50-a")).status, 200);
  assert.equal((await upload()).status, 409);
});

test("assistant upload checks credentials, agent capability, target, APK format and cleanup after disconnection", async t => {
  const { a } = await devices(t);
  assert.equal((await upload({}, apk, { authorization: "" })).status, 401);
  assert.equal((await upload({}, apk, { origin: "https://other.invalid" })).status, 403);
  assert.equal((await upload()).status, 409);
  await a("heartbeat", capability);
  assert.equal((await upload({ s50Ip: "192.168.8.101" })).status, 409);
  assert.equal((await upload({ name: "../x.apk" })).status, 400);
  assert.equal((await upload({ name: "x.exe" })).status, 400);
  assert.equal((await upload({}, apk, { "content-length": String(maxApkBytes + 1) })).status, 413);
  assert.equal((await upload({}, Buffer.alloc(99))).status, 400);
  assert.deepEqual(await pendingFiles(), []);
  const { item } = await (await upload()).json();
  const { update } = await a("assistant-claim", { id: item.id });
  await a("heartbeat", { ...capability, s50Ip: "192.168.8.101" });
  assert.equal((await a("assistant-install", update)).ok, false);
  await a("socket-disconnect");
  assert.equal(lastUpdate("s50-a").status, "failed");
  assert.deepEqual(await pendingFiles(), []);
  assert.equal((await upload()).status, 409);
});

test("an unclaimed APK expires, while a missing installation receipt needs manual verification", async t => {
  const { a, b } = await devices(t);
  await a("heartbeat", capability);
  await b("heartbeat", capability);
  queueAgentEnvCheck("s50-b", "test:s50-b");
  assert.equal((await upload({ agentId: "s50-b" })).status, 409);
  assert.equal((await upload()).status, 201);
  const advance = ms => {
    const now = Date.now();
    const clock = t.mock.method(Date, "now", () => now + ms);
    try { return lastUpdate("s50-a"); }
    finally { clock.mock.restore(); }
  };
  assert.equal(advance(61000).status, "failed");
  assert.deepEqual(await pendingFiles(), []);
  const { item } = await (await upload()).json();
  const { update } = await a("assistant-claim", { id: item.id });
  assert.equal((await a("assistant-install", update)).ok, true);
  assert.equal(advance(211000).status, "unknown");
  assert.equal((await a("assistant-install", update)).ok, false);
  assert.equal((await a("assistant-finish", { ...update, status: "completed", message: "ok" })).ok, true);
  assert.equal(lastUpdate("s50-a").status, "completed");
});

test("an overlapping test started during an APK upload prevents the update", async t => {
  const { a } = await devices(t);
  await dataset("sec-control");
  await a("heartbeat", capability);
  const body = new ReadableStream({
    async pull(controller) {
      assert.equal((await start("s50-a")).status, 200);
      controller.enqueue(apk);
      controller.close();
    },
  }, { highWaterMark: 0 });
  assert.equal((await upload({}, body)).status, 409);
  assert.deepEqual(await pendingFiles(), []);
  assert.equal(lastUpdate("s50-a"), null);
});

test("queued, paused and stopping runs reserve only their device, including reruns and simultaneous submissions", async t => {
  const { a, b } = await devices(t);
  await dataset("dialogue-voice");
  await dataset("sec-control");
  const submissions = await Promise.all([start("s50-a", "dialogue-voice"), start("s50-a", "dialogue-voice")]);
  assert.deepEqual(submissions.map(res => res.status).sort(), [200, 409]);
  const first = await submissions.find(res => res.ok).json();
  assert.equal((await active("s50-a")).job.id, first.id);
  assert.equal((await active("s50-b", first.id)).job, null);
  assert.equal((await start("s50-a")).status, 409);
  const claim = (await a("claim")).job;
  setJobPaused(first.id, true);
  assert.equal((await start("s50-a")).status, 409);
  const second = await (await start("s50-b")).json();
  assert.equal((await active("s50-b", first.id)).job.id, second.id);
  assert.equal((await b("claim")).job.id, second.id);
  cancelJob(first.id);
  assert.equal((await start("s50-a")).status, 409);
  await a("finish", { id: first.id, claimId: claim.claimId, stopped: true });
  const next = await (await start("s50-a")).json();
  assert.equal((await rerun(first.id)).status, 409);
  assert.equal(readJob(first.id).remote.attempt, 1);
  cancelJob(next.id);
  assert.equal((await rerun(first.id)).status, 200);
  assert.equal((await active("s50-a")).job.remote.attempt, 2);
  assert.equal((await active("s50-b")).job.status, "running");
});

test("confirmations and disconnected states are independent for two resumable runs", async t => {
  const { a, b } = await devices(t);
  await dataset("sec-control");
  for (const agentId of ["s50-a", "s50-b"]) assert.equal((await start(agentId)).status, 200);
  const left = (await a("claim", { resumableRun: true })).job;
  const right = (await b("claim", { resumableRun: true })).job;
  await a("confirm-run", left);
  await b("confirm-run", right);
  assert.equal(readJob(left.id).recoveryState, undefined);
  assert.equal(readJob(right.id).recoveryState, undefined);
  await a("socket-disconnect");
  assert.equal(readJob(left.id).recoveryState, "waiting_agent");
  assert.equal(readJob(right.id).recoveryState, undefined);
  assert.equal((await b("signal")).jobId, right.id);
  assert.equal((await start("s50-b")).status, 409);
});

test("pending environment check reserves its own device and surfaces the reason", async t => {
  await devices(t);
  await dataset("sec-control");
  queueAgentEnvCheck("s50-a", "test:s50-a");
  const check = await active("s50-a");
  assert.equal(check.busy, true);
  assert.match(check.reason, /环境/);
  assert.equal((await start("s50-a")).status, 409);
  assert.equal((await start("s50-b")).status, 200);
});

test("Agents run dialogue and sec-control together, but claim and control only their own jobs", async t => {
  const { a, b } = await devices(t);
  await queue("job_a", "s50-a", "dialogue-voice");
  assert.equal((await b("signal")).ready, false);
  assert.equal((await b("claim")).job, null);
  const first = (await a("claim")).job;
  assert.equal(first.id, "job_a");
  await queue("job_b", "s50-b", "sec-control");
  assert.deepEqual(await b("signal"), { ready: true, command: null });
  const claims = await Promise.all([b("claim"), b("claim")]);
  const second = claims.find(result => result.job)?.job;
  assert.equal(second.id, "job_b");
  assert.deepEqual(claims.find(result => !result.job), { job: null, blocked: "job_b" });
  assert.equal((await a("recover")).job.claimId, first.claimId);
  assert.equal((await b("recover")).job.claimId, second.claimId);

  setJobPaused(first.id, true);
  assert.deepEqual(await a("signal"), { ready: false, jobId: first.id, command: "pause" });
  assert.deepEqual(await b("signal"), { ready: false, jobId: second.id, command: null });
  assert.equal((await b("progress", { id: first.id, claimId: first.claimId }, 409)).code, "claim_lost");
  assert.equal((await b("progress", { id: second.id, claimId: second.claimId })).command, null);
  setJobPaused(first.id, false);
  assert.equal((await a("signal")).command, null);
  cancelJob(first.id);
  assert.equal((await a("signal")).command, "stop");
  assert.equal((await b("signal")).command, null);
  await a("finish", { id: first.id, claimId: first.claimId, stopped: true });
  assert.equal(readJob(first.id).status, "cancelled");
  assert.equal(readJob(second.id).status, "running");
  await queue("job_next", "s50-a", "sec-control");
  assert.equal((await a("claim")).job.id, "job_next");
  assert.equal((await b("signal")).jobId, second.id);
});

function resolveStop(job, action, attempt = job.attempt) {
  return runControl.PATCH(new Request(url + "/" + job.id, {
    method: "PATCH", body: JSON.stringify({ action, attempt }),
  }), { params: Promise.resolve({ id: job.id }) });
}

test("a timed-out stop can end the cloud run while its Agent finishes and protects the device", async t => {
  t.mock.timers.enable({ apis: ["Date"], now: Date.parse("2026-12-23T10:00:00Z") });
  const { a, b } = await devices(t);
  await dataset("sec-control");
  await queue("job_stop", "s50-a", "sec-control");
  await queue("job_other", "s50-b", "sec-control");
  const { job } = await a("claim", { resumableRun: true });
  const claim = { id: job.id, claimId: job.claimId, attempt: job.attempt };

  const stop = cancelJob(job.id);
  assert.equal(stop.recoveryState, "stop_pending");
  assert.equal((await resolveStop(job, "force-stop")).status, 409);
  t.mock.timers.tick(60_000);
  assert.equal(cancelJob(job.id).remote.stopRequestedAt, stop.remote.stopRequestedAt);
  assert.equal(readJob(job.id).recoveryState, "stop_timeout");
  assert.equal((await resolveStop(job, "force-stop", job.attempt + 1)).status, 409);

  await a("socket-disconnect");
  const response = await resolveStop(job, "force-stop");
  assert.equal(response.status, 200);
  const forced = await response.json();
  assert.equal(forced.status, "cancelled");
  assert.equal(forced.recoveryState, "forced_stop_pending");
  assert.equal(completedMetricKey(forced, "case-success"), undefined);
  assert.equal((await b("claim")).job.id, "job_other");

  await a("socket-connect");
  await a("heartbeat");
  assert.match((await active("s50-a")).reason, /强制停止/);
  assert.equal((await start("s50-a")).status, 409);
  assert.equal((await rerun(job.id)).status, 409);
  assert.equal((await history.DELETE(new Request(url + "/" + job.id + "/history", { method: "DELETE" }),
    { params: Promise.resolve({ id: job.id }) })).status, 409);
  assert.equal((await a("signal")).command, "stop");
  assert.equal((await a("claim")).blocked, job.id);
  assert.equal((await a("recover")).job.claimId, job.claimId);
  assert.equal((await a("confirm-run", claim)).command, "stop");
  const result = { case_id: "one", name: "已完成", passed: true };
  assert.equal((await a("progress", { ...claim, results: [result] })).command, "stop");
  assert.equal(readJob(job.id).results[0].case_id, result.case_id);

  await a("finish", { ...claim, exitCode: 0 });
  const ended = readJob(job.id);
  assert.equal(ended.status, "cancelled");
  assert.equal(ended.finishedAt, forced.finishedAt);
  assert.equal(ended.recoveryState, undefined);
  assert.ok(completedMetricKey(ended, "case-success"));
  assert.equal((await a("recover")).job, null);
  assert.equal((await start("s50-a")).status, 200);
  await a("finish", { ...claim, exitCode: 0 }); // A retried receipt is harmless.
});

test("an operator can release a forced stop from an older run after checking the device", async t => {
  const { a, b } = await devices(t);
  await queue("job_oldstop", "s50-a", "sec-control");
  const { job } = await a("claim");
  const stop = cancelJob(job.id);
  delete stop.remote.stopRequestedAt;
  writeJob(stop);
  assert.equal(readJob(job.id).recoveryState, "stop_timeout");
  assert.equal((await resolveStop(job, "force-stop")).status, 200);
  assert.equal(await b("progress", { id: job.id, claimId: job.claimId }, 409).then(r => r.code), "claim_lost");

  const released = await resolveStop(job, "confirm-stopped");
  assert.equal(released.status, 200);
  assert.equal((await released.json()).recoveryState, undefined);
  assert.equal((await a("recover")).job, null);
  await queue("job_new", "s50-a", "sec-control");
  assert.equal((await a("claim")).job.id, "job_new");
});

test("a legacy untargeted job goes to exactly one Agent without blocking the other", async t => {
  const { a, b } = await devices(t);
  await queue("job_legacy", undefined, "dialogue-voice");
  const [left, right] = await Promise.all([a("claim"), b("claim")]);
  assert.equal([left, right].filter(reply => reply.job?.id === "job_legacy").length, 1);
  const [idle, active, target] = left.job ? [b, a, "s50-b"] : [a, b, "s50-a"];
  await queue("job_dialogue", target, "dialogue-voice");
  assert.equal((await idle("claim")).job.id, "job_dialogue");
  assert.equal((await active("signal")).jobId, "job_legacy");
});

test("voiceprint batches require explicit support at submission and claim", async t => {
  const {a} = await devices(t);
  await dataset("dialogue-voice");
  const create = value => runs.POST(request({
    agentId: "s50-a", datasetId: "dialogue-voice", backend: "mock", params: {dialogue_voiceprint: value},
  }));
  assert.equal((await create("true")).status, 400);
  assert.equal((await create(true)).ok, false);
  await a("heartbeat", {voiceprintBatch: true});
  const response = await create(true);
  assert.equal(response.ok, true, JSON.stringify(await response.clone().json()));
  assert.equal((await a("claim")).job, null);
  const {job} = await a("claim", {voiceprintBatch: true});
  assert.equal(job.params.dialogue_voiceprint, true);
  assert.equal(job.params.voiceprint_grouping, "auto");
});

const overnight = "2026-12-22T03:00";
const due = Date.parse(overnight + ":00+08:00");
const schedule = (overrides = {}) => runs.POST(request({
  agentId: "s50-a", datasetId: "dialogue-voice", caseId: "239", backend: "mock",
  scheduledAt: overnight, params: { dialogue_reply_quiet_sec: 12 }, ...overrides,
}));
const cancelAppointment = id => runControl.DELETE(
  new Request(url + "/" + id + "?scheduleOnly=1", { method: "DELETE" }), { params: Promise.resolve({ id }) },
);

async function evening(t) {
  t.mock.timers.enable({apis: ["Date"], now: Date.parse("2026-12-21T21:00:00+08:00")});
  const connections = await devices(t);
  await dataset("dialogue-voice");
  return connections;
}

test("Beijing presets choose the next occurrence, including midnight and year rollover", () => {
  assert.equal(nextBeijingStart(3, due - 1), overnight);
  assert.equal(nextBeijingStart(3, due), "2026-12-23T03:00");
  assert.equal(nextBeijingStart(4, due), "2026-12-22T04:00");
  assert.equal(nextBeijingStart(4, Date.parse("2026-12-31T16:30:00Z")), "2027-01-01T04:00");
});

test("appointment survives a closed browser, respects the chosen device and can be claimed only once", async t => {
  const { a, b } = await evening(t);
  const response = await schedule();
  assert.equal(response.status, 200);
  const job = await response.json();
  assert.equal(job.status, "scheduled");
  assert.equal(job.scheduledAt, overnight + ":00.000+08:00");
  assert.equal((await active("s50-a")).job, null);
  assert.equal((await a("signal")).ready, false);
  assert.equal((await a("claim")).job, null);
  assert.equal((await rerun(job.id)).ok, false);
  assert.equal((await schedule()).status, 409);
  await writeFile(path.join(datasetsRoot(), "dialogue-voice", "dataset.zip"), "replacement");
  assert.equal(readFileSync(job.datasetSourcePath, "utf8"), "test");
  await a("socket-disconnect");
  t.mock.timers.setTime(due - 1);
  await a("socket-connect");
  await a("heartbeat");
  assert.equal((await a("claim")).job, null);
  t.mock.timers.setTime(due);
  assert.equal((await b("signal")).ready, false);
  assert.equal((await b("claim")).job, null);
  assert.equal((await a("signal")).ready, true);
  assert.equal((await a("claim", { deviceOk: false })).job, null);
  assert.equal((await a("claim", { voiceBatch: false })).job, null);
  const attempts = await Promise.all([a("claim"), a("claim")]);
  const claimed = attempts.filter(x => x.job);
  assert.equal(claimed.length, 1);
  assert.equal(claimed[0].job.id, job.id);
  assert.equal(claimed[0].job.caseId, "239");
  assert.equal(claimed[0].job.params.dialogue_reply_quiet_sec, 12);
  assert.equal((await cancelAppointment(job.id)).status, 409);
  assert.equal((await a("signal")).command, null);
  await a("finish", { id: job.id, claimId: claimed[0].job.claimId, stopped: true });
  t.mock.timers.setTime(due + 86400000);
  assert.equal((await a("claim")).job, null);
});

test("scheduled run does not reserve the Agent and waits behind a manual job", async t => {
  const { a } = await evening(t);
  const scheduled = await (await schedule()).json();
  const manual = await (await start("s50-a", "dialogue-voice")).json();
  assert.equal(manual.status, "queued");
  t.mock.timers.setTime(due);
  const { job } = await a("claim");
  assert.equal(job.id, manual.id);
  assert.equal((await a("claim")).blocked, manual.id);
  assert.equal(readJob(scheduled.id).status, "scheduled");
  await a("finish", { id: job.id, claimId: job.claimId, stopped: true });
  t.mock.timers.setTime(due + 60000);
  assert.equal((await a("claim")).job.id, scheduled.id);
});

test("offline appointments expire even without an Agent and cannot start late", async t => {
  const { a } = await evening(t);
  const { id } = await (await schedule()).json();
  await a("socket-disconnect");
  t.mock.timers.setTime(due + 15 * 60000);
  const sweep = await POST(new Request("http://localhost/api/agent", {
    method: "POST", headers: { "x-echo-agent-bridge-key": process.env.ECHO_EVAL_AGENT_BRIDGE_KEY },
    body: JSON.stringify({action: "sweep-offline"}),
  }));
  assert.equal(sweep.status, 200);
  const missed = JSON.parse(readFileSync(path.join(jobDir(id), "job.json"), "utf8"));
  assert.equal(missed.status, "error");
  assert.match(missed.note, /错过预约时间/);
  await a("socket-connect");
  await a("heartbeat");
  assert.equal((await a("claim")).job, null);
});

test("cancelled appointments cannot be dispatched, even after a prior ready signal", async t => {
  const { a } = await evening(t);
  const { id } = await (await schedule()).json();
  t.mock.timers.setTime(due);
  await a("heartbeat");
  assert.equal((await a("signal")).ready, true);
  assert.equal((await cancelAppointment(id)).status, 200);
  assert.equal(readJob(id).status, "cancelled");
  assert.equal((await a("claim")).job, null);
});

test("an appointed sec-control run passes its disabled recording setting to the Agent", async t => {
  const { a } = await evening(t);
  await dataset("sec-control");
  const response = await schedule({
    datasetId: "sec-control",
    params: { recording_enabled: false, asr_semantic_enabled: true },
  });
  assert.equal(response.status, 200);
  const { id } = await response.json();
  t.mock.timers.setTime(due);
  await a("heartbeat");
  const { job } = await a("claim");
  assert.equal(job.id, id);
  assert.equal(job.params.recording_enabled, false);
  assert.equal(readJob(id).params.asr_semantic_enabled, false);

  const reason = "录屏和截图已关闭，跳过 GUI 评判";
  await a("finish", {
    id, claimId: job.claimId, exitCode: 0,
    progress: { cases: [{
      index: 1, case_id: "one", name: "one", status: "skipped", device_status: "done",
      judge_status: "skipped", judge_label: reason,
    }] },
    results: [{ case_id: "one", name: "one", passed: null, judge_skip_reason: reason }],
  });
  const completed = readJob(id);
  assert.equal(completed.progress.done, 1);
  assert.deepEqual([completed.passed, completed.failed, completed.errors], [0, 0, 0]);
  assert.equal(completed.results[0].judge_skip_reason, reason);
});

test("a sec-control run passes its chosen recording backend to the Agent", async t => {
  const { a } = await devices(t);
  await dataset("sec-control");
  const response = await runs.POST(request({
    agentId: "s50-a", datasetId: "sec-control", backend: "mock",
    params: { recording_enabled: true, capture_backend: "screenrecord", use_text_interface: true },
  }));
  assert.equal(response.status, 200);
  const { id } = await response.json();
  const { job } = await a("claim");
  assert.equal(job.id, id);
  assert.equal(job.params.recording_enabled, true);
  assert.equal(job.params.capture_backend, "screenrecord");
});

test("default and explicit single-concurrency runs leave the background path unused", async t => {
  const { a, b } = await devices(t);
  await dataset("sec-control");
  await mkdir(webDataRoot(), { recursive: true });
  await writeFile(path.join(webDataRoot(), "concurrency.json"), "malformed background configuration");
  for (const [agentId, agent, concurrency] of [["s50-a", a, undefined], ["s50-b", b, 1]]) {
    const response = await runs.POST(request({
      agentId, datasetId: "sec-control", backend: "mock", concurrency,
      params: { use_text_interface: true, recording_enabled: false },
    }));
    assert.equal(response.status, 200);
    const { id } = await response.json();
    const { job } = await agent("claim");
    assert.equal(job.id, id);
    assert.equal(job.background, undefined);
    assert.equal(job.params.use_text_interface, true);
    assert.equal(job.params.recording_enabled, false);
    await agent("background-begin", { id, claimId: job.claimId }, 409);
  }
  assert.ok(!(await readdir(webDataRoot())).includes("concurrency"));
});

test("sec-control concurrency above one is dispatched only to capable Agents", async t => {
  const { a } = await devices(t);
  await dataset("sec-control");
  const create = () => runs.POST(request({
    agentId: "s50-a", datasetId: "sec-control", backend: "mock", concurrency: 3,
    params: { use_text_interface: true },
  }));
  assert.equal((await create()).status, 409);
  await a("heartbeat", { backgroundS50: true });
  assert.equal((await create()).status, 409);
  await a("heartbeat", { backgroundS50FixedRate: true });
  const response = await create();
  assert.equal(response.status, 200);
  const { id } = await response.json();
  assert.equal((await a("claim")).job, null);
  const { job } = await a("claim", { backgroundS50FixedRate: true });
  assert.equal(job.id, id);
  assert.equal(job.background.engine, "s50-batch");
  assert.equal(job.background.cadence, "fixed-rate");
  assert.equal(job.background.lanes.length, 2);
  const claim = { id, claimId: job.claimId };
  await a("background-begin", claim, 400);
  const tick = (launched, batches = []) => a("background-tick", { ...claim, launched, batches });
  assert.deepEqual(await tick(0), { active: false, reported: 0 });
  await a("progress", { ...claim, progress: { phase: "device_running", cases: [{ case_id: "one", status: "running" }] } });
  assert.deepEqual(await tick(2), { active: true, reported: 0 });
  assert.deepEqual(await tick(2, [{round:1, outcomes:["output","timeout"]}]), { active: true, reported: 1 });
  assert.deepEqual(readJob(id).results, []);
});

test("a missing target, invalid date, past time or demo must not start an immediate job", async t => {
  const { a } = await evening(t);
  for (const options of [{agentId: undefined}, {scheduledAt: null}, {scheduledAt: ""}, {demo: true},
    {scheduledAt: "2027-02-30T03:00"}, {scheduledAt: "2026-12-21T21:00"}, {scheduledAt: "2026-12-21T03:00"}]) {
    assert.equal((await schedule(options)).ok, false);
  }
  assert.equal((await a("claim")).job, null);
});

test("a custom daytime schedule starts at the selected minute in Beijing, independently of host time zone", async t => {
  const { a } = await evening(t);
  const when = "2026-12-22T14:37";
  const ms = Date.parse(when + ":00+08:00");
  const {id} = await (await schedule({scheduledAt: when})).json();
  assert.equal(readJob(id).scheduledAt, "2026-12-22T14:37:00.000+08:00");
  t.mock.timers.setTime(ms - 1);
  await a("heartbeat");
  assert.equal((await a("signal")).ready, false);
  assert.equal((await a("claim")).job, null);
  t.mock.timers.setTime(ms);
  assert.equal((await a("signal")).ready, true);
  assert.equal((await a("claim")).job.id, id);
});

test("a scheduled control run can be booked during another run and stays bound to its own Agent", async t => {
  const { a, b } = await evening(t);
  await dataset("sec-control");
  const manual = await (await start("s50-a")).json();
  const first = await a("claim");
  assert.equal(first.job.id, manual.id);
  const params = { datasetId: "sec-control", params: {use_text_interface: true} };
  const scheduled = await (await schedule(params)).json();
  const second = await (await schedule({...params, agentId: "s50-b"})).json();
  assert.equal(scheduled.status, "scheduled");
  assert.equal(second.status, "scheduled");
  assert.equal((await active("s50-a")).job.id, manual.id);
  t.mock.timers.setTime(due);
  await a("heartbeat");
  await b("heartbeat");
  assert.equal((await a("signal")).ready, false);
  assert.equal((await b("claim")).job.id, second.id);
  await a("finish", { id: first.job.id, claimId: first.job.claimId, stopped: true });
  assert.equal((await a("claim")).job.id, scheduled.id);
  t.mock.timers.setTime(due + 16 * 60000);
  await a("heartbeat");
  assert.equal(readJob(scheduled.id).status, "running");
});

test("endpoint interruption requires a capable desktop at submit, signal, claim and rerun", async t => {
  const {a} = await devices(t);
  await dataset("dialogue-voice");
  await dataset("sec-control");
  const send = (plan, datasetId = "dialogue-voice") => runs.POST(request({
    agentId: "s50-a", datasetId, backend: "mock", params: {dialogue_barge: plan},
  }));
  const plan = {policy: "specified", turns: [2, 4], delayMs: 3000, windowMs: 2000};
  for (const invalid of [null, true, {}, {...plan, turns: [1]}, {...plan, turns: [2, 2]},
      {...plan, turns: []}, {...plan, policy: "bad"}, {...plan, delayMs: -1}, {...plan, windowMs: 0}]) {
    assert.equal((await send(invalid)).status, 400);
  }
  assert.equal((await send(plan)).status, 409);
  const caps = {dialogueBarge: true};
  await a("heartbeat", caps);
  assert.equal((await send(plan, "sec-control")).status, 409);
  const response = await send(plan);
  assert.equal(response.status, 200);
  assert.equal((await a("signal")).ready, true);
  assert.equal((await a("claim")).job, null);
  assert.equal((await a("signal")).ready, false);
  const {job} = await a("claim", caps);
  assert.deepEqual(job.params.dialogue_barge, plan);
  assert.equal(job.params.dialogue_adb_wake, true);
  await a("finish", {id: job.id, claimId: job.claimId, stopped: true});
  await a("heartbeat");
  const result = await rerun(job.id);
  assert.match((await result.json()).error, /端侧打断/);
});

test("S50 site preparation is opt-in, release-bound and fenced on old Agents", async t => {
  const {a} = await devices(t);
  await dataset("dialogue-voice");
  await dataset("sec-control");
  const send = (value,extra={},datasetId="dialogue-voice") => runs.POST(request({
    agentId:"s50-a",datasetId,backend:"mock",params:{dialogue_environment:value,...extra},
  }));
  for(const invalid of [null,true,"","latest","../test",{}]) assert.equal((await send(invalid)).status,400);
  assert.equal((await send("builtin")).status,409);
  const caps={s50Environment:true};
  await a("heartbeat",caps);
  assert.equal((await send("builtin",{},"sec-control")).status,409);
  assert.equal((await send("builtin",{dialogue_voiceprint:true})).status,409);
  assert.equal((await send("builtin",{dialogue_adb_wake:false})).status,409);
  assert.equal((await send("f".repeat(64))).status,409);
  assert.equal((await send("builtin")).status,200);
  assert.equal((await a("signal")).ready,true);
  assert.equal((await a("claim")).job,null);
  assert.equal((await a("signal")).ready,false);
  const {job}=await a("claim",caps);
  assert.equal(job.params.dialogue_environment,"builtin");
  assert.equal(job.params.dialogue_adb_wake,true);
  await a("finish",{id:job.id,claimId:job.claimId,stopped:true});
  await a("heartbeat");
  assert.match((await (await rerun(job.id)).json()).error,/自动切换/);
  assert.equal((await send(undefined)).status,200);
  const old=await a("claim");
  assert.equal(old.job.params.dialogue_environment,undefined);
});

test("only the current environment claim can read pinned CN-B and EG files", async t => {
  const {a,b} = await devices(t);
  await dataset("dialogue-voice");
  const root=process.env.ECHO_EVAL_ROOT;
  const dir=path.join(root, ".runtime","s50-publisher","builtin");
  const catalog=path.join(root,"src","echo_eval","s50_local");
  await mkdir(dir,{recursive:true});
  await mkdir(catalog,{recursive:true});
  const id="a".repeat(64);
  const name="builtin-"+id;
  const meta={sha256:id,size:3};
  const entry={app:meta,test:meta};
  await writeFile(path.join(catalog,"pairs.json"),JSON.stringify({"CN-B":entry,EG:entry}));
  await writeFile(path.join(dir,id+".apk"),"APK");
  const caps={s50Environment:true};
  await a("heartbeat",caps);
  for(const on of [false,true]){
    const result=await runs.POST(request({agentId:"s50-a",datasetId:"dialogue-voice",backend:"mock",
      params:on?{dialogue_environment:"builtin"}:{}}));
    assert.equal(result.status,200);
    const {job}=await a("claim",caps);
    const response=await a.fixture(job.id,job.claimId,name);
    assert.equal(response.status,on?200:404);
    if(on) assert.equal(await response.text(),"APK");
    assert.notEqual((await b.fixture(job.id,job.claimId,name)).status,200);
    assert.equal((await a.fixture(job.id,job.claimId,"builtin-../publisher.pem")).status,404);
    assert.equal((await a.fixture(job.id,job.claimId,"builtin-"+"b".repeat(64))).status,404);
    await a("finish",{id:job.id,claimId:job.claimId,stopped:true});
    assert.notEqual((await a.fixture(job.id,job.claimId,name)).status,200);
  }
});

test("APK catalog excludes Windows packages and retires the old Agent URL", async t => {
  await devices(t);
  const user = "test", password = "test-only-local-web";
  Object.assign(process.env, {ECHO_EVAL_WEB_USER:user,ECHO_EVAL_WEB_PASSWORD:password});
  const headers = {authorization:"Basic " + Buffer.from(user + ":" + password).toString("base64")};
  const url = "http://localhost/api/s50-releases";
  const list = await apkLibrary.GET(new Request(url, {headers}));
  assert.equal(list.status, 200);
  assert.deepEqual(await list.json(), {items:[]});
  const legacy = await apkLibrary.GET(new Request(url+"?download=agent", {headers}));
  assert.equal(legacy.status, 404);
  assert.equal(legacy.headers.has("Content-Disposition"), false);
  assert.equal((await apkLibrary.GET(new Request(url))).status, 401);
});

const languageCaps = { s50Environment: true, dialogueBarge: true };
const languageStep = language => ({
  language, datasetId: "voice_" + language, environment: "builtin", caseId: language + "1",
});
const sequenceRequest = (languages, overrides = {}) => runs.POST(request({
  agentId: "s50-a", datasetId: "voice_" + languages[0], backend: "mock",
  params: {dialogue_adb_wake: true}, dialogueSequence: languages.map(languageStep), ...overrides,
}));

async function languageDevices(t) {
  const connections = await devices(t);
  await symlink(path.resolve(import.meta.dirname, "../../src"), path.join(process.env.ECHO_EVAL_ROOT, "src"), "junction");
  await connections.a("heartbeat", languageCaps);
  await connections.b("heartbeat", languageCaps);
  const root = datasetsRoot();
  execFileSync(process.env.ECHO_EVAL_PYTHON || (process.platform === "win32" ? "python" : "python3"), ["-c", `
from pathlib import Path
import sys, zipfile
for lang in ["zh","en","ar","mixed"]:
    d = Path(sys.argv[1]) / ("voice_"+lang)
    d.mkdir(parents=True)
    with zipfile.ZipFile(d/"dataset.zip","w") as z:
        a,b=("en","ar") if lang=="mixed" else (lang,lang)
        z.writestr("cases.csv", f"id,turn,language,expected_text\\n{a}1,1,{a},hello\\n{b}2,1,{b},hello\\n{b}2,2,{b},again\\n")
`, root]);
  for (const lang of ["zh","en","ar","mixed"]) {
    const id = "voice_" + lang;
    const file = path.join(root, id, "dataset.zip");
    const sha256 = createHash("sha256").update(await readFile(file)).digest("hex");
    await writeFile(path.join(root, id, "meta.json"), JSON.stringify({
      id, kind: "dialogue-voice", name: "opaque-" + sha256.slice(0,8), sha256, filename: "dataset.zip",
    }));
  }
  return connections;
}

async function finishLanguage(a, job, passed = true, extra = {}) {
  const row = {case_id: job.caseId, status: passed ? "passed" : "failed", device_status: "done"};
  return a("finish", { id: job.id, claimId: job.claimId, exitCode: passed ? 0 : 1,
    results: [{case_id: job.caseId, passed}], progress: {phase: "finished", phase_label: "全部完成", cases: [row]}, ...extra });
}

test("language picker uses the manifest, runs one language normally and rejects bad groups atomically", async t => {
  const {a} = await languageDevices(t);
  const {items} = await (await dialogueDatasets.GET()).json();
  assert.deepEqual(items.map(i => i.language).sort(), ["ar","en","zh"]);
  for (const row of items) assert.equal(row.firstCase, row.language + "1");
  for (const wrong of [languageStep("zh"), {...languageStep("en"), datasetId:"voice_ar"},
      {...languageStep("en"), datasetId:"voice_mixed"}, {...languageStep("ar"), caseId:"bad"}]) {
    assert.equal((await sequenceRequest(["zh"], {dialogueSequence:[languageStep("zh"),wrong]})).status,409);
  }
  assert.equal((await sequenceRequest(["zh","ar"], {params:{dialogue_voiceprint:true}})).status,400);
  assert.equal((await sequenceRequest(["zh","ar"], {params:{dialogue_barge:{policy:"second",turns:[],delayMs:1000,windowMs:1500}}})).status,409);
  assert.equal((await a("claim",languageCaps)).job, null);
  const created = await (await sequenceRequest(["en"])).json();
  assert.equal(created.sequence, undefined);
  const {job} = await a("claim",languageCaps);
  assert.equal(job.caseId,"en1");
  await finishLanguage(a,job);
  assert.equal((await a("claim",languageCaps)).job, null);
});

test("all language pairs and the full group advance once on the same device, including scored failures", async t => {
  const {a,b} = await languageDevices(t);
  for (const langs of [["zh","en"],["zh","ar"],["en","ar"],["zh","en","ar"]]) {
    const response = await sequenceRequest(langs);
    assert.equal(response.status,200);
    const first = await response.json();
    const ids = first.sequence.steps.map(s => s.id);
    assert.equal(ids.length,langs.length);
    assert.equal((await active("s50-a",ids[1])).job.id,ids[0]);
    assert.equal((await b("claim",languageCaps)).job,null);
    for (const [index,id] of ids.entries()) {
      assert.equal((await active("s50-a",ids[0])).job.id,id);
      assert.equal((await a("claim",{s50Environment:false})).job,null);
      const {job} = await a("claim",languageCaps);
      assert.equal(job.id,id);
      assert.equal(job.caseId,langs[index]+"1");
      assert.equal(job.params.dialogue_environment,"builtin");
      assert.equal((await a("claim",languageCaps)).job,null);
      assert.equal((await sequenceRequest(["zh","en"])).status,409);
      await finishLanguage(a,job,index !== 0);
      await finishLanguage(a,job,index !== 0);
    }
    assert.equal((await a("claim",languageCaps)).job,null);
  }
});

test("stop, incomplete results, or restore failure cancel remaining languages without a claim", async t => {
  const {a} = await languageDevices(t);
  for (const mode of ["stop","incomplete","restore","queued"]) {
    const head = await (await sequenceRequest(["zh","en","ar"])).json();
    const tail = head.sequence.steps.slice(1);
    if (mode === "queued") cancelJob(head.id);
    else {
      const {job} = await a("claim",languageCaps);
      if (mode === "stop") cancelJob(job.id);
      await finishLanguage(a,job,false,mode === "incomplete" ? {results:[]} :
        mode === "restore" ? {exitCode:2,error:"restore failed"} : {});
    }
    for (const s of tail) assert.equal(readJob(s.id).status,"cancelled");
    assert.equal((await a("claim",languageCaps)).job,null);
  }
});

test("only the first language has an appointment, later jobs use immutable snapshots", async t => {
  t.mock.timers.enable({apis:["Date"], now:due - 60_000});
  const {a} = await languageDevices(t);
  const schedulePair = async () => (await sequenceRequest(["zh","en"],{scheduledAt:overnight})).json();
  const cancelled = await schedulePair();
  assert.equal((await cancelAppointment(cancelled.id)).status,200);
  assert.equal(readJob(cancelled.sequence.steps[1].id).status,"cancelled");
  const first = await schedulePair();
  const second = first.sequence.steps[1];
  assert.equal((await active("s50-a")).job,null);
  assert.equal((await a("claim",languageCaps)).job,null);
  await rm(path.join(datasetsRoot(),"voice_en"),{recursive:true});
  t.mock.timers.setTime(due);
  const {job} = await a("claim",languageCaps);
  assert.equal(job.id,first.id);
  t.mock.timers.setTime(due+3600000);
  await a("heartbeat",languageCaps);
  await finishLanguage(a,job);
  const follow = (await a("claim",languageCaps)).job;
  assert.equal(follow.id,second.id);
  assert.equal(createHash("sha256").update(readFileSync(readJob(second.id).datasetSourcePath)).digest("hex"),follow.datasetSha256);
  await finishLanguage(a,follow);
});
test("English closing receipt controls Arabic handover even with all results present",async t=>{
  const {a}=await languageDevices(t);
  for(const label of ["close 未确认","全部完成"]){
    const first=await (await sequenceRequest(["zh","en","ar"])).json();
    const zh=(await a("claim", languageCaps)).job;
    await finishLanguage(a,zh,false);
    const en=(await a("claim", languageCaps)).job;
    assert.equal(en.caseId,"en1");
    await finishLanguage(a,en,false,{progress:{phase:"finished",phase_label:label,cases:[{case_id:en.caseId,status:"failed",device_status:"done"}]}});
    const ar=readJob(first.sequence.steps[2].id);
    if (label === "close 未确认") assert.match(ar.note, /关闭未确认/);
    const next=(await a("claim", languageCaps)).job;
    if(label==="close 未确认"){assert.equal(ar.status,"cancelled");assert.equal(next,null)}
    else {assert.equal(next.caseId,"ar1");await finishLanguage(a,next)}
  }
})

test("noise requires capable Agent and current claim, including reruns and manual selections", async t => {
  const {a,b} = await devices(t);
  await dataset("dialogue-voice");
  await dataset("sec-control");
  const root = process.env.ECHO_EVAL_ROOT;
  process.env.S50_NOISE_DIR = root;
  await writeFile(path.join(root,"en-female-speech-03.wav"),"noise");
  const send = (plan, datasetId="dialogue-voice") => runs.POST(request({
    agentId:"s50-a", datasetId, backend:"mock", params:{dialogue_noise:plan},
  }));
  const plan = {kind:"opposite", language:"en", numbers:[3,7], snrDb:0};
  for (const invalid of [null,{},true,{...plan,numbers:[0]}, {...plan,numbers:[3,3]}, {...plan,language:"cn"},
    {...plan,kind:"vacuum-cleaner"},{...plan,snrDb:"0"},{...plan,snrDb:41},{...plan,kind:"../x"}]) {
    assert.equal((await send(invalid)).status,400);
  }
  assert.equal((await send(plan)).status,409);
  const caps = {dialogueNoise:true};
  await a("heartbeat",caps);
  assert.equal((await send(plan,"sec-control")).status,409);
  assert.equal((await send({...plan,numbers:[7,3]})).status,200);
  assert.equal((await a("claim")).job,null);
  const {job} = await a("claim",caps);
  assert.deepEqual(job.params.dialogue_noise,plan);
  const name = "en-female-speech-03";
  assert.equal(await (await a.noise(job,name)).text(),"noise");
  assert.notEqual((await b.noise(job,name)).status,200);
  for (const wrong of ["../"+name,"en-male-speech","male-speech-03","kitchen-sink","en-female-speech-05"]) {
    assert.equal((await a.noise(job,wrong)).status,404);
  }
  await a("finish",{id:job.id,claimId:job.claimId,stopped:true});
  assert.notEqual((await a.noise(job,name)).status,200);
  await a("heartbeat");
  assert.match((await (await rerun(job.id)).json()).error,/混噪/);
});
