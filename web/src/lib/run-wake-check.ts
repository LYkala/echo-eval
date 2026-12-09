import type { JobMeta } from "./jobs";

type WakeCheckJob = Pick<JobMeta, "taskType" | "backend" | "params">;

function requestedWakeCheck({ taskType, params }: WakeCheckJob): boolean | undefined {
  if ((taskType && taskType !== "sec-control") || params?.use_text_interface || params?.wake_enabled === false) {
    return undefined;
  }
  return params?.wake_check_enabled;
}

export function needsWakeCheckControl(job: WakeCheckJob): boolean {
  return requestedWakeCheck(job) === false || allowsWakeOnlyModel(job);
}

export function allowsWakeOnlyModel(job: WakeCheckJob): boolean {
  return job.backend === "mock" && requestedWakeCheck(job) === true;
}
