import fs from "node:fs";
import path from "node:path";
import { cloudAgentSettings } from "./cloud-agent-config";
import { webDataRoot } from "./paths";

export type AgentState = {
  agentId: string;
  onlineAt: string;
  deviceOk: boolean;
  detail: string;
};

const statePath = () => path.join(webDataRoot(), "agent.json");

export function updateAgentState(state: AgentState) {
  const target = statePath();
  fs.mkdirSync(path.dirname(target), { recursive: true });
  fs.writeFileSync(`${target}.tmp`, JSON.stringify(state));
  fs.renameSync(`${target}.tmp`, target);
}

export function getAgentState(): AgentState | null {
  try {
    const state = JSON.parse(fs.readFileSync(statePath(), "utf8")) as AgentState;
    const { agentId, updatedAt } = cloudAgentSettings();
    const onlineAt = Date.parse(state.onlineAt);
    return state.agentId === agentId && (!updatedAt || onlineAt > Date.parse(updatedAt)) &&
      Date.now() - onlineAt < 60_000 ? state : null;
  } catch {
    return null;
  }
}
