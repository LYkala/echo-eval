export const cloudMode = () => process.env.ECHO_EVAL_MODE === "cloud";

export type RemoteRun = {
  attempt: number;
  caseIds?: string[];
  targetAgentId?: string;
  agentId?: string;
  claimId?: string;
  command?: "pause" | "stop";
};
