import Link from "next/link";
import { History, ListTodo } from "lucide-react";
import { AgentTaskClient } from "@/components/agent-task-client";
import { PageHeading } from "@/components/page-heading";
import { Button } from "@/components/ui/button";
import { listAgentApps } from "@/lib/agent-tasks";
import { cloudMode } from "@/lib/cloud-mode";

export const dynamic = "force-dynamic";

export default function AgentTaskPage() {
  return (
    <div className="animate-rise space-y-6">
      <PageHeading
        icon={ListTodo}
        title="任务式评测"
        description="选择一个 App、S50 首页或设置页，逐项执行并验证当前可见操作。"
        actions={<Button variant="outline" asChild><Link href="/agent-task/history"><History className="size-4" aria-hidden="true" />历史任务</Link></Button>}
      />
      <AgentTaskClient apps={listAgentApps()} cloud={cloudMode()} />
    </div>
  );
}
