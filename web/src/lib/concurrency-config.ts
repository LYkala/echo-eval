import fs from "node:fs";
import path from "node:path";
import { ensureDir, webDataRoot } from "./paths";
import { cloudMode } from "./cloud-mode";

export const backgroundLimit = 10;
export type BackgroundSettings = { interval: number; timeout: number; enabled: number[]; text: string };
export type BackgroundPlan = Pick<BackgroundSettings, "interval" | "timeout"> & {
  engine?: "s50-batch";
  cadence?: "fixed-rate";
  lanes: { slot: number; text: string }[];
};
export type BackgroundConfig = {
  settings: BackgroundSettings;
  slots: { slot: number }[];
  capacity: number;
};

const slots = Array.from({length: backgroundLimit}, (_, index) => ({slot: index + 1}));
const defaults: BackgroundSettings = { interval: 1, timeout: 35, enabled: slots.map(row => row.slot), text: "" };
const configFile = () => path.join(webDataRoot(), "concurrency.json");
const intIn = (value: number, min: number, max: number) => Number.isInteger(value) && value >= min && value <= max;

function parseSettings(value: BackgroundSettings): BackgroundSettings {
  if (!value || !intIn(value.interval, 1, 60) || !intIn(value.timeout, 3, 90)) {
    throw Error("轮间隔需为 1 至 60 秒，回包超时需为 3 至 90 秒");
  }
  if (!Array.isArray(value.enabled) || value.enabled.length > backgroundLimit ||
      value.enabled.some(slot => !intIn(slot, 1, backgroundLimit))) throw Error("背景样本选择无效");
  if (typeof value.text !== "string" || value.text.length > 200) throw Error("背景语料最多 200 字");
  return { interval: value.interval, timeout: value.timeout, enabled: [...new Set(value.enabled)], text: value.text.trim() };
}

export function saveBackgroundSettings(value: BackgroundSettings) {
  const settings = parseSettings(value);
  const file = configFile();
  ensureDir(webDataRoot());
  fs.writeFileSync(file + ".tmp", JSON.stringify(settings), {mode: 0o600});
  fs.renameSync(file + ".tmp", file);
}

export function backgroundConfig(): BackgroundConfig {
  const file = configFile();
  let settings = defaults;
  if (fs.existsSync(file)) {
    const saved = JSON.parse(fs.readFileSync(file, "utf8")) as BackgroundSettings;
    settings = parseSettings({
      ...saved,
      // Earlier versions allowed 20 lanes and a 1-second timeout.
      enabled: Array.isArray(saved.enabled) ? saved.enabled.filter(slot => slot <= backgroundLimit) : saved.enabled,
      timeout: Number.isInteger(saved.timeout) && saved.timeout < 3 ? 3 : saved.timeout,
    });
  }
  return {settings, slots, capacity: settings.enabled.length};
}

export function makeBackgroundPlan(total: number | undefined): BackgroundPlan | undefined {
  if (total === undefined || total === 1) return;
  if (!intIn(total, 2, backgroundLimit + 1)) throw Error("总并发数需为 1 至 11 的整数");
  if (!cloudMode()) throw Error("只有云端秒控任务支持背景流");
  const {settings, slots, capacity} = backgroundConfig();
  if (total - 1 > capacity) throw Error("仅启用了 " + capacity + " 路背景样本，请调整并发数或检查秒控并发管理");
  const lanes = slots.filter(s => settings.enabled.includes(s.slot)).slice(0, total - 1)
    .map(s => ({slot: s.slot, text: settings.text}));
  return {engine: "s50-batch", cadence: "fixed-rate", interval: settings.interval, timeout: settings.timeout, lanes};
}

export function supportsBackgroundPlan(plan: BackgroundPlan, device?: {
  backgroundS50?: boolean; backgroundS50FixedRate?: boolean;
} | null) {
  return plan.cadence === "fixed-rate" ? device?.backgroundS50FixedRate === true : device?.backgroundS50 === true;
}

export function validateBackgroundPlan(plan: BackgroundPlan) {
  if (!cloudMode() || plan.engine !== "s50-batch") throw Error("该任务使用旧版背景流，请按新的 S50 背景配置重新开测");
  if (!Array.isArray(plan.lanes) || plan.lanes.length < 1 || plan.lanes.length > backgroundLimit ||
      (plan.cadence !== undefined && plan.cadence !== "fixed-rate") ||
      !intIn(plan.interval, 1, 60) || !intIn(plan.timeout, 3, 90) ||
      plan.lanes.some(lane => !lane || !intIn(lane.slot, 1, backgroundLimit) ||
        typeof lane.text !== "string" || lane.text.length > 200) ||
      new Set(plan.lanes.map(lane => lane.slot)).size !== plan.lanes.length) throw Error("S50 背景流配置无效");
}
