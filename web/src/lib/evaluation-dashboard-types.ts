export type DashboardPath = "fast" | "slow";

export type DashboardPathMetrics = {
  success: { passed: number; count: number } | null;
  latency: { meanMs: number; count: number } | null;
};

export const DASHBOARD_NOTE_MAX_LENGTH = 500;

export const controlLatencyKeys = {
  deviceVoice: { fast: "deviceVoiceFast", medium: "deviceVoiceMedium", slow: "deviceVoiceSlow" },
  deviceText: { fast: "deviceTextFast", medium: "deviceTextMedium", slow: "deviceTextSlow" },
  endToEnd: { fast: "endToEndFast", medium: "endToEndMedium", slow: "endToEndSlow" },
} as const;
type ControlLatencyKeys = typeof controlLatencyKeys;
type ControlMetric = ControlLatencyKeys[keyof ControlLatencyKeys][keyof ControlLatencyKeys["endToEnd"]];
export type DashboardMetric = "fastSuccess" | "slowSuccess" | "fastLatency" | "slowLatency"
  | "asrTail" | ControlMetric;

export type DashboardSample = { value: number; samples: string };
export type DashboardMetrics = Partial<Record<DashboardMetric, DashboardSample>>;

export type DashboardRun = {
  id: string;
  datasetName: string;
  at: number;
  note: string;
  paths: Record<DashboardPath, DashboardPathMetrics>;
  metrics: DashboardMetrics;
};

export type DashboardResult = {
  runs: DashboardRun[];
  successError?: string;
};
