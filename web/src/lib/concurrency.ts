import fs from "node:fs";
import path from "node:path";
import type { JobMeta } from "./jobs";
import { ensureDir, webDataRoot } from "./paths";
import { cloudMode } from "./cloud-mode";

type Phase = "queued" | "running" | "paused" | "offline" | "ended" | "error";
type Entry = { at: string; lane: number; seq: number; kind: "step" | "ok" | "fail" | "error" | "system"; message: string };
export type StreamStatus = {
  id: string; attempt: number; name: string; agentId: string; phase: Phase;
  interval: number; timeout: number;
  cadence?: "fixed-rate";
  lanes: { slot: number; ok: number; fail: number; seq: number; message: string }[];
  entries: Entry[];
  pending?: { round: number; until: number };
  reported?: number;
};
const labels: Record<Phase, string> = {
  queued: "等待现场 Agent 启动背景 S50", running: "背景 S50 正在发流", paused: "随主测暂停",
  offline: "等待现场 Agent 重新连接", ended: "背景流已停止", error: "背景流异常",
};
const outcomes = {
  output: ["ok", "收到匹配的 UserOutput"],
  completed: ["ok", "收到匹配的 TaskCompleted"],
  timeout: ["fail", "等待有效业务回包超时"],
  rejected: ["fail", "网关返回失败状态"],
  no_tx: ["fail", "未核验到请求写出"],
  tool_error: ["fail", "背景 S50 批次未完成，详见现场 Agent 日志"],
  cancelled: ["step", "背景请求随任务暂停或停止"],
} as const;
type Outcome = keyof typeof outcomes;
const maxUnreportedRounds = 180;
const keyPattern = /^job_[\w-]+__\d+$/;
const folder = () => path.join(webDataRoot(), "concurrency");
const file = (key: string) => path.join(folder(), key + ".json");

function save(key: string, state: StreamStatus) {
  ensureDir(folder());
  fs.writeFileSync(file(key) + ".tmp", JSON.stringify(state), { mode: 0o600 });
  fs.renameSync(file(key) + ".tmp", file(key));
}

function read(key: string): StreamStatus | undefined {
  if (!keyPattern.test(key)) return;
  try {
    return JSON.parse(fs.readFileSync(file(key), "utf8"));
  } catch {
    return undefined;
  }
}

export function streamView(requested: string | null) {
  const keys = fs.existsSync(folder()) ? fs.readdirSync(folder()).filter(name => name.endsWith(".json"))
    .map(name => name.slice(0, -5)).filter(key => keyPattern.test(key))
    .sort((a, b) => b.localeCompare(a, "en", {numeric:true})) : [];
  if (requested && !keys.includes(requested)) return {keys, missing:true};
  const key = requested || keys[0];
  return {keys, key, state: key ? read(key) : undefined};
}

function event(state: StreamStatus, row: Omit<Entry, "at">) {
  state.entries.push({...row, at: new Date().toISOString()});
  if (state.entries.length > 500) state.entries.shift();
}

function transition(state: StreamStatus, phase: Phase, message = labels[phase]) {
  if (state.phase === phase && state.entries.length) return;
  state.phase = phase;
  event(state, {lane: 0, seq: 0, kind: phase === "error" ? "error" : "system", message});
}

function jobPhase(job: JobMeta): Phase {
  const progress = job.progress?.phase;
  if (["queued", "scheduled"].includes(job.status)) return "queued";
  if (job.status !== "running" || job.remote?.command === "stop" ||
      ["judging","finished","cancelled","error"].includes(progress || "")) return "ended";
  if (job.remote?.command === "pause" || progress === "paused") return "paused";
  if (job.recoveryState === "waiting_agent") return "offline";
  // Claim alone is insufficient: wait until the Agent has started device work.
  return progress === "device" || progress === "device_running" ? "running" : "queued";
}

function stream(job: JobMeta) {
  const plan = job.background;
  if (plan?.engine !== "s50-batch" || !job.remote || !cloudMode() || job.taskType !== "sec-control" || job.demo) return;
  const key = job.id + "__" + job.remote.attempt;
  if (!keyPattern.test(key)) return;
  const state: StreamStatus = read(key) ?? {
    id: job.id, attempt: job.remote.attempt, name: job.datasetName,
    agentId: job.remote.agentId || job.remote.targetAgentId || "",
    interval: plan.interval, timeout: plan.timeout, cadence: plan.cadence, phase: "queued", entries: [],
    lanes: plan.lanes.map(lane => ({slot: lane.slot, seq: 0, ok: 0, fail: 0, message: "等待发送"})),
  };
  return {key, state};
}

export function syncStreams(job: JobMeta) {
  const found = stream(job);
  if (!found) return;
  const {key, state} = found;
  const phase = jobPhase(job);
  if (phase === "running" || state.phase === "ended" || state.phase === "error") return;
  if (state.phase !== phase || !state.entries.length) {
    transition(state, phase);
    save(key, state);
  }
}

export function suspendStreams(agentId: string) {
  if (!fs.existsSync(folder())) return;
  for (const name of fs.readdirSync(folder())) {
    if (!name.endsWith(".json")) continue;
    const key = name.slice(0, -5);
    const state = read(key);
    if (state?.phase === "running" && state.agentId === agentId) {
      transition(state, "offline");
      save(key, state);
    }
  }
}

// Called only after authenticating the foreground Agent's live job claim.
export function grantBackgroundBatch(job: JobMeta, pollOnly = false) {
  const found = stream(job);
  if (!found || job.background?.cadence || jobPhase(job) !== "running") return {round: null, active: false};
  const {key, state} = found;
  if (state.phase === "ended" || state.phase === "error") return {round: null, active: false};
  if (state.pending && state.pending.until > Date.now()) {
    if (state.phase !== "running") {
      transition(state, "running");
      save(key, state);
    }
    // Retain the round if the Agent lost the reply before handing it to S50.
    return {round: pollOnly ? null : state.pending.round, active: true};
  }
  if (pollOnly) return {round: null, active: true};
  const round = Math.max(state.reported ?? 0, state.pending?.round ?? 0) + 1;
  state.agentId = job.remote!.agentId || state.agentId;
  transition(state, "running");
  state.pending = {round, until: Date.now() + (state.timeout + 180) * 1000};
  recordDispatch(state, round, "已下发背景样本，等待设备写出与回包");
  save(key, state);
  return {round, active: true};
}

export function reportBackgroundBatch(job: JobMeta, round: unknown, values: unknown) {
  const found = stream(job);
  if (!found || job.background?.cadence || !validRound(round) || round < 1 ||
      !validOutcomes(values, found.state.lanes.length)) return false;
  const {key, state} = found;
  if (state.reported === round) return true;
  if (state.pending?.round !== round) return false;
  recordResults(state, round, values);
  delete state.pending;
  save(key, state);
  return true;
}

function validRound(round: unknown): round is number {
  return typeof round === "number" && Number.isSafeInteger(round) && round >= 0;
}

function validOutcomes(values: unknown, lanes: number): values is Outcome[] {
  return Array.isArray(values) && values.length === lanes &&
    values.every(value => typeof value === "string" && Object.hasOwn(outcomes, value));
}

function recordDispatch(state: StreamStatus, round: number, message: string) {
  for (const [index, lane] of state.lanes.entries()) {
    lane.seq = round;
    lane.message = message;
    event(state, {lane: index + 1, seq: round, kind: "step", message});
  }
}

function recordResults(state: StreamStatus, round: number, values: Outcome[]) {
  for (const [index, lane] of state.lanes.entries()) {
    const [kind, message] = outcomes[values[index]];
    if (kind !== "step") lane[kind]++;
    if (lane.seq === round) lane.message = message;
    event(state, {lane: index + 1, seq: round, kind, message});
  }
  state.reported = round;
}

// The S50 schedules writes locally. This exchange renews permission and acknowledges logs.
export function updateBackgroundCadence(job: JobMeta, launched: unknown, batches: unknown) {
  const found = stream(job);
  if (!found || job.background?.cadence !== "fixed-rate" || !validRound(launched) ||
      !Array.isArray(batches) || batches.length > maxUnreportedRounds) return;
  const {key, state} = found;
  const previousLaunch = state.lanes[0]?.seq ?? 0;
  let reported = state.reported ?? 0;
  if (launched - reported > maxUnreportedRounds) return;
  const results: { round: number; outcomes: Outcome[] }[] = [];
  for (const batch of batches) {
    if (!batch || !validRound(batch.round) || batch.round < 1 || batch.round > launched ||
        !validOutcomes(batch.outcomes, state.lanes.length)) return;
    if (batch.round <= (state.reported ?? 0)) continue;
    if (batch.round !== reported + 1) return;
    results.push(batch);
    reported = batch.round;
  }
  const phase = state.phase === "ended" || state.phase === "error" ? state.phase : jobPhase(job);
  if (phase !== state.phase || !state.entries.length || launched > previousLaunch || results.length) {
    transition(state, phase);
    for (let round = previousLaunch + 1; round <= launched; round++) {
      recordDispatch(state, round, "S50 已发起背景请求，等待写出和回包结果");
    }
    for (const result of results) recordResults(state, result.round, result.outcomes);
    save(key, state);
  }
  return {active: phase === "running", reported};
}

export function failBackground(job: JobMeta) {
  const found = stream(job);
  if (!found || found.state.phase === "ended") return;
  transition(found.state, "error", "S50 背景运行时退出，请查看现场 background-error.log");
  delete found.state.pending;
  save(found.key, found.state);
}
