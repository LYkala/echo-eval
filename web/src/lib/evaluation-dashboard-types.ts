export const DASHBOARD_NOTE_MAX_LENGTH = 500;

export type DashboardKind = "sec-control" | "dialogue-voice";
export type DashboardMetric = "fastSuccess" | "slowSuccess" | "fastLatency" | "slowLatency"
  | "asrAccuracy" | "replyQuality" | "firstAudio" | "asrFirst" | "ttsMos" | "dialogueMos";

export type DashboardSample = { value: number; samples: string };
export type DashboardMetrics = Partial<Record<DashboardMetric, DashboardSample>>;

export type DashboardRun = {
  id: string;
  datasetName: string;
  at: number;
  note: string;
  attempt?: number;
  metrics: DashboardMetrics;
};

export type DashboardResult = {
  runs: DashboardRun[];
  warning?: string;
};
