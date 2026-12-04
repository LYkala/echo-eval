import { EventEmitter } from "node:events";

export function isAgentBridgeRequest(request: Request): boolean {
  const key = process.env.ECHO_EVAL_AGENT_BRIDGE_KEY;
  return Boolean(key && request.headers.get("x-echo-agent-bridge-key") === key);
}

export function notifyAgentGateway(kind: "job" | "agent"): void {
  EventEmitter.prototype.emit.call(process, `echo-eval-cloud-${kind}-change`);
}
