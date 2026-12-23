import assert from "node:assert/strict";
import { mkdtempSync, mkdirSync, writeFileSync, rmSync } from "node:fs";
import { registerHooks } from "node:module";
import { tmpdir } from "node:os";
import path from "node:path";
import { test } from "node:test";

const hook = registerHooks({
  resolve(specifier, context, next) {
    return next(context.parentURL?.endsWith(".ts") && /^\.\/[\w-]+$/.test(specifier)
      ? specifier + ".ts" : specifier, context);
  },
});
const { backgroundConfig, saveBackgroundSettings, makeBackgroundPlan, validateBackgroundPlan } =
  await import("../src/lib/concurrency-config.ts");
const { syncStreams, streamView, suspendStreams, grantBackgroundBatch, reportBackgroundBatch, failBackground, updateBackgroundCadence } =
  await import("../src/lib/concurrency.ts");
const { listJobSummaries } = await import("../src/lib/jobs.ts");
hook.deregister();

function fixture(t) {
  const root = mkdtempSync(path.join(tmpdir(), "echo-concurrency-"));
  const before = {...process.env};
  t.after(() => {
    process.env = before;
    rmSync(root, {recursive:true, force:true, maxRetries:5});
  });
  Object.assign(process.env, {ECHO_EVAL_ROOT:root, ECHO_EVAL_MODE:"cloud"});
  return root;
}

test("one S50 by default and at most ten configured background lanes", t => {
  fixture(t);
  assert.equal(makeBackgroundPlan(undefined), undefined);
  assert.equal(makeBackgroundPlan(1), undefined);
  assert.equal(makeBackgroundPlan(11).lanes.length, 10);
  assert.equal(makeBackgroundPlan(11).interval, 1);
  assert.equal(makeBackgroundPlan(11).cadence, "fixed-rate");
  for (const invalid of [null, "3", 0, 2.5, 12]) assert.throws(() => makeBackgroundPlan(invalid));
  saveBackgroundSettings({interval:2,timeout:3,enabled:[3,2],text:"override"});
  const plan = makeBackgroundPlan(2);
  assert.deepEqual(plan.lanes, [{slot:2,text:"override"}]);
  assert.equal(backgroundConfig().capacity, 2);
  assert.throws(() => makeBackgroundPlan(4));
  validateBackgroundPlan(plan);
  assert.throws(() => validateBackgroundPlan({...plan, engine:undefined}), /旧版背景流/);
  process.env.ECHO_EVAL_MODE = "local";
  assert.throws(() => makeBackgroundPlan(2));
});

test("existing settings migrate to the samples supported on S50", t => {
  const root = fixture(t);
  const folder = path.join(root, "artifacts", "web");
  mkdirSync(folder, {recursive:true});
  writeFileSync(path.join(folder, "concurrency.json"), JSON.stringify({
    enabled:[3, 10, 11, 20], text:"原话", timeout:1, interval:2,
  }));
  assert.deepEqual(backgroundConfig().settings, {enabled:[3,10],text:"原话",timeout:3,interval:2});
});

test("only active device work grants background rounds and repeated replies count once", t => {
  fixture(t);
  const job = {id:"job_stream", datasetName:"demo", taskType:"sec-control", background:makeBackgroundPlan(3),
    remote:{attempt:1, targetAgentId:"device", agentId:"device", claimId:"claim"},status:"queued"};
  delete job.background.cadence;
  const state = () => streamView(null).state;
  syncStreams({...job,taskType:"dialogue-voice"});
  assert.equal(state(), undefined);
  syncStreams(job);
  assert.equal(state().phase, "queued");
  job.status = "running";
  assert.equal(grantBackgroundBatch(job).round, null);
  job.progress = {phase:"device_running"};
  const first = grantBackgroundBatch(job);
  assert.deepEqual(first, {round:1,active:true});
  assert.deepEqual(grantBackgroundBatch(job), first);
  assert.deepEqual(grantBackgroundBatch(job, true), {round:null,active:true});
  assert.equal(reportBackgroundBatch(job, 2, ["output", "timeout"]), false);
  assert.equal(reportBackgroundBatch(job, 1, ["unknown", "timeout"]), false);
  assert.equal(reportBackgroundBatch(job, 1, ["output", "timeout"]), true);
  assert.equal(reportBackgroundBatch(job, 1, ["output", "timeout"]), true);
  assert.deepEqual(state().lanes.map(({ok,fail}) => [ok,fail]), [[1,0],[0,1]]);
  suspendStreams("device");
  assert.equal(state().phase, "offline");
  const second = grantBackgroundBatch(job);
  assert.equal(second.round, 2);
  job.remote.command = "pause";
  syncStreams(job);
  assert.equal(state().phase, "paused");
  assert.deepEqual(grantBackgroundBatch(job, true), {round:null,active:false});
  assert.equal(reportBackgroundBatch(job, 2, ["cancelled", "cancelled"]), true);
  assert.deepEqual(state().lanes.map(({ok,fail}) => [ok,fail]), [[1,0],[0,1]]);
  delete job.remote.command;
  assert.equal(grantBackgroundBatch(job).round, 3);
  job.progress.phase = "judging";
  syncStreams(job);
  assert.equal(state().phase, "ended");
  assert.deepEqual(grantBackgroundBatch(job), {round:null,active:false});
  job.remote.attempt = 2;
  job.progress.phase = "device";
  assert.equal(grantBackgroundBatch(job).round, 1);
  failBackground(job);
  assert.equal(state().phase, "error");
  assert.equal(grantBackgroundBatch(job).active, false);
  assert.equal(streamView("job_stream__1").state.lanes[0].ok, 1);
});

test("fixed-rate dispatch reports later launches while earlier rounds await a reply", t => {
  fixture(t);
  const job = {id:"job_rate", datasetName:"demo", taskType:"sec-control", background:makeBackgroundPlan(3),
    remote:{attempt:1, agentId:"device", claimId:"claim"},status:"running", progress:{phase:"queued"}};
  const tick = (launched, batches = []) => updateBackgroundCadence(job, launched, batches);
  const state = () => streamView(null).state;
  assert.deepEqual(tick(0), {active:false, reported:0});
  job.progress.phase = "device_running";
  assert.deepEqual(tick(1), {active:true, reported:0});
  assert.deepEqual(tick(3), {active:true, reported:0});
  assert.deepEqual(state().lanes.map(({seq,ok,fail}) => [seq,ok,fail]), [[3,0,0],[3,0,0]]);
  assert.equal(tick(3, [{round:2,outcomes:["output","timeout"]}]), undefined);
  const results = [{round:1,outcomes:["output","timeout"]}, {round:2,outcomes:["completed","no_tx"]}];
  assert.deepEqual(tick(3, results), {active:true, reported:2});
  assert.deepEqual(tick(3, results), {active:true, reported:2});
  assert.equal(state().entries.filter(row => row.kind === "step" && row.seq === 3).length, 2);
  assert.deepEqual(state().lanes.map(({ok,fail}) => [ok,fail]), [[2,0],[0,2]]);
  job.remote.command = "pause";
  assert.deepEqual(tick(3, [{round:3,outcomes:["cancelled","cancelled"]}]), {active:false, reported:3});
  delete job.remote.command;
  assert.deepEqual(tick(4), {active:true, reported:3});
  job.progress.phase = "judging";
  assert.deepEqual(tick(4, [{round:4,outcomes:["completed","cancelled"]}]), {active:false, reported:4});
  assert.deepEqual(state().lanes.map(({ok,fail}) => [ok,fail]), [[3,0],[0,2]]);
});

test("run list preserves historical concurrency counts", t => {
  const root = fixture(t);
  const lanes = Array.from({length:5}, (_, i) => ({slot:i+1, text:"background text"}));
  for (const [id, fields] of Object.entries({
    job_six: {taskType:"sec-control", background:{lanes}, status:"queued"},
    job_single: {taskType:"sec-control"},
    job_legacy: {evaluationLabel:"sec-control"},
    job_dialogue: {taskType:"dialogue-voice"},
    job_demo: {demo:true},
  })) {
    const dir = path.join(root,"artifacts","web","jobs",id);
    mkdirSync(dir,{recursive:true});
    writeFileSync(path.join(dir,"job.json"), JSON.stringify({
      id, datasetName:id, status:"passed", results:[], remote:{attempt:1}, ...fields,
    }));
  }
  const rows = listJobSummaries();
  assert.deepEqual(Object.fromEntries(rows.map(row => [row.id, row.totalConcurrency])), {
    job_six:6, job_single:1, job_legacy:1, job_dialogue:null, job_demo:null,
  });
  assert.doesNotMatch(JSON.stringify(rows), /background text/);
});
