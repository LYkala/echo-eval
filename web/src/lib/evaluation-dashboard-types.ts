export const DASHBOARD_NOTE_MAX_LENGTH = 500;

export type DashboardKind = "sec-control" | "dialogue-voice";
export const controlLatencyKeys = {
  deviceVoice: { fast: "deviceVoiceFast", medium: "deviceVoiceMedium", slow: "deviceVoiceSlow" },
  deviceText: { fast: "deviceTextFast", medium: "deviceTextMedium", slow: "deviceTextSlow" },
  endToEnd: { fast: "endToEndFast", medium: "endToEndMedium", slow: "endToEndSlow" },
} as const;
type ControlLatencyKeys = typeof controlLatencyKeys;
type ControlMetric = ControlLatencyKeys[keyof ControlLatencyKeys][keyof ControlLatencyKeys["endToEnd"]];
export type DashboardMetric = "fastSuccess" | "slowSuccess" | "fastLatency" | "slowLatency"
  | "asrTail" | "asrAccuracy" | "replyQuality" | "firstAudio" | "asrFirst" | "ttsMos" | "dialogueMos" | ControlMetric;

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
