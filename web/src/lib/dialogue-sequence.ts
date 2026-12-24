import { execFile } from "node:child_process";
import { promisify } from "node:util";
import { listDatasets, resolveDownload } from "./datasets";
import { repoRoot } from "./paths";
import { pythonChildEnv } from "./python-env";
import type { BargePlan } from "./run-params";
import { requireRelease } from "./s50-releases";

export type DialogueStep = {
  language: "zh" | "en" | "ar";
  datasetId: string;
  environment: string;
  caseId: string;
};
type Inspection = { language: DialogueStep["language"]; firstCase: string; count: number; error?: string };
export type DialogueSelection = DialogueStep & { sha256: string; count: number };

async function inspect(entries: { path: string; caseId?: string }[], barge?: BargePlan): Promise<Inspection[]> {
  if (!entries.length) return [];
  try {
    const { stdout } = await promisify(execFile)(
      process.env.ECHO_EVAL_PYTHON || (process.platform === "win32" ? "python" : "python3"),
      ["-B", "-m", "echo_eval.cases.dialogue_sequence", JSON.stringify({ entries, barge })],
      { cwd: repoRoot(), env: pythonChildEnv(), timeout: 15000, windowsHide: true },
    );
    const result = JSON.parse(stdout);
    if (Array.isArray(result) && result.length === entries.length) return result;
  } catch { /* Avoid returning server paths or a child process command. */ }
  throw Error("无法读取语音用例集，请刷新后重试");
}

export async function dialogueCatalog() {
  const datasets = listDatasets().filter(d => d.kind === "dialogue-voice" && d.sha256);
  const rows = await inspect(datasets.map(d => ({ path: resolveDownload(d.id).absolutePath })));
  return datasets.flatMap(({ id, name, roundCount }, i) => rows[i].error ? [] : [{
    id, name, roundCount, ...rows[i],
  }]);
}

export async function validateDialogueSequence(input: unknown, barge?: BargePlan): Promise<DialogueSelection[]> {
  if (!Array.isArray(input) || input.length < 1 || input.length > 3) throw Error("请选择一至三种语言");
  const languages = new Set<string>();
  const steps = input.map((row: DialogueStep) => {
    if (!row || !["zh", "en", "ar"].includes(row.language) || languages.has(row.language) ||
        typeof row.datasetId !== "string" || !/^voice_[a-zA-Z0-9_-]{1,74}$/.test(row.datasetId) ||
        typeof row.caseId !== "string" || row.caseId.length > 4096 || typeof row.environment !== "string") {
      throw Error("每种语言只能选择一个主对话语音集，请检查用例编号");
    }
    const { datasetId, environment, language } = row;
    languages.add(language);
    const { meta, absolutePath } = resolveDownload(datasetId);
    if (meta.kind !== "dialogue-voice" || !meta.sha256 || meta.id !== datasetId) throw Error("请使用主对话语音包");
    const site = requireRelease(environment);
    if (site && site !== (language === "zh" ? "CN-B" : "EG")) throw Error("所选 APK 与数据集站点不匹配");
    const caseId = row.caseId.replace(/，/g, ",").trim();
    if (caseId && !caseId.split(",").every(part => part.trim())) throw Error("请检查用例编号");
    return { datasetId, language, environment, caseId, sha256: meta.sha256, path: absolutePath, name: meta.name };
  });
  const results = await inspect(steps.map(({path, caseId}) => ({path, caseId})), barge);
  return steps.map(({name, datasetId, language, environment, caseId, sha256}, i) => {
    const info = results[i];
    if (info.error || info.language !== language) throw Error(name + " · " + (info.error || "数据集语种与选择不符"));
    return { datasetId, language, environment, caseId, sha256, count: info.count };
  });
}
