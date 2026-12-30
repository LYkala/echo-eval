import fs from "fs";
import { beijingIsoTimestamp } from "./beijing-time";
import path from "path";
import { randomUUID } from "node:crypto";
import type { EvaluationLabel } from "./evaluation-label";
import { datasetsRoot, ensureDir, repoRoot, safeId } from "./paths";

export const BUILTIN_DATASET_ID = "__builtin_sample__";
export const BUILTIN_V012_ID = "__builtin_v012__";
/** @deprecated use BUILTIN_V012_ID */
export const BUILTIN_V011_ID = BUILTIN_V012_ID;

export type DatasetMeta = {
  kind?: "dialogue-voice";
  moduleRealtime?: boolean;
  label?: EvaluationLabel;
  sha256?: string;
  caseCount?: number;
  roundCount?: number;
  audioCount?: number;
  id: string;
  name: string;
  filename: string;
  storedPath: string;
  uploadedAt: string;
  size: number;
  builtin?: boolean;
};

function weatherSamplePath(): string {
  return path.join(repoRoot(), "cases", "examples", "sample_weather.csv");
}

function v012SamplePath(): string {
  return path.join(repoRoot(), "cases", "examples", "sample_v012_system_iqiyi_10.csv");
}

function builtinFromFile(id: string, name: string, filePath: string): DatasetMeta | null {
  if (!fs.existsSync(filePath)) return null;
  const st = fs.statSync(filePath);
  return {
    id,
    name,
    filename: path.basename(filePath),
    storedPath: filePath,
    uploadedAt: beijingIsoTimestamp(st.mtime),
    size: st.size,
    builtin: true,
    label: "sec-control",
  };
}

export function getBuiltinDataset(): DatasetMeta | null {
  return builtinFromFile(
    BUILTIN_DATASET_ID,
    "sample_weather.csv（内置样例）",
    weatherSamplePath()
  );
}

export function getBuiltinV012Dataset(): DatasetMeta | null {
  return builtinFromFile(
    BUILTIN_V012_ID,
    "sample_v012_system_iqiyi_10.csv（内置·预置校准）",
    v012SamplePath()
  );
}

export function listBuiltinDatasets(): DatasetMeta[] {
  return [getBuiltinV012Dataset(), getBuiltinDataset()].filter(Boolean) as DatasetMeta[];
}

export function listDatasets(): DatasetMeta[] {
  const root = datasetsRoot();
  if (!fs.existsSync(root)) return [];
  const out: DatasetMeta[] = [];
  for (const id of fs.readdirSync(root)) {
    const metaPath = path.join(root, id, "meta.json");
    if (!fs.existsSync(metaPath)) continue;
    try {
      const meta = JSON.parse(fs.readFileSync(metaPath, "utf-8")) as DatasetMeta;
      if (meta.moduleRealtime) continue;
      // Prefer on-disk path under datasets root (meta.storedPath may be machine-specific).
      const localPath = path.join(root, id, meta.filename || "dataset.csv");
      if (fs.existsSync(localPath)) {
        meta.storedPath = localPath;
      }
      out.push(meta);
    } catch {
      /* skip */
    }
  }
  return out.sort((a, b) => Date.parse(b.uploadedAt) - Date.parse(a.uploadedAt));
}

export function getDataset(id: string): DatasetMeta | null {
  if (id === BUILTIN_DATASET_ID) return getBuiltinDataset();
  if (id === BUILTIN_V012_ID || id === "__builtin_v011__") return getBuiltinV012Dataset();
  const sid = safeId(id);
  const metaPath = path.join(datasetsRoot(), sid, "meta.json");
  if (!fs.existsSync(metaPath)) return null;
  const meta = JSON.parse(fs.readFileSync(metaPath, "utf-8")) as DatasetMeta;
  const localPath = path.join(datasetsRoot(), sid, meta.filename || "dataset.csv");
  if (fs.existsSync(localPath)) {
    meta.storedPath = localPath;
  }
  return meta;
}

export function deleteDataset(id: string): void {
  if (id === BUILTIN_DATASET_ID || id === BUILTIN_V012_ID || id === "__builtin_v011__") {
    throw new Error("内置样例不可删除");
  }
  const sid = safeId(id);
  const dir = path.join(datasetsRoot(), sid);
  if (!fs.existsSync(dir)) {
    throw new Error("数据集不存在");
  }
  fs.rmSync(dir, { recursive: true, force: true });
}

export function resolveDownload(id: string): { meta: DatasetMeta; absolutePath: string } {
  const meta = getDataset(id);
  if (!meta) throw new Error("数据集不存在");
  const absolutePath = path.resolve(meta.storedPath);
  if (!fs.existsSync(absolutePath)) {
    throw new Error("数据集文件缺失");
  }
  // Guard: only serve files under datasets root or builtin sample paths.
  const root = path.resolve(datasetsRoot());
  const allowedBuiltins = [weatherSamplePath(), v012SamplePath()].map((p) => path.resolve(p));
  const allowed =
    allowedBuiltins.includes(absolutePath) ||
    absolutePath === path.resolve(root) ||
    absolutePath.startsWith(root + path.sep);
  if (!allowed) {
    throw new Error("非法路径");
  }
  return { meta, absolutePath };
}

export function writeDatasetMeta(dir: string, meta: DatasetMeta): void {
  const temporary = path.join(dir, `.meta-${randomUUID()}.tmp`);
  try {
    fs.writeFileSync(temporary, JSON.stringify(meta, null, 2), { flag: "wx" });
    fs.renameSync(temporary, path.join(dir, "meta.json"));
  } finally {
    fs.rmSync(temporary, { force: true });
  }
}

type LabelUpdate =
  | { status: "ok"; meta: DatasetMeta }
  | { status: "missing" | "builtin" | "conflict" };

export function setDatasetLabel(id: string, label: EvaluationLabel): LabelUpdate {
  if (id === BUILTIN_DATASET_ID || id === BUILTIN_V012_ID || id === "__builtin_v011__") {
    return { status: "builtin" };
  }
  if (safeId(id) !== id || id === "." || id === "..") return { status: "missing" };
  const dir = path.join(datasetsRoot(), id);
  const file = path.join(dir, "meta.json");
  if (!fs.existsSync(file)) return { status: "missing" };
  const meta = JSON.parse(fs.readFileSync(file, "utf8")) as DatasetMeta;
  if (meta.builtin) return { status: "builtin" };
  if (meta.label !== undefined && meta.label !== label) return { status: "conflict" };
  if (meta.label === undefined) {
    meta.label = label;
    writeDatasetMeta(dir, meta);
  }
  return { status: "ok", meta };
}

export async function saveUpload(file: File, label: EvaluationLabel = "sec-control"): Promise<DatasetMeta> {
  const original = file.name || "dataset.csv";
  const ext = path.extname(original).toLowerCase();
  if (![".csv", ".xlsx", ".xlsm", ".txt"].includes(ext)) {
    throw new Error("仅支持 .csv / .xlsx");
  }
  const stamp = new Date().toISOString().replace(/[:.]/g, "-");
  const id = safeId(`${stamp}_${path.basename(original, ext)}`);
  const dir = path.join(datasetsRoot(), id);
  ensureDir(dir);
  const storedName = `dataset${ext}`;
  const storedPath = path.join(dir, storedName);
  const buf = Buffer.from(await file.arrayBuffer());
  fs.writeFileSync(storedPath, buf, { flag: "wx" });
  const meta: DatasetMeta = {
    id,
    name: original,
    filename: storedName,
    storedPath,
    uploadedAt: beijingIsoTimestamp(),
    size: buf.length,
    label,
  };
  writeDatasetMeta(dir, meta);
  return meta;
}
