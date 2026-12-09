import type { CloudSecperfEvidence } from "./secperf-cloud-types";

export type AgentTaskStatus = "queued" | "running" | "succeeded" | "interrupted" | "error" | "cancelled";
type AgentTaskOutcome = Exclude<AgentTaskStatus, "queued" | "running">;

export type AgentTaskSelection =
  | { scope: "app"; app: string }
  | { scope: "home" | "settings" };

export type AgentCandidate = {
  target: string;
  action: "click" | "scroll";
  utterance: string;
  expected: string;
  direction?: string;
  blockedReason?: string;
};

export type AgentCoverage = {
  discovered: number;
  executed: number;
  passed: number;
  failed: number;
  inconclusive: number;
  skipped: number;
};

export type AgentEvent = {
  type: "entry" | "discovery" | "screenshot" | "step" | "dispatch" | "verification" | "secperf" | "result";
  at: string;
  step?: number;
  utterance?: string;
  expected?: string;
  image?: string;
  attempt?: number;
  elapsedMs?: number;
  reason?: string;
  target?: string;
  page?: string;
  phase?: "initial" | "restore" | "before";
  candidates?: AgentCandidate[];
  coverage?: AgentCoverage;
  cloud?: CloudSecperfEvidence | null;
  error?: string;
  outcome?: "passed" | "failed" | "inconclusive" | AgentTaskOutcome;
};

export type AgentTaskSummary = {
  id: string;
  task: string;
  selection?: AgentTaskSelection;
  status: AgentTaskStatus;
  startedAt: string;
  finishedAt?: string;
  reason?: string;
  agentId?: string;
};

export type AgentTaskView = AgentTaskSummary & {
  events: AgentEvent[];
  stopRequested?: boolean;
};

export type AgentTaskHistoryPage = {
  items: AgentTaskSummary[];
  page: number;
  pageSize: number;
  total: number;
  totalPages: number;
};
