import Link from "next/link";
import { History, ListTodo } from "lucide-react";
import { AgentTaskClient } from "@/components/agent-task-client";
import { PageHeading } from "@/components/page-heading";
import { Button } from "@/components/ui/button";
import { cloudMode } from "@/lib/cloud-mode";

export const dynamic = "force-dynamic";

export default function AgentTaskPage() {
  return (
    <div className="animate-rise space-y-6">
      <PageHeading
        icon={ListTodo}
        title="任务式评测"
        description="输入任务，模型根据 S50 截图生成语料并通过文字接口执行。"
        actions={<Button variant="outline" asChild><Link href="/agent-task/history"><History className="size-4" aria-hidden="true" />历史任务</Link></Button>}
      />
      <AgentTaskClient cloud={cloudMode()} />
    </div>
  );
}
