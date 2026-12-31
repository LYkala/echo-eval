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

function record(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === "object" && !Array.isArray(value);
}

function healthCounts(value: unknown, expectedPlayed: unknown, expectedProcessed: unknown) {
  if (!record(value)) return;
  const { version, played, processed, captured, measured, audio_only, models, issues } = value;
  if (version !== 1 || !count(played) || !count(processed, played)
      || (expectedPlayed !== undefined && played !== expectedPlayed)
      || (expectedProcessed !== undefined && processed !== expectedProcessed)
      || !count(captured, processed) || !count(measured, processed) || !count(audio_only, processed)
      || !record(models) || !record(issues)) return;
  // A turn can contribute multiple model items and belong to multiple review groups.
  const { scored, failed, reused } = models;
  const { capture, acoustic, response, scoring, insufficient } = issues;
  if (!count(scored) || !count(failed) || !count(reused) || !count(scored + failed + reused)
      || !count(capture, processed) || !count(acoustic, processed) || !count(response, processed)
      || !count(scoring, processed) || !count(insufficient, processed)) return;
  return {
    played, processed, captured, measured, audio_only,
    models: { scored, failed, reused },
    issues: { capture, acoustic, response, scoring, insufficient },
  };
}

// The replay API also uses this allowlist. Retries span all metrics, independent of clip availability.
export function qualityExtras(summary: {
  segment_mos?: unknown; metric_retries?: unknown; platform_health?: unknown; processed_played_rounds?: unknown;
}, played?: unknown) {
  const segment = segmentCounts(summary.segment_mos, played);
  const retries = retryCounts(summary.metric_retries);
  const health = healthCounts(summary.platform_health, played, summary.processed_played_rounds);
  return { ...(segment && { segment }), ...(retries && { retries }), ...(health && { health }) };
}
