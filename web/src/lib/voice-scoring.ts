export type VoiceScoringSignal = { played: number | null; interrupted: boolean };
export type VoiceScoringStatus = VoiceScoringSignal & {
  processed: number | null; planned?: number; metricErrors?: string[];
  recovery?: {state: "running" | "completed" | "interrupted"; previous: number | null};
};
const errorNames = {
  asr: "ASR", timing: "时延", qa_error: "问答", text: "文本", mos: "播报 MOS", e2e_mos: "整场 MOS",
};

function count(value: unknown): number | null {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0 ? value : null;
}

// Keep only validated counters from the current authenticated Agent assignment.
export function scoringSignal(value: unknown, previous?: VoiceScoringSignal): VoiceScoringSignal | undefined {
  if (!value || typeof value !== "object") return;
  const row = value as Partial<VoiceScoringSignal>;
  if (typeof row.interrupted !== "boolean") return;
  const played = count(row.played) ?? previous?.played ?? null;
  return { played, interrupted: row.interrupted };
}

export function scoringStatus(signal: VoiceScoringSignal | undefined, summary: {
  state?: string;
  planned_rounds?: number;
  qa?: {played?:number};
  processed_played_rounds?: number;
  coverage?: { asr?: { total?: number } };
  text_status?: { pending?: number };
  metric_errors?: Record<string, unknown>;
  recovery?: {attempt?: number; previous_processed_played_rounds?: number; played_rounds?: number};
} | undefined, finalPlayed?: unknown): VoiceScoringStatus | undefined {
  const retry = summary?.recovery?.attempt === 2 ? summary.recovery : undefined;
  const played = count(signal?.played) ?? count(finalPlayed) ?? count(retry?.played_rounds) ?? count(summary?.qa?.played);
  const planned = count(summary?.planned_rounds);
  const total = count(summary?.coverage?.asr?.total);
  const pending = count(summary?.text_status?.pending) ?? 0;
  // Older reports include the live preview row and can also contain unplayed turns.
  const explicitProcessed = count(summary?.processed_played_rounds);
  const processed = explicitProcessed ??
    (total !== null && total >= pending ? total - pending : null);
  const interrupted = summary?.state === "interrupted" ||
    (summary?.state === "completed" && played !== null && explicitProcessed !== null && explicitProcessed < played) ||
    (summary?.state !== "completed" && signal?.interrupted === true);
  const recovery: VoiceScoringStatus["recovery"] = retry && {
    state: interrupted ? "interrupted" : summary?.state === "completed" ? "completed" : "running",
    previous: count(retry.previous_processed_played_rounds),
  };
  const metricErrors = Object.entries(errorNames).flatMap(([key, label]) => {
    const n = count(summary?.metric_errors?.[key]);
    return n ? [label + " " + n + " 项"] : [];
  });
  if (!interrupted && !recovery && played === null && processed === null && !metricErrors.length) return;
  return { played, processed, interrupted, ...(planned ? {planned} : {}),
    ...(metricErrors.length ? {metricErrors} : {}), ...(recovery ? {recovery} : {}) };
}
