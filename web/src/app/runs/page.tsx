import Link from "next/link";
import { ClipboardList, Plus } from "lucide-react";
import { ensureDemoJob, listJobSummaryPage } from "@/lib/jobs";
import { parseRunListQuery, type RunListQuery } from "@/lib/run-list-query";
import { PageHeading } from "@/components/page-heading";
import { RunsListClient } from "@/components/runs-list-client";
import { Button } from "@/components/ui/button";

export const dynamic = "force-dynamic";

export default async function RunsPage({searchParams}: {searchParams: Promise<RunListQuery>}) {
  ensureDemoJob();
  const listing = listJobSummaryPage(parseRunListQuery(await searchParams));
  return (
    <div className="animate-rise space-y-6">
      <PageHeading
        icon={ClipboardList}
        title="任务管理"
        description="查看评测任务的状态和结果，或清理已结束任务的录屏。"
        actions={<Button asChild><Link href="/run"><Plus className="size-4" aria-hidden="true" />新建测试</Link></Button>}
      />
      <RunsListClient listing={listing} />
    </div>
  );
}
