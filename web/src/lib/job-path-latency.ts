import { readFile } from "node:fs/promises";
import path from "node:path";
import type { JobMeta } from "./jobs";

type ActualPath = "fast" | "medium" | "slow";
export type JobPathLatency = Record<ActualPath, { count: number; meanMs: number | null }>;

type StepKey = { index?: number };
type Latency = StepKey & {
  actual_path?: ActualPath | null;
  mode?: string;
  start_event?: string;
  end_event?: string;
  status?: string;
  start_at?: string;
  action_started_at?: string | null;
  action_ended_at?: string | null;
  start_offset_sec?: number;
  latency_start_offset_sec?: number;
  play_end_offset_sec?: number;
  action_offset_sec?: number;
};
type TimelineStep = StepKey & {
  latency?: Latency;
  broadcast_started_at?: string;
  latency_started_at?: string;
  play_ended_at?: string;
  latency_start_offset_sec?: number;
  play_end_offset_sec?: number;
};
type LatencySummary = { mode?: string; start_event?: string; end_event?: string; enabled?: boolean; utterances?: Latency[] };
type Sample = { actualPath: ActualPath; milliseconds: number };

const cache = new Map<string, { version: string; until: number; stats: Promise<JobPathLatency> }>();

async function readJson<T>(dir: string, filename: string): Promise<T | undefined> {
  try {
    return JSON.parse(await readFile(path.join(dir, filename), "utf8")) as T;
  } catch {
    return undefined;
  }
}

function indexed<T extends StepKey>(steps?: T[]): Map<number, T> {
  const map = new Map<number, T>();
  if (Array.isArray(steps)) {
    steps.forEach((step, position) => {
      if (step && typeof step === "object") map.set(step.index ?? position + 1, step);
    });
  }
  return map;
}

function timestamp(value: unknown): { epochMs: number; fractionUs: number } | undefined {
  if (typeof value !== "string") return undefined;
  const match = /^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?(Z|[+-]\d{2}:\d{2})?$/.exec(value.trim());
  if (!match) return undefined;
  // Parse the whole seconds and fractional microseconds separately to avoid
  // dropping the device-clock precision in Date.parse's millisecond result.
  const epochMs = Date.parse(`${match[1]}T${match[2]}${match[4] ?? "Z"}`);
  if (!Number.isFinite(epochMs)) return undefined;
  return { epochMs, fractionUs: Number((match[3] ?? "").slice(0, 6).padEnd(6, "0")) };
}

function latencyMilliseconds(row: Latency, step: TimelineStep | undefined, summary: LatencySummary | undefined): number | undefined {
  const recorded = step?.latency;
  const status = row.status ?? recorded?.status;
  if (status && status !== "measured" && status !== "action_before_start") return undefined;

  const startEvent = row.start_event ?? recorded?.start_event ?? summary?.start_event;
  const broadcastStart = startEvent === "text_broadcast_start" ? timestamp(step?.broadcast_started_at) : undefined;
  const start = timestamp(row.start_at) ?? timestamp(recorded?.start_at) ?? broadcastStart
    ?? timestamp(step?.latency_started_at) ?? timestamp(step?.play_ended_at);
  const endEvent = row.end_event ?? recorded?.end_event ?? summary?.end_event;
  const end = endEvent === "action_end"
    ? timestamp(row.action_ended_at) ?? timestamp(recorded?.action_ended_at)
    : timestamp(row.action_started_at) ?? timestamp(recorded?.action_started_at);
  if (start && end) {
    return end.epochMs - start.epochMs + (end.fractionUs - start.fractionUs) / 1000;
  }

  // Older offline measurements used offsets on the same recording clock.
  if (status !== "measured" || (row.mode ?? recorded?.mode ?? summary?.mode) !== "offline_video") return undefined;
  const startOffset = row.start_offset_sec ?? row.latency_start_offset_sec ?? row.play_end_offset_sec
    ?? recorded?.start_offset_sec ?? recorded?.latency_start_offset_sec ?? recorded?.play_end_offset_sec
    ?? step?.latency_start_offset_sec ?? step?.play_end_offset_sec;
  const endOffset = row.action_offset_sec ?? recorded?.action_offset_sec;
  return typeof startOffset === "number" && Number.isFinite(startOffset)
    && typeof endOffset === "number" && Number.isFinite(endOffset)
    ? Math.round((endOffset - startOffset) * 1_000_000) / 1000
    : undefined;
}

async function readSamples(dir: string): Promise<Sample[]> {
  const [timeline, savedSummary] = await Promise.all([
    readJson<{ steps?: TimelineStep[] }>(dir, "timeline.json"),
    readJson<LatencySummary>(dir, "latency_summary.json"),
  ]);
  const summary = savedSummary ?? (await readJson<{ latency?: LatencySummary }>(dir, "run_meta.json"))?.latency;
  if (summary?.enabled === false) return [];

  const timelineSteps = indexed(timeline?.steps);
  const summarySteps = indexed(summary?.utterances);
  const indices = new Set([...timelineSteps.keys(), ...summarySteps.keys()]);
  const samples: Sample[] = [];
  for (const index of indices) {
    const step = timelineSteps.get(index);
    const recorded = summarySteps.get(index) ?? {};
    const actualPath = recorded.actual_path ?? step?.latency?.actual_path;
    if (actualPath !== "fast" && actualPath !== "medium" && actualPath !== "slow") continue;

    const milliseconds = latencyMilliseconds(recorded, step, summary);
    if (milliseconds !== undefined) samples.push({ actualPath, milliseconds });
  }
  return samples;
}

function currentCaptures(job: JobMeta): string[] {
  const captures = new Map<string, string>();
  for (const result of job.results ?? []) {
    if (result.run_dir) captures.set(result.case_id, result.run_dir);
  }
  for (const current of job.progress?.cases ?? []) {
    if (current.run_dir) {
      captures.set(current.case_id, current.run_dir);
    } else if (current.path_labels !== undefined || ["pending", "queued", "running", "skipped"].includes(current.status)) {
      // A new attempt without a capture supersedes the old result.
      captures.delete(current.case_id);
    }
  }
  return [...captures.values()];
}

async function aggregate(captures: string[]): Promise<JobPathLatency> {
  const totals = { fast: { sum: 0, count: 0 }, medium: { sum: 0, count: 0 }, slow: { sum: 0, count: 0 } };
  for (let i = 0; i < captures.length; i += 8) {
    const batch = await Promise.all(captures.slice(i, i + 8).map(readSamples));
    for (const samples of batch) {
      for (const { actualPath, milliseconds } of samples) {
        totals[actualPath].sum += milliseconds;
        totals[actualPath].count++;
      }
    }
  }
  const metric = ({ count, sum }: { count: number; sum: number }) => ({ count, meanMs: count ? sum / count : null });
  return { fast: metric(totals.fast), medium: metric(totals.medium), slow: metric(totals.slow) };
}

export async function readJobPathLatency(job: JobMeta): Promise<JobPathLatency> {
  const captures = currentCaptures(job);
  if (job.status === "queued" || job.status === "running") return aggregate(captures);

  const version = JSON.stringify([job.startedAt, job.finishedAt, captures]);
  const now = Date.now();
  const cached = cache.get(job.id);
  if (cached && cached.version === version && cached.until > now) return cached.stats;

  const stats = aggregate(captures);
  cache.delete(job.id);
  if (cache.size >= 64) {
    const oldest = cache.keys().next().value;
    if (oldest !== undefined) cache.delete(oldest);
  }
  cache.set(job.id, { version, until: now + 60_000, stats });
  return stats;
}
