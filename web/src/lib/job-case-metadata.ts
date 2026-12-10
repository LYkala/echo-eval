import { execFile } from "node:child_process";
import { stat } from "node:fs/promises";
import { promisify } from "node:util";
import { resolveJobDataset, type JobMeta } from "./jobs";
import { repoRoot } from "./paths";
import { pythonChildEnv } from "./python-env";

const execFileAsync = promisify(execFile);
type PathLabels = Map<string, string[]>;
type UtteranceRound = { utterances: string[]; category?: string | null };

let lastDataset: { key: string; reading: Promise<PathLabels> } | undefined;
let lastCaseRounds: { key: string; reading: Promise<UtteranceRound[]> } | undefined;

const readLabels = [
  "import json, sys",
  "from echo_eval.cases.excel_cases import load_cases",
  "print(json.dumps({case.case_id: case.path_labels for case in load_cases(sys.argv[1])}, ensure_ascii=False))",
].join("\n");

const readRounds = [
  "import json, sys",
  "from echo_eval.cases.excel_cases import load_cases",
  "case = load_cases(sys.argv[1], case_id=[sys.argv[2]])[0]",
  "print(json.dumps([{'utterances': row.utterances, 'category': row.category} for row in case.rounds], ensure_ascii=False))",
].join("\n");

async function readDatasetMetadata<T>(script: string, dataset: string, ...args: string[]): Promise<T> {
  const python = process.env.ECHO_EVAL_PYTHON || (process.platform === "win32" ? "python" : "python3");
  const { stdout } = await execFileAsync(python, ["-B", "-c", script, dataset, ...args], {
    cwd: repoRoot(), env: pythonChildEnv(), windowsHide: true, encoding: "utf8", timeout: 10_000,
  });
  return JSON.parse(stdout.trim().split(/\r?\n/).at(-1) || "null") as T;
}

export async function loadJobPathLabels(job: JobMeta): Promise<Map<string, string[]>> {
  const missing = new Set<string>();
  const captured = new Set<string>();
  for (const row of [...(job.progress?.cases ?? []), ...(job.results ?? [])]) {
    if (row.path_labels === undefined) missing.add(row.case_id);
    else captured.add(row.case_id);
  }
  if (job.taskType === "dialogue-voice" || job.demo || !Array.from(missing).some((id) => !captured.has(id))) return new Map();

  // Jobs created before path labels were recorded can still read the original sheet.
  try {
    const dataset = resolveJobDataset(job);
    const { mtimeMs, size } = await stat(dataset);
    const key = JSON.stringify([dataset, mtimeMs, size]);
    if (lastDataset?.key === key) return await lastDataset.reading;

    const reading = readDatasetMetadata<Record<string, string[]>>(readLabels, dataset)
      .then((labels) => new Map(Object.entries(labels)));
    const entry = { key, reading };
    lastDataset = entry;
    return await entry.reading.catch((error: unknown) => {
      if (lastDataset === entry) lastDataset = undefined;
      throw error;
    });
  } catch {
    return new Map();
  }
}

async function loadDatasetCaseRounds(job: JobMeta, caseId: string): Promise<UtteranceRound[]> {
  const dataset = resolveJobDataset(job);
  const { mtimeMs, size } = await stat(dataset);
  const key = JSON.stringify([dataset, mtimeMs, size, caseId]);
  if (lastCaseRounds?.key === key) return lastCaseRounds.reading;

  const entry = { key, reading: readDatasetMetadata<UtteranceRound[]>(readRounds, dataset, caseId) };
  lastCaseRounds = entry;
  return entry.reading.catch((error: unknown) => {
    if (lastCaseRounds === entry) lastCaseRounds = undefined;
    throw error;
  });
}

function matchUtterancePaths(texts: string[], rounds?: UtteranceRound[]) {
  if (!Array.isArray(rounds) || !rounds.every((round) => Array.isArray(round?.utterances))) return;
  const rows = rounds.flatMap((round) =>
    round.utterances.map((text) => ({ text, category: round.category })),
  );
  if (rows.length !== texts.length || !texts.every((text, index) => text === rows[index].text)) return;
  return rows.map(({ category }) => typeof category === "string" ? category.trim() : undefined);
}

const corpusPaths = new Set(["快路径", "中路径", "慢路径"]);

export async function loadJobUtterancePathLabels(job: JobMeta, caseId: string, texts: string[], rounds?: UtteranceRound[]) {
  const saved = matchUtterancePaths(texts, rounds);
  let original: ReturnType<typeof matchUtterancePaths>;
  if (texts.length && !job.demo && (!saved || saved.some((label) => label === undefined))) {
    // A legacy capture can use the dataset when the entire utterance sequence still matches.
    try {
      original = matchUtterancePaths(texts, await loadDatasetCaseRounds(job, caseId));
    } catch {
      // The original dataset may have been removed.
    }
  }
  return texts.map((_, index) => {
    const label = saved?.[index] ?? original?.[index];
    return label && corpusPaths.has(label) ? label : undefined;
  });
}
