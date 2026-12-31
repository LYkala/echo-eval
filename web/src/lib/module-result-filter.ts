import type { JobCaseStatus } from "./job-case-status";

export const moduleResultFilters = ["all", "passed", "failed", "error", "pending", "skipped", "cancelled", "running"] as const;
export type ModuleResultFilter = typeof moduleResultFilters[number];
export type ModuleBatchScope = Exclude<ModuleResultFilter, "all" | "running"> | "non_success";

export function isModuleResultFilter(value: unknown): value is ModuleResultFilter {
  return moduleResultFilters.some((filter) => filter === value);
}

export function isModuleBatchScope(value: unknown): value is ModuleBatchScope {
  return value === "non_success" || (isModuleResultFilter(value) && value !== "all" && value !== "running");
}

export function moduleStatusMatches(status: JobCaseStatus, scope: ModuleResultFilter | ModuleBatchScope) {
  if (scope === "all") return true;
  if (scope === "non_success") return status !== "passed" && status !== "running";
  return status === scope;
}
