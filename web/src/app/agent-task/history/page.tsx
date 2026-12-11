import Link from "next/link";
import { ArrowLeft, ArrowRight, History } from "lucide-react";
import { AgentTaskStatusBadge } from "@/components/agent-task-execution";
import { PageHeading } from "@/components/page-heading";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { listAgentTaskHistory } from "@/lib/agent-tasks";
import { formatBeijingLog, formatBeijingTime } from "@/lib/beijing-time";
import { listCloudAgentTaskHistory } from "@/lib/cloud-agent-task";
import { cloudMode } from "@/lib/cloud-mode";

export const dynamic = "force-dynamic";

const historyPath = "/agent-task/history";
const pageSize = 10;

export default async function AgentTaskHistoryPage({
  searchParams,
}: {
  searchParams: Promise<{ page?: string }>;
}) {
  const query = await searchParams;
  const listHistory = cloudMode() ? listCloudAgentTaskHistory : listAgentTaskHistory;
  const { items, page, total, totalPages } = listHistory(Number(query.page ?? 1), pageSize);

  return (
    <div className="animate-rise space-y-6">
      <PageHeading
        icon={History}
        title="探索式评测历史"
        description="回看模型生成的语料、每步执行截图、验证结果和人工标记。"
        actions={<Button variant="outline" asChild><Link href="/agent-task"><ArrowLeft className="size-4" aria-hidden="true" />返回探索式评测</Link></Button>}
      />
      <Card>
        {items.length ? (
          <>
            <ul className="divide-y" aria-label="已结束的探索式评测">
              {items.map((job) => (
                <li key={job.id} className="flex flex-wrap items-center justify-between gap-4 px-5 py-4 sm:px-6">
                  <div className="min-w-0 flex-1 basis-72 space-y-1.5">
                    <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
                      <p className="font-semibold [overflow-wrap:anywhere]">{job.task}</p>
                      <AgentTaskStatusBadge status={job.status} />
                    </div>
                    {job.goal && <p className="line-clamp-2 text-sm [overflow-wrap:anywhere]">{job.goal}</p>}
                    <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs tabular-nums text-muted-foreground">
                      <span>{job.useTextInterface ? "ADB 文字" : "语音外放"}</span>
                      <span>开始 <time dateTime={job.startedAt}>{formatBeijingTime(job.startedAt)}</time></span>
                      {job.finishedAt && <span>结束 <time dateTime={job.finishedAt}>{formatBeijingTime(job.finishedAt)}</time></span>}
                      {job.agentId && <span>设备 {job.agentId}</span>}
                    </div>
                    {job.reason && <p className="line-clamp-2 text-sm text-muted-foreground [overflow-wrap:anywhere]">{formatBeijingLog(job.reason)}</p>}
                  </div>
                  <Button variant="outline" size="sm" asChild>
                    <Link prefetch={false} href={{ pathname: `${historyPath}/${job.id}`, query: { page } }}>
                      查看详情 <ArrowRight className="size-3.5" aria-hidden="true" />
                    </Link>
                  </Button>
                </li>
              ))}
            </ul>
            <nav aria-label="历史任务分页" className="flex flex-wrap items-center justify-between gap-3 border-t px-5 py-3 text-sm text-muted-foreground sm:px-6">
              <p>共 {total} 条 · 第 {page} / {totalPages} 页</p>
              {totalPages > 1 && (
                <div className="flex gap-2">
                  {page > 1 && <Button variant="outline" size="sm" asChild><Link href={{ pathname: historyPath, query: { page: page - 1 } }}>上一页</Link></Button>}
                  {page < totalPages && <Button variant="outline" size="sm" asChild><Link href={{ pathname: historyPath, query: { page: page + 1 } }}>下一页</Link></Button>}
                </div>
              )}
            </nav>
          </>
        ) : <CardContent className="py-10 text-center text-sm text-muted-foreground">暂无已结束的任务。</CardContent>}
      </Card>
    </div>
  );
}
