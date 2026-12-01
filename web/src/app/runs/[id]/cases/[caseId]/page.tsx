import Link from "next/link";
import { notFound } from "next/navigation";
import { getCaseDetail } from "@/lib/jobs";
import { Badge } from "@/components/ui/badge";
import { CaseMedia } from "@/components/case-media";
import { CaseMetricsPanels } from "@/components/case-metrics";

export const dynamic = "force-dynamic";

export default async function CaseDetailPage({
  params,
}: {
  params: Promise<{ id: string; caseId: string }>;
}) {
  const { id, caseId } = await params;
  const detail = getCaseDetail(id, decodeURIComponent(caseId));
  if (!detail) notFound();

  const steps =
    (detail.caseJson as { steps?: { text: string; wait_sec: number }[] } | null)?.steps || [];
  const textMode = (detail.caseJson as { input_mode?: string } | null)?.input_mode === "text";
  const expected =
    (detail.caseJson as { expected?: string } | null)?.expected ||
    ((detail.evaluation as { result_parsed?: unknown }) ? "" : "");
  const parsed =
    (
      detail.evaluation as {
        result_parsed?: { expectation?: string; result?: string; reason?: string }[];
        mode?: string;
      } | null
    )?.result_parsed || [];
  const mode = (detail.evaluation as { mode?: string } | null)?.mode;
  const badgeLabel = mode === "adb_system_settings" ? "ADB" : mode === "adb_and_gui" ? "ADB / GUI" : "GUI";

  return (
    <div className="animate-rise space-y-8">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <Link href={`/runs/${id}`} className="text-sm text-muted-foreground hover:text-foreground">
            ← 返回任务
          </Link>
          <h1 className="mt-2 font-display text-3xl font-semibold">{detail.result.case_id}</h1>
          <p className="mt-1 text-sm text-muted-foreground">{detail.result.name}</p>
        </div>
        {detail.result.passed === true ? (
          <Badge variant="pass">{badgeLabel} PASS</Badge>
        ) : detail.result.passed === false ? (
          <Badge variant="fail">{badgeLabel} FAIL</Badge>
        ) : (
          <Badge variant="secondary">—</Badge>
        )}
      </div>

      <section className="space-y-3">
        <h2 className="font-display text-xl font-semibold">
          {textMode ? "测试步骤 / ADB 文字指令" : "测试步骤 / 音频"}
        </h2>
        <ol className="space-y-2 text-sm">
          {steps.map((s, i) => (
            <li key={i} className="rounded-md border bg-card/70 px-3 py-2">
              <span className="font-medium">
                {i + 1}. {s.text}
              </span>
              <span className="ml-2 text-muted-foreground">wait {s.wait_sec}s</span>
            </li>
          ))}
        </ol>
        {detail.job.mediaPurged && !detail.video && !(detail.frames || []).length ? (
          <p className="rounded-md border border-border bg-muted/40 px-3 py-2 text-sm text-muted-foreground">
            该任务媒体已瘦身清理（录屏/截帧/步骤音频已删除），评判文字结果仍保留。可在「任务管理」查看清理状态。
          </p>
        ) : (
          <CaseMedia audios={detail.audios} frames={detail.frames} video={detail.video} />
        )}
      </section>

      <section className="space-y-3">
        <h2 className="font-display text-xl font-semibold">预期结果</h2>
        <pre className="whitespace-pre-wrap rounded-md border bg-card/70 p-3 text-sm">
          {expected ||
            (detail.caseJson as { exceptions?: string[] } | null)?.exceptions?.join("\n") ||
            "—"}
        </pre>
      </section>

      <section className="space-y-3">
        <h2 className="font-display text-xl font-semibold">{badgeLabel} 评判</h2>
        <ul className="space-y-2">
          {parsed.length ? (
            parsed.map((p, i) => (
              <li key={i} className="rounded-md border bg-card/70 px-3 py-2 text-sm">
                <div className="font-medium">
                  {p.expectation || "预期结果"} · {p.result === "needs_review" ? "需复核" : p.result}
                </div>
                <div className="break-all text-muted-foreground">{p.reason}</div>
              </li>
            ))
          ) : (
            <li className="text-sm text-muted-foreground">无解析结果</li>
          )}
        </ul>
      </section>

      <CaseMetricsPanels
        asr={detail.asr as never}
        latency={detail.latency as never}
        mos={detail.mos as never}
        asrFrames={detail.asrFrames}
        mosAudios={detail.mosAudios}
      />

      {detail.report ? (
        <section className="space-y-3">
          <h2 className="font-display text-xl font-semibold">报告</h2>
          <pre className="whitespace-pre-wrap rounded-md border bg-card/70 p-3 text-sm">
            {detail.report}
          </pre>
        </section>
      ) : null}
    </div>
  );
}
