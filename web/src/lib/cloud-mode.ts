export const cloudMode = () => process.env.ECHO_EVAL_MODE === "cloud";

export type RemoteRun = {
  attempt: number;
  caseIds?: string[];
  targetAgentId?: string;
  agentId?: string;
  claimId?: string;
  resumableRun?: boolean;
  command?: "pause" | "stop";
  stopRequestedAt?: number;
  forceStopPending?: true;
};
