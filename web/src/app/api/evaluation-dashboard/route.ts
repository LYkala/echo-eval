import { NextResponse } from "next/server";
import { parseBeijingTimestamp } from "@/lib/beijing-time";
import { controlLatencyKeys, type DashboardMetrics, type DashboardPathMetrics, type DashboardResult, type DashboardRun } from "@/lib/evaluation-dashboard-types";
import { readJobPathLatency, type JobPathLatency } from "@/lib/job-path-latency";
import { readJobsPathSuccess, type JobPathSuccess } from "@/lib/job-path-success";
import { listJobsForMetrics, readJobDashboardNote } from "@/lib/jobs";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

function pathMetrics(
  success: JobPathSuccess["fast"] | undefined,
  latency: JobPathLatency["fast"],
): DashboardPathMetrics {
  return {
    success: success && success.count > 0 ? success : null,
    latency: latency.count > 0 && latency.meanMs !== null && Number.isFinite(latency.meanMs)
      ? { meanMs: latency.meanMs, count: latency.count }
      : null,
  };
}

export async function GET() {
  const completed = listJobsForMetrics("path-success", "path-latency").flatMap((job) => {
    if (job.demo || job.status === "queued" || job.status === "running") return [];
    const at = parseBeijingTimestamp(job.startedAt ?? job.createdAt);
    return Number.isFinite(at) ? [{ job, at }] : [];
  }).sort((a, b) => a.at - b.at);
  if (!completed.length) return NextResponse.json({ runs: [] } satisfies DashboardResult);

  const successRequest = readJobsPathSuccess(completed.map(({ job }) => job));
  const latencies: Awaited<ReturnType<typeof readJobPathLatency>>[] = [];
  for (let offset = 0; offset < completed.length; offset += 3) {
    const batch = await Promise.all(
      completed.slice(offset, offset + 3).map(({ job }) => readJobPathLatency(job)),
    );
    latencies.push(...batch);
  }
  const response = await successRequest;
  const success = response.status === 200 ? response.data.items : undefined;
  const runs = completed.map(({ job, at }, index): DashboardRun => {
    const latency = latencies[index];
    const counts = success?.[job.id];
    const paths = {
      fast: pathMetrics(counts?.fast, latency.fast),
      slow: pathMetrics(counts?.slow, latency.slow),
    };
    const metrics: DashboardMetrics = {};
    for (const path of ["fast", "slow"] as const) {
      const { success } = paths[path];
      const historical = pathMetrics(undefined, latency.legacyPaths[path]).latency;
      if (success) {
        metrics[path === "fast" ? "fastSuccess" : "slowSuccess"] = {
          value: success.passed / success.count * 100, samples: `${success.passed}/${success.count} 句`,
        };
      }
      if (historical) {
        metrics[path === "fast" ? "fastLatency" : "slowLatency"] = {
          value: historical.meanMs / 1000, samples: `${historical.count} 句`,
        };
      }
    }
    for (const series of ["deviceVoice", "deviceText", "endToEnd"] as const) {
      for (const path of ["fast", "medium", "slow"] as const) {
        const { count, meanMs } = latency.control[series][path];
        if (meanMs !== null) {
          metrics[controlLatencyKeys[series][path]] = { value: meanMs, samples: `${count} 句` };
        }
      }
    }
    if (latency.asrTail.meanMs !== null) {
      metrics.asrTail = { value: latency.asrTail.meanMs, samples: "" };
    }
    return { id: job.id, datasetName: job.datasetName, at, note: readJobDashboardNote(job.id), paths, metrics };
  });
  const result: DashboardResult = {
    runs, successError: !success || response.data.error ? "部分路径成功率加载失败，请刷新重试。" : undefined,
  };
  return NextResponse.json(result, { headers: { "Cache-Control": "no-store" } });
}
