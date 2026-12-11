import type { Metadata } from "next";
import Link from "next/link";
import { History, ListTodo } from "lucide-react";
import { AgentTaskClient } from "@/components/agent-task-client";
import { PageHeading } from "@/components/page-heading";
import { Button } from "@/components/ui/button";
import { AGENT_RECENT_HISTORY_LIMIT } from "@/lib/agent-task-types";
import { listCloudAgentTaskHistory } from "@/lib/cloud-agent-task";
import { listAgentApps, listAgentTaskHistory } from "@/lib/agent-tasks";
import { cloudMode } from "@/lib/cloud-mode";

export const dynamic = "force-dynamic";

const description = "从 S50 首页、设置页或指定 App 出发，模型根据截图发现可见操作，生成语料并逐步验证结果。";
export const metadata: Metadata = { title: "探索式评测 · 秒控测试平台", description };

export default function AgentTaskPage() {
  const cloud = cloudMode();
  const history = cloud ? listCloudAgentTaskHistory(1, AGENT_RECENT_HISTORY_LIMIT)
    : listAgentTaskHistory(1, AGENT_RECENT_HISTORY_LIMIT);
  return (
    <div className="animate-rise flex min-h-0 flex-1 flex-col gap-4 sm:gap-6">
      <PageHeading
        icon={ListTodo}
        title="探索式评测"
        description={description}
        actions={<Button variant="outline" asChild><Link href="/agent-task/history"><History className="size-4" aria-hidden="true" />历史任务</Link></Button>}
      />
      <AgentTaskClient apps={listAgentApps()} cloud={cloud} initialHistory={history.items} />
    </div>
  );
}
