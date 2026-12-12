import type { Metadata } from "next";
import { ListTodo } from "lucide-react";
import { AgentTaskClient } from "@/components/agent-task-client";
import { PageHeading } from "@/components/page-heading";
import { AGENT_RECENT_HISTORY_LIMIT } from "@/lib/agent-task-types";
import { listAgentApps, listAgentTaskHistory } from "@/lib/agent-tasks";

export const dynamic = "force-dynamic";

const description = "从 S50 首页、设置页或指定 App 出发，模型根据截图探索可见操作，也可以围绕任务目标生成语料并验证。";
export const metadata: Metadata = { title: "探索式评测 · 秒控测试平台", description };

export default function AgentTaskPage() {
  return (
    <div className="animate-rise flex min-h-0 flex-1 flex-col gap-4 sm:gap-6">
      <PageHeading
        icon={ListTodo}
        title="探索式评测"
        description={description}
      />
      <AgentTaskClient apps={listAgentApps()} initialHistory={listAgentTaskHistory(1, AGENT_RECENT_HISTORY_LIMIT).items} />
    </div>
  );
}
