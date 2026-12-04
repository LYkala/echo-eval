import { createHash, randomUUID } from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { notifyAgentGateway } from "./agent-bridge";
import type { EnvCheckItem } from "./env-check";
import { webDataRoot } from "./paths";

export type AgentEnvCheck = {
  id: string;
  agentId: string;
  status: "queued" | "running" | "completed" | "error";
  items?: EnvCheckItem[];
  error?: string;
};

type StoredCheck = AgentEnvCheck & {
  connectionId: string;
  expiresAt: number;
  reported?: true;
};

const queueTimeoutMs = 60_000;
const runTimeoutMs = 180_000;
const resultLifetimeMs = 10 * 60_000;
const retainedResults = 8;
const interrupted = "现场 Agent 连接已断开，请重新发起环境检查";

export function validEnvCheckId(value: unknown): value is string {
  return typeof value === "string" && /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(value);
}

function checksPath(agentId: string): string {
  const key = createHash("sha256").update(agentId).digest("hex");
  return path.join(webDataRoot(), "agent-env-checks", `${key}.json`);
}

function pending(check: StoredCheck): boolean {
  return check.status === "queued" || check.status === "running";
}

function fail(check: StoredCheck, error: string) {
  check.status = "error";
  check.error = error;
  check.expiresAt = Date.now() + resultLifetimeMs;
}

function saveChecks(agentId: string, checks: StoredCheck[]) {
  const filename = checksPath(agentId);
  const latest = checks.filter((check) => !pending(check))
    .sort((left, right) => right.expiresAt - left.expiresAt).slice(0, retainedResults);
  const temporary = `${filename}.${randomUUID()}.tmp`;
  fs.mkdirSync(path.dirname(filename), { recursive: true });
  try {
    fs.writeFileSync(temporary, JSON.stringify([...checks.filter(pending), ...latest]), { flag: "wx", mode: 0o600 });
    fs.renameSync(temporary, filename);
  } finally {
    fs.rmSync(temporary, { force: true });
  }
  notifyAgentGateway("agent");
}

function readChecks(agentId: string): StoredCheck[] {
  let checks: StoredCheck[];
  try {
    checks = JSON.parse(fs.readFileSync(checksPath(agentId), "utf8")) as StoredCheck[];
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error;
    return [];
  }
  const now = Date.now();
  const retained = checks.filter((check) => pending(check) || check.expiresAt > now);
  let changed = retained.length !== checks.length;
  for (const check of retained) {
    if (!pending(check) || check.expiresAt > now) continue;
    fail(check, check.status === "queued" ? "现场 Agent 未在规定时间内领取环境检查" : "现场 Agent 环境检查超时");
    changed = true;
  }
  if (changed) saveChecks(agentId, retained);
  return retained;
}

function publicCheck({ id, agentId, status, items, error }: StoredCheck): AgentEnvCheck {
  return { id, agentId, status, items, error };
}

export function queueAgentEnvCheck(agentId: string, connectionId: string): AgentEnvCheck | null {
  const checks = readChecks(agentId);
  if (checks.some((check) => pending(check) && check.connectionId === connectionId)) return null;
  for (const check of checks) {
    if (pending(check)) fail(check, interrupted);
  }
  const check: StoredCheck = {
    id: randomUUID(), agentId, connectionId, status: "queued", expiresAt: Date.now() + queueTimeoutMs,
  };
  saveChecks(agentId, [...checks, check]);
  return publicCheck(check);
}

export function readAgentEnvCheck(agentId: string, id: string, connectionId?: string): AgentEnvCheck | null {
  const checks = readChecks(agentId);
  const check = checks.find((entry) => entry.id === id);
  if (!check) return null;
  if (pending(check) && check.connectionId !== connectionId) {
    fail(check, interrupted);
    saveChecks(agentId, checks);
  }
  return publicCheck(check);
}

export function pendingAgentEnvCheck(agentId: string, connectionId: string): AgentEnvCheck | null {
  const check = readChecks(agentId).find((entry) => pending(entry) && entry.connectionId === connectionId);
  return check ? publicCheck(check) : null;
}

export function claimAgentEnvCheck(agentId: string, connectionId: string, id: string): boolean {
  const checks = readChecks(agentId);
  const check = checks.find((entry) => entry.id === id && entry.connectionId === connectionId);
  if (!check || check.status !== "queued") return false;
  check.status = "running";
  check.expiresAt = Date.now() + runTimeoutMs;
  saveChecks(agentId, checks);
  return true;
}

export function finishAgentEnvCheck(
  agentId: string,
  connectionId: string,
  id: string,
  items: EnvCheckItem[],
  error?: string,
): boolean {
  const checks = readChecks(agentId);
  const check = checks.find((entry) => entry.id === id && entry.connectionId === connectionId);
  if (!check || (check.status !== "running" && !check.reported)) return false;
  if (check.reported) return true;
  check.status = error ? "error" : "completed";
  check.items = items;
  check.error = error;
  check.reported = true;
  check.expiresAt = Date.now() + resultLifetimeMs;
  saveChecks(agentId, checks);
  return true;
}

export function interruptAgentEnvCheck(agentId: string, connectionId: string): void {
  const checks = readChecks(agentId);
  const check = checks.find((entry) => pending(entry) && entry.connectionId === connectionId);
  if (!check) return;
  fail(check, interrupted);
  saveChecks(agentId, checks);
}
