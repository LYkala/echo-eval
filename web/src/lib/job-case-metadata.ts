import { execFile } from "node:child_process";
import { stat } from "node:fs/promises";
import { promisify } from "node:util";
import { resolveJobDataset, type JobMeta } from "./jobs";
import { repoRoot } from "./paths";
import { pythonChildEnv } from "./python-env";

const execFileAsync = promisify(execFile);
type PathLabels = Map<string, string[]>;

let lastDataset: { key: string; reading: Promise<PathLabels> } | undefined;

const readLabels = [
  "import json, sys",
  "from echo_eval.cases.excel_cases import load_cases",
  "print(json.dumps({case.case_id: case.path_labels for case in load_cases(sys.argv[1])}, ensure_ascii=False))",
].join("\n");

async function readDatasetPathLabels(dataset: string): Promise<PathLabels> {
  const python = process.env.ECHO_EVAL_PYTHON || (process.platform === "win32" ? "python" : "python3");
  const { stdout } = await execFileAsync(python, ["-B", "-c", readLabels, dataset], {
    cwd: repoRoot(), env: pythonChildEnv(), windowsHide: true, encoding: "utf8", timeout: 10_000,
  });
  return new Map(Object.entries(JSON.parse(stdout.trim().split(/\r?\n/).at(-1) ?? "{}")));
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

    const entry = { key, reading: readDatasetPathLabels(dataset) };
    lastDataset = entry;
    return await entry.reading.catch((error: unknown) => {
      if (lastDataset === entry) lastDataset = undefined;
      throw error;
    });
  } catch {
    return new Map();
  }
}
