import fs from "node:fs";
import path from "node:path";
import { listCloudAgents, validAgentId, type CloudAgentDevice, type CloudAgentRegistration } from "./cloud-agent-config";
import { webDataRoot } from "./paths";

export type AgentState = {
  agentId: string;
  onlineAt: string;
  deviceOk: boolean;
  detail: string;
  connectionId?: string;
};

type StoredAgentState = AgentState & { disconnected?: boolean };
const statePath = () => path.join(webDataRoot(), "agent.json");
const heartbeatTimeoutMs = 60_000;

function isState(value: unknown): value is StoredAgentState {
  if (!value || typeof value !== "object") return false;
  const state = value as Partial<StoredAgentState>;
  return validAgentId(state.agentId) && typeof state.onlineAt === "string" && Number.isFinite(Date.parse(state.onlineAt)) &&
    typeof state.deviceOk === "boolean" && typeof state.detail === "string" &&
    (state.connectionId === undefined || typeof state.connectionId === "string") &&
    (state.disconnected === undefined || typeof state.disconnected === "boolean");
}

function readStates(): Map<string, StoredAgentState> {
  try {
    const saved = JSON.parse(fs.readFileSync(statePath(), "utf8"));
    const entries: unknown[] = saved?.version === 1 && Array.isArray(saved.states) ? saved.states : [saved];
    return new Map(entries.filter(isState).map((state) => [state.agentId, state]));
  } catch {
    return new Map();
  }
}

function writeStates(states: Map<string, StoredAgentState>) {
  const target = statePath();
  fs.mkdirSync(path.dirname(target), { recursive: true });
  fs.writeFileSync(`${target}.tmp`, JSON.stringify({ version: 1, states: [...states.values()] }), { mode: 0o600 });
  fs.renameSync(`${target}.tmp`, target);
}

export function connectAgentState(state: AgentState & { connectionId: string }) {
  const states = readStates();
  states.set(state.agentId, state);
  writeStates(states);
}

export function updateAgentState(state: AgentState): boolean {
  const states = readStates();
  const previous = states.get(state.agentId);
  if (state.connectionId) {
    if (previous?.connectionId !== state.connectionId || previous.disconnected) return false;
  } else if (previous?.connectionId && !previous.disconnected) {
    return false;
  }
  states.set(state.agentId, state);
  writeStates(states);
  return true;
}

export function disconnectAgentState(agentId: string, connectionId: string) {
  const states = readStates();
  const current = states.get(agentId);
  if (current?.connectionId !== connectionId || current.disconnected) return;
  states.set(agentId, { ...current, disconnected: true });
  writeStates(states);
}

function registeredState(agent: CloudAgentRegistration, state?: StoredAgentState): StoredAgentState | undefined {
  if (!state || (agent.createdAt && Date.parse(state.onlineAt) < Date.parse(agent.createdAt))) return undefined;
  return state;
}

function isOnline(agent: CloudAgentRegistration, state?: StoredAgentState): boolean {
  const serverId = process.env.ECHO_EVAL_AGENT_SERVER_ID;
  if (!agent.enabled || !state?.connectionId || state.disconnected ||
      (serverId && !state.connectionId.startsWith(`${serverId}:`))) return false;
  const lastSeen = Date.parse(state.onlineAt);
  return Date.now() - lastSeen < heartbeatTimeoutMs &&
    (!agent.authorizationChangedAt || lastSeen > Date.parse(agent.authorizationChangedAt));
}

function toDevice(agent: CloudAgentRegistration, previous?: StoredAgentState): CloudAgentDevice {
  const state = registeredState(agent, previous);
  return {
    agentId: agent.agentId,
    name: agent.name,
    enabled: agent.enabled,
    createdAt: agent.createdAt,
    updatedAt: agent.updatedAt,
    online: isOnline(agent, state),
    deviceOk: state?.deviceOk ?? null,
    lastSeenAt: state?.onlineAt ?? null,
    detail: state?.detail ?? "",
  };
}

export function cloudAgentDevice(agent: CloudAgentRegistration): CloudAgentDevice {
  return toDevice(agent, readStates().get(agent.agentId));
}

export function listCloudAgentDevices(): CloudAgentDevice[] {
  const states = readStates();
  return listCloudAgents().map((agent) => toDevice(agent, states.get(agent.agentId)));
}

export function getAgentState(agentId?: string): AgentState | null {
  const states = readStates();
  const online: AgentState[] = [];
  for (const agent of listCloudAgents()) {
    if (agentId && agent.agentId !== agentId) continue;
    const state = registeredState(agent, states.get(agent.agentId));
    if (state && isOnline(agent, state)) online.push(state);
  }
  return online.sort((a, b) => Number(b.deviceOk) - Number(a.deviceOk) || b.onlineAt.localeCompare(a.onlineAt))[0] ?? null;
}
