"use client";

import { Button } from "@/components/ui/button";
import { evaluationLabels } from "@/lib/evaluation-label";

const filterLabels = { all: "全部", ...evaluationLabels, unlabeled: "未标注" };

export type EvaluationLabelFilterValue = keyof typeof filterLabels;

const options = Object.entries(filterLabels) as [EvaluationLabelFilterValue, string][];

export function EvaluationLabelFilter({
  value,
  onChange,
  includeUnlabeled = false,
}: {
  value: EvaluationLabelFilterValue;
  onChange: (value: EvaluationLabelFilterValue) => void;
  includeUnlabeled?: boolean;
}) {
  return (
    <div role="group" aria-label="按评测标签筛选" className="flex flex-wrap items-center gap-1.5">
      <span className="mr-1 text-sm text-muted-foreground">评测标签</span>
      {options.filter(([label]) => includeUnlabeled || label !== "unlabeled").map(([label, name]) => (
        <Button key={label} type="button" size="sm" variant={value === label ? "secondary" : "ghost"}
          aria-pressed={value === label} onClick={() => onChange(label)}>
          {name}
        </Button>
      ))}
    </div>
  );
}
