function count(value: unknown, upper = Number.MAX_SAFE_INTEGER): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0 && value <= upper;
}

function segmentCounts(value: unknown, expectedPlayed: unknown) {
  if (!value || typeof value !== "object") return;
  const { version, played, eligible, scored, mean, reset_eligible, errors } = value as Record<string, unknown>;
  if (version !== 1 || !count(played) || !played || (count(expectedPlayed) && played !== expectedPlayed)
      || !count(eligible, played) || !count(scored, eligible) || !count(reset_eligible, eligible)
      || !count(errors, eligible - scored)) return;
  if (scored === 0 ? mean !== null : typeof mean !== "number" || !Number.isFinite(mean) || mean < 1 || mean > 5) return;
  return { played, eligible, scored, mean: typeof mean === "number" ? mean : null, reset_eligible, errors };
}

function retryCounts(value: unknown) {
  if (!value || typeof value !== "object") return;
  const { attempted, recovered } = value as Record<string, unknown>;
  if (count(attempted) && count(recovered, attempted)) return { attempted, recovered };
}

// The replay API also uses this allowlist. Retries span all metrics, independent of clip availability.
export function qualityExtras(summary: {segment_mos?: unknown; metric_retries?: unknown}, played?: unknown) {
  const segment = segmentCounts(summary.segment_mos, played);
  const retries = retryCounts(summary.metric_retries);
  return { ...(segment && { segment }), ...(retries && { retries }) };
}
