import fs from "node:fs";
import path from "node:path";

// The batch report is Agent input. Only show local labels and bounded numbers.
const stages = {
  preflight: ["准备检查", { connect: "连接设备", samples: "检查声纹素材", helper: "加载声纹工具",
    ready: "检查待唤醒状态", site: "核对站点和语言", cleanup: "清理声纹工具" }],
  members: ["成员库检查", { capacity: "读取容量", plan: "制定分组计划", status: "读取成员状态",
    verify: "核对成员和开关", identity: "确认设备身份" }],
  registration: ["声纹注册", { locale: "切换语言", enroll: "请求注册", save: "核验与保存注册结果",
    sizes: "读取声纹大小", grouping: "确认分组" }],
  switch: ["切组", { ready: "检查设备状态", marker: "记录恢复信息", activate: "激活成员",
    verify: "复核成员和开关", restart: "重启语音助手" }],
  restore: ["恢复", { identity: "核对设备身份", locale: "恢复语言", activate: "还原成员",
    verify: "复核成员和开关", restart: "重启语音助手", marker: "处理恢复记录", interrupted: "中断后恢复" }],
} as const;

const errors = {
  illegal_state: "状态异常（IllegalStateException）", timeout: "操作超时", io: "读写异常",
  invalid: "数据校验失败", runtime: "运行异常", unknown: "未知异常",
};

function integer(value: unknown, min: number, max: number): value is number {
  return typeof value === "number" && Number.isInteger(value) && value >= min && value <= max;
}

function failureLabel(value: unknown, restoreOnly = false) {
  if (!value || typeof value !== "object" || Array.isArray(value)) return;
  const { stage, step, error, receipt, http_status, business_code } = value as Record<string, unknown>;
  if (typeof stage !== "string" || !Object.hasOwn(stages, stage) || (restoreOnly && stage !== "restore")) return;
  const [title, steps] = stages[stage as keyof typeof stages];
  if (typeof step !== "string" || !Object.hasOwn(steps, step)
    || typeof error !== "string" || !Object.hasOwn(errors, error)) return;
  const parts = [title + "失败", (steps as Record<string, string>)[step], errors[error as keyof typeof errors]];
  if (stage === "registration" && (step === "enroll" || step === "save")) {
    if (receipt === "accepted" && integer(http_status, 200, 299) && business_code === 0) {
      parts.push("已收到成功状态码，注册结果或本机保存未确认");
    } else if (receipt === "rejected") {
      parts.push("注册未确认成功");
    } else {
      parts.push("无有效注册回执");
      return parts.join(" · ");
    }
    if (integer(http_status, 100, 599)) parts.push("HTTP " + http_status);
    if (integer(business_code, -2147483648, 2147483647)) parts.push("业务码 " + business_code);
  }
  return parts.join(" · ");
}

export function readVoiceprintDiagnostic(dir: string) {
  try {
    // Registration can fail before the first question or any quality report.
    const batch = JSON.parse(fs.readFileSync(path.join(dir, "batch", "summary.json"), "utf8"));
    const data = batch?.voiceprint_diagnostic;
    if (data?.version !== 1) return;
    const failure = failureLabel(data.failure);
    const restoreFailure = failureLabel(data.restore_failure, true);
    if (!failure && !restoreFailure) return;

    const counts = [];
    if (data.capacity === 3 || data.capacity === 32) counts.push("每库容量 " + data.capacity);
    for (const [key, label] of Object.entries({ speakers: "说话人数", registered: "新注册", reused: "复用", groups: "已确认组数" })) {
      if (integer(data[key], 0, 100000)) counts.push(label + " " + data[key]);
    }
    const restoration = data.restored === true
      ? restoreFailure ? "后续恢复已确认" : "已恢复或无需恢复"
      : data.restored === false || restoreFailure
        ? "恢复未确认，请先在现场核对原成员和开关" : "未记录恢复状态";
    return { failure, restoreFailure, counts: counts.join(" · "), restoration, noPlayback: batch.played_rounds === 0 };
  } catch {
    return;
  }
}
