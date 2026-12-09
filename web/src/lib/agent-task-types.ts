export type AgentTaskStatus = "queued" | "running" | "succeeded" | "interrupted" | "error" | "cancelled";
type AgentTaskOutcome = Exclude<AgentTaskStatus, "queued" | "running">;

export type AgentEvent = {
  type: "screenshot" | "step" | "dispatch" | "verification" | "result";
  at: string;
  step?: number;
  utterance?: string;
  expected?: string;
  image?: string;
  attempt?: number;
  elapsedMs?: number;
  reason?: string;
  outcome?: "passed" | "failed" | AgentTaskOutcome;
};

export type AgentTaskSummary = {
  id: string;
  task: string;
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
