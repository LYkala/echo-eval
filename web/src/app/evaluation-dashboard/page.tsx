import { ChartNoAxesCombined } from "lucide-react";
import { EvaluationDashboard } from "@/components/evaluation-dashboard";
import { PageHeading } from "@/components/page-heading";

export default function EvaluationDashboardPage() {
  return (
    <div className="animate-rise space-y-6">
      <PageHeading
        icon={ChartNoAxesCombined}
        title="评测结果看板"
        description="按任务开始时间查看秒控成功率、ASR 尾字时延和分路径操控时延。"
      />
      <EvaluationDashboard />
    </div>
  );
}
