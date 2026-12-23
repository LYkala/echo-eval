import { isEvaluationLabel, type EvaluationLabel } from "./evaluation-label";
import { pageSizes } from "./run-case-list-query";

export const runPageSizes = pageSizes;
export type RunListQuery = Partial<Record<"label" | "page" | "pageSize", string | string[]>>;
export type RunListSelection = {
  label: EvaluationLabel | "all";
  page: number;
  pageSize: (typeof runPageSizes)[number];
};

export function parseRunListQuery(query: RunListQuery): RunListSelection {
  const requestedPage = typeof query.page === "string" && /^\d+$/.test(query.page) ? Number(query.page) : 1;
  return {
    label: isEvaluationLabel(query.label) ? query.label : "all",
    page: Number.isSafeInteger(requestedPage) && requestedPage > 0 ? requestedPage : 1,
    pageSize: runPageSizes.find(size => String(size) === query.pageSize) ?? runPageSizes[0],
  };
}

export function runListHref({label, page, pageSize}: RunListSelection) {
  const params = new URLSearchParams();
  if (label !== "all") params.set("label", label);
  if (pageSize !== runPageSizes[0]) params.set("pageSize", String(pageSize));
  if (page > 1) params.set("page", String(page));
  const query = params.toString();
  return query ? `/runs?${query}` : "/runs";
}
