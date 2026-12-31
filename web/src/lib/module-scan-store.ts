import fs from "node:fs";
import path from "node:path";
import { createHash, randomUUID } from "node:crypto";
import { notifyAgentGateway } from "./agent-bridge";
import { ensureDir, webDataRoot } from "./paths";

export const MODULE_MAX_FRAMES = 40;
export const moduleIdValid = (value: unknown): value is string =>
  typeof value === "string" && /^module_[0-9a-f-]{36}$/.test(value);
export const modulePackageValid = (value: unknown): value is string =>
  typeof value === "string" && value.length <= 160 && /^[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z0-9_]+)+$/.test(value);

export type ModuleConfig = { agentId: string; app: string; tab: string; packageName: string; maxFrames: number; textMode: boolean };
export type ModuleNode = { labels: string[]; box: number[]; clickable: boolean; resource: string };
export type ModuleFrame = { index: number; width: number; height: number; vertical: number; horizontal: number; row: number; nodes: ModuleNode[] };
export type ModuleElement = {
  name: string; section: string; imageText: string[]; format: "text" | "icon" | "art" | "video";
  bounds: number[]; expected: string; risk: boolean; frame: number; anchor?: string; spokenName?: string; utterance?: string; caseId?: string;
};
export type ModuleScan = ModuleConfig & {
  id: string; createdAt: string; connectionId: string; expiresAt: number;
  status: "queued" | "scanning" | "recognizing" | "started" | "error";
  frameCount: number; recognized: number; complete?: boolean; error?: string;
  elements?: ModuleElement[]; datasetId?: string; jobId?: string; executable?: number;
};

const root = () => path.join(webDataRoot(), "module-scans");
const scanDir = (id: string) => path.join(root(), id);
const metaFile = (id: string) => path.join(scanDir(id), "scan.json");
const activeFile = (agentId: string) => path.join(root(), `${createHash("sha256").update(agentId).digest("hex")}.active`);
export const moduleImage = (id: string, index: number) => path.join(scanDir(id), `${index}.png`);
export const activeModuleStatus = (status: ModuleScan["status"]) => ["queued", "scanning", "recognizing"].includes(status);

export function saveModuleScan(scan: ModuleScan, timeoutMs?: number) {
  if (timeoutMs !== undefined) scan.expiresAt = Date.now() + timeoutMs;
  const file = metaFile(scan.id);
  fs.writeFileSync(`${file}.tmp`, JSON.stringify(scan), { mode: 0o600 });
  fs.renameSync(`${file}.tmp`, file);
}

export function readModuleScan(id: string): ModuleScan | null {
  if (!moduleIdValid(id)) return null;
  try {
    const scan = JSON.parse(fs.readFileSync(metaFile(id), "utf8")) as ModuleScan;
    if (activeModuleStatus(scan.status) && Date.now() >= scan.expiresAt) {
      scan.status = "error";
      scan.error = "模块测试阶段超时，可以重新发起采集。";
      saveModuleScan(scan);
    }
    return scan;
  } catch {
    return null;
  }
}

function* storedScans() {
  if (!fs.existsSync(root())) return;
  for (const id of fs.readdirSync(root())) {
    const scan = readModuleScan(id);
    if (scan) yield scan;
  }
}

export function publicModuleScan(scan: ModuleScan, details = false) {
  const { id, createdAt, agentId, app, tab, packageName, maxFrames, textMode, status, frameCount, recognized,
    complete, error, datasetId, jobId, executable, elements } = scan;
  return { id, createdAt, agentId, app, tab, packageName, maxFrames, textMode, status, frameCount, recognized,
    complete, error, datasetId, jobId, executable, elementCount: elements?.length ?? 0,
    ...(details && elements ? { elements } : {}) };
}

export function listModuleScans() {
  return Array.from(storedScans()).sort((a, b) => b.createdAt.localeCompare(a.createdAt))
    .slice(0, 15).map((scan) => publicModuleScan(scan));
}

export function activeModuleScan(agentId: string): ModuleScan | undefined {
  try {
    const scan = readModuleScan(fs.readFileSync(activeFile(agentId), "utf8"));
    if (scan?.agentId === agentId && activeModuleStatus(scan.status)) return scan;
  } catch { /* No active scan for this device. */ }
}

export function queueModuleScan(config: ModuleConfig, connectionId: string): ModuleScan {
  const scan: ModuleScan = { ...config, id: `module_${randomUUID()}`, connectionId,
    createdAt: new Date().toISOString(), expiresAt: 0, status: "queued", frameCount: 0, recognized: 0 };
  ensureDir(scanDir(scan.id));
  saveModuleScan(scan, 60_000);
  fs.writeFileSync(activeFile(config.agentId), scan.id, { mode: 0o600 });
  notifyAgentGateway("job");
  return scan;
}

export function interruptModuleScan(agentId: string, connectionId: string) {
  const scan = activeModuleScan(agentId);
  if (!scan || scan.connectionId !== connectionId || scan.status === "recognizing") return;
  scan.status = "error";
  scan.error = "现场 Agent 连接已断开，请重新发起模块测试。";
  saveModuleScan(scan);
}

export function readModuleFrame(id: string, index: number): ModuleFrame {
  return JSON.parse(fs.readFileSync(path.join(scanDir(id), `${index}.json`), "utf8"));
}

const png = Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]);
const intBetween = (value: unknown, min: number, max: number): value is number =>
  typeof value === "number" && Number.isInteger(value) && value >= min && value <= max;

export function acceptModuleFrame(scan: ModuleScan, value: unknown, image: unknown): boolean {
  if (!value || typeof value !== "object" || typeof image !== "string" || image.length > 16 * 1024 * 1024) return false;
  const { index, width, height, vertical, row, horizontal, nodes } = value as Partial<ModuleFrame>;
  if (index !== scan.frameCount || index >= scan.maxFrames ||
      !intBetween(width, 1, 5000) || !intBetween(height, 1, 5000) || !intBetween(vertical, 0, 40) ||
      !intBetween(row, 0, 900) || !intBetween(horizontal, 0, 8) || (horizontal > 0 && row < 235) ||
      !Array.isArray(nodes) || nodes.length > 250) return false;
  const filtered = nodes.filter((node): node is ModuleNode => node && Array.isArray(node.labels) && node.labels.length <= 8 &&
      node.labels.every((label) => typeof label === "string" && label.length <= 200) && Array.isArray(node.box) &&
      node.box.length === 4 && node.box.every((point) => intBetween(point, 0, 5000)) &&
      typeof node.clickable === "boolean" && typeof node.resource === "string" && node.resource.length <= 110)
    .map(({ labels, box, clickable, resource }) => ({ labels, box, clickable, resource }));
  const data = Buffer.from(image, "base64");
  if (data.length < 32 || !data.subarray(0, 8).equals(png) || data.readUInt32BE(16) !== width || data.readUInt32BE(20) !== height ||
      data.toString("ascii", data.length - 8, data.length - 4) !== "IEND") return false;
  fs.writeFileSync(moduleImage(scan.id, index), data, { mode: 0o600 });
  fs.writeFileSync(path.join(scanDir(scan.id), `${index}.json`), JSON.stringify({ index, width, height, vertical, row, horizontal, nodes: filtered }), { mode: 0o600 });
  scan.frameCount++;
  saveModuleScan(scan, 90_000);
  return true;
}
