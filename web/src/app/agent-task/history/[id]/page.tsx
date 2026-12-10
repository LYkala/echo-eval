import Link from "next/link";
import { notFound } from "next/navigation";
import { ArrowLeft, ClipboardList } from "lucide-react";
import { AgentTaskExecution } from "@/components/agent-task-execution";
import { PageHeading } from "@/components/page-heading";
import { Button } from "@/components/ui/button";
import { readAgentTask } from "@/lib/agent-tasks";
import { readCloudAgentTask } from "@/lib/cloud-agent-task";
import { cloudMode } from "@/lib/cloud-mode";

export const dynamic = "force-dynamic";

export default async function AgentTaskHistoryDetail({
  params,
  searchParams,
}: {
  params: Promise<{ id: string }>;
  searchParams: Promise<{ page?: string }>;
}) {
  const [{ id }, { page }] = await Promise.all([params, searchParams]);
  const job = cloudMode() ? readCloudAgentTask(id) : readAgentTask(id);
  if (!job || job.status === "queued" || job.status === "running") notFound();
  const back = page ? { pathname: "/agent-task/history", query: { page } } : "/agent-task/history";

  return (
    <div className="animate-rise flex min-h-0 flex-1 flex-col gap-4 sm:gap-6">
      <PageHeading
        icon={ClipboardList}
        title="探索任务详情"
        actions={<Button variant="outline" asChild><Link href={back}><ArrowLeft className="size-4" aria-hidden="true" />返回历史任务</Link></Button>}
      />
      <AgentTaskExecution job={job} />
    </div>
  );
}
