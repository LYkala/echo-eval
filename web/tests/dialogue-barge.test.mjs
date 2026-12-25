import assert from "node:assert/strict";
import { mkdtemp, mkdir, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";
import { readBargeSummary } from "../src/lib/dialogue-barge.ts";

test("stop rate excludes unknown, unplayed, non-overlap and uses only this attempt", async t => {
  const dir = await mkdtemp(path.join(tmpdir(), "barge-view-"));
  t.after(() => rm(dir, {recursive: true, force: true}));
  await mkdir(path.join(dir, "batch"));
  const save = outcomes => writeFile(path.join(dir, "batch", "summary.json"),
    JSON.stringify({barge: {attempts: outcomes.map((outcome, i) => ({
      case_id: "164", turn: i+2, reason: "test", outcome, stop_ms: 100+i,
    }))}}));
  assert.equal(readBargeSummary(dir), undefined);
  await save(["passed", "failed", "skipped", "no_overlap", "uncertain"]);
  const {rows, ...report} = readBargeSummary(dir);
  assert.equal(rows.length, 5);
  assert.deepEqual(report, {passed: 1, failed: 1, decided: 2, skipped: 1, uncertain: 1, missed: 1, mean: 100});
  await save(["no_overlap"]);
  assert.equal(readBargeSummary(dir).decided, 0);
  assert.equal(readBargeSummary(dir).mean, undefined);
  await save(["bad"]);
  assert.equal(readBargeSummary(dir), undefined);
});

test("duplicate and incomplete plans cannot inflate interruption results", async t => {
  const dir = await mkdtemp(path.join(tmpdir(), "barge-proof-"));
  t.after(() => rm(dir, {recursive:true, force:true}));
  await mkdir(path.join(dir,"batch"));
  const row = {case_id:"1",turn:2,outcome:"passed",reason:"proof",overlap:true};
  for (const attempts of [[row,row],[row],[row,{...row,turn:3,overlap:"true"}]]) {
    await writeFile(path.join(dir,"batch","summary.json"),JSON.stringify({barge:{planned:2,attempts}}));
    assert.equal(readBargeSummary(dir),undefined);
  }
});
