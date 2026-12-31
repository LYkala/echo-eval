import assert from "node:assert/strict";
import { test } from "node:test";
import childProcess from "node:child_process";
import { createHash } from "node:crypto";
import { EventEmitter } from "node:events";
import fs from "node:fs";
import { registerHooks } from "node:module";
import path from "node:path";
import os from "node:os";
import { setTimeout as delay } from "node:timers/promises";
import { fileURLToPath } from "node:url";
const hook = registerHooks({
  resolve(specifier, context, next) {
    return next(context.parentURL?.endsWith(".ts") && /^\.\/[\w-]+$/.test(specifier)
      ? specifier + ".ts" : specifier, context);
  },
});
const { listReplays, replayAttempt, replayDownload, replayMode, startReplay } = await import("../src/lib/voice-replay.ts");
hook.deregister();

function fixture(t) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "s50-replay-"));
  t.after(() => fs.rmSync(root, {recursive:true, force:true}));
  const id = "job_2026-ab12";
  const dir = path.join(root, id, "attempts", "1");
  fs.mkdirSync(path.join(dir, "cases"), {recursive:true});
  fs.mkdirSync(path.join(dir,"batch"));
  fs.writeFileSync(path.join(dir,"batch","summary.json"),"{}");
  const meta = {id, taskType:"dialogue-voice", status:"failed", remote:{attempt:1}};
  const save = data => fs.writeFileSync(path.join(root,id,"job.json"), JSON.stringify({...meta, ...data}));
  save({});
  return {root, id, dir, save};
}

function setup(t) {
  const data = fixture(t);
  const children = [];
  t.mock.method(childProcess, "spawn", (python, args, options) => {
    const child = Object.assign(new EventEmitter(), {pid:process.pid, python, args, options});
    children.push(child);
    return child;
  });
  return {...data, children};
}

test("only finished voice attempts with retained evidence can start", t => {
  const {root, id, dir, save} = setup(t);
  assert.equal(replayAttempt(root,id,"1",true), dir);
  for (const input of ["", "2", "../1", "0", "01", "1/../../2"]) {
    assert.throws(() => replayAttempt(root,id,input,true), {status:404});
  }
  assert.throws(() => replayAttempt(root,id+"/../"+id,"1",true), {status:404});
  for (const change of [{status:"running"},{status:"queued"},{status:"scheduled"},
                        {mediaPurged:true},{remote:{attempt:1, forceStopPending:true}}]) {
    save(change);
    assert.throws(() => replayAttempt(root,id,"1",true), {status:409});
  }
  save({taskType:"agent-task"});
  assert.throws(() => replayAttempt(root,id,"1",true), {status:404});
  save({});
  fs.unlinkSync(path.join(dir,"batch","summary.json"));
  assert.throws(() => replayAttempt(root,id,"1",true), {status:409});
  for (const mode of [null, "rerun", "--output", "offline; echo", 2]) assert.equal(replayMode(mode),false);
});

test("single worker per attempt, safe arguments, separate reports and no overwrite", t => {
  const {root,dir,children} = setup(t);
  const existing = path.join(dir,"batch","quality","turns.csv");
  fs.mkdirSync(path.dirname(existing), {recursive:true});
  fs.writeFileSync(existing, "original");
  const start = mode => startReplay(dir,mode,"python",root,{});
  const first = start("offline");
  const run = path.join(dir, "replays", first);
  const output = path.join(run, "report");
  assert.deepEqual(children[0].args, ["-B","-m","echo_eval.judge.dialogue_replay",dir,
    "--mode","offline","--output",output]);
  assert.equal(children[0].options.shell, undefined);
  assert.equal(listReplays(dir)[0].status,"running");
  assert.throws(() => start("full"), {status:409});
  assert.equal(children.length,1);
  fs.mkdirSync(output);
  const summary = {state:"completed", processed_rounds:70, planned_rounds:70, replay:{mode:"offline", reused:40, model_errors:0}};
  fs.writeFileSync(path.join(output,"summary.json"),JSON.stringify(summary));
  const csv = path.join(output,"turns.csv");
  fs.writeFileSync(csv,"new");
  assert.equal(replayDownload(dir,first,"turns.csv"),undefined);
  children[0].emit("close",0);
  const [result] = listReplays(dir);
  assert.equal(result.status,"completed");
  assert.equal(result.processed,70);
  assert.equal(result.reused,40);
  assert.equal(replayDownload(dir,first,"turns.csv"),csv);
  assert.equal(replayDownload(dir,first,"../request.json"),undefined);
  assert.equal(replayDownload(dir,"../"+first,"turns.csv"),undefined);
  const second = start("missing");
  assert.notEqual(first,second);
  const leftover = path.join(dir,"replays",second,"evidence-1ab2_cde");
  fs.mkdirSync(leftover);
  fs.writeFileSync(path.join(leftover,"microphone.wav"),"temporary");
  children[1].emit("close",2);
  assert.equal(fs.existsSync(leftover),false);
  const failed = listReplays(dir).find(r => r.id === second);
  assert.equal(failed.status,"failed");
  assert.equal(failed.invalidEvidence,true);
  assert.equal(fs.readFileSync(existing,"utf8"),"original");
  assert.equal(fs.readFileSync(csv,"utf8"),"new");
});

test("spawn failure and incomplete report don't expose partial results or block retry", t => {
  const {root,dir,children} = setup(t);
  const first = startReplay(dir,"full","python",root,{});
  children[0].emit("error",new Error("unavailable"));
  children[0].emit("close",1);
  assert.equal(listReplays(dir)[0].status,"failed");
  startReplay(dir,"full","python",root,{});
  children[1].emit("close",0);
  assert.equal(listReplays(dir).every(r => r.status === "failed"),true);
  assert.equal(replayDownload(dir, first, "summary.json"),undefined);
});

test("only completed replays expose validated quality summaries without raw transcripts", t => {
  const {root, dir, children} = setup(t);
  const id = startReplay(dir,"missing","python",root,{});
  const output = path.join(dir, "replays", id, "report");
  fs.mkdirSync(output);
  const segment = {played: 3, eligible: 2, scored: 1, mean: 4, reset_eligible: 2, errors: 0};
  const supplementary = {played: 3, multi_output: 2, first_phrase: 1, soft_attack: 0, transcribed: 1,
    transcription_errors: 1, content_scored: 1, content_mean: 75.5, content_errors: 0};
  const retries = {attempted: 3, recovered: 2};
  const health = {
    played: 3, processed: 3, captured: 3, measured: 2, audio_only: 0,
    models: {scored: 3, failed: 1, reused: 2},
    issues: {capture: 0, acoustic: 1, response: 0, scoring: 1, insufficient: 1},
  };
  const summary = {state:"completed", replay:{mode:"missing"}, segment_mos:{version:1, ...segment, raw:"private"},
    supplementary:{version:1, ...supplementary, text:"private", reason:"private"},
    platform_health:{version:1, ...health, raw:"private", models:{...health.models, prompt:"private"}},
    metric_retries:{...retries, raw:"private"}};
  const save = data => fs.writeFileSync(path.join(output,"summary.json"),JSON.stringify(data));
  save(summary);
  assert.equal(listReplays(dir)[0].segment, undefined);
  assert.equal(listReplays(dir)[0].health, undefined);
  assert.equal(listReplays(dir)[0].supplementary, undefined);
  children[0].emit("close",0);
  const [result] = listReplays(dir);
  assert.deepEqual(result.segment, segment);
  assert.deepEqual(result.retries, retries);
  assert.deepEqual(result.health, health);
  assert.deepEqual(result.supplementary, supplementary);
  save({...summary, supplementary:{...summary.supplementary, content_errors:1}});
  const [badContent] = listReplays(dir);
  assert.equal(badContent.supplementary, undefined);
  assert.deepEqual(badContent.segment, segment);
  save({...summary, segment_mos:{...summary.segment_mos, scored: 3}, metric_retries:{...retries, recovered: 4},
    platform_health:{...summary.platform_health, measured: 4}});
  const [invalid] = listReplays(dir);
  assert.equal(invalid.status,"completed");
  assert.equal(invalid.segment, undefined);
  assert.equal(invalid.retries, undefined);
  assert.equal(invalid.health, undefined);
  assert.equal(invalid.supplementary, undefined);
});

test("admin route runs the actual offline CLI and only serves the finished reports", async t => {
  const {root,id,dir} = fixture(t);
  const previous = {...process.env};
  const repo = fileURLToPath(new URL("../../", import.meta.url));
  // Keep the generated jobs outside the repo, while loading real CLI code from its src/.
  const paths = "export const jobsRoot = () => " + JSON.stringify(root)
    + ", repoRoot = () => " + JSON.stringify(repo);
  const hooks = registerHooks({
    resolve(specifier, context, next) {
      if (specifier === "next/server") return next("next/server.js", context);
      if (specifier === "@/lib/paths") return next("data:text/javascript,"+encodeURIComponent(paths), context);
      if (specifier.startsWith("@/lib/")) return next(new URL("../src/"+specifier.slice(2)+".ts", import.meta.url).href, context);
      return next(context.parentURL?.endsWith(".ts") && /^\.\/[\w-]+$/.test(specifier) ? specifier+".ts" : specifier, context);
    },
  });
  t.after(() => { hooks.deregister(); process.env = previous; });
  const url = "http://localhost/api/runs/"+id+"/voice/1/replay";
  Object.assign(process.env, {ECHO_EVAL_ROOT:repo, ECHO_EVAL_MODE:"local", ECHO_EVAL_WEB_USER:"test",
    ECHO_EVAL_WEB_PASSWORD:"temporary-test-password", ECHO_EVAL_PUBLIC_ORIGIN:"http://localhost"});
  const {POST,GET} = await import("../src/app/api/runs/[id]/voice/[attempt]/replay/route.ts");
  const {GET:report} = await import("../src/app/api/runs/[id]/voice/[attempt]/replay/[run]/[file]/route.ts");
  const ctx = {params:Promise.resolve({id,attempt:"1"})};
  const headers = {authorization:"Basic "+Buffer.from("test:temporary-test-password").toString("base64"), "content-type":"application/json"};
  const post = (data={mode:"offline"}, more={}) => POST(new Request(url, {
    method:"POST",headers:{...headers,...more}, body:JSON.stringify(data),
  }),ctx);
  const get = (params="") => GET(new Request(url+params,{headers}),ctx);
  assert.equal((await post()).status,404);
  process.env.ECHO_EVAL_MODE = "cloud";
  assert.equal((await post(undefined,{authorization:""})).status,401);
  assert.equal((await GET(new Request(url),ctx)).status,401);
  assert.equal((await post(undefined,{origin:"https://other.test"})).status,403);
  assert.equal((await post({mode:"offline",output:"override"})).status,400);
  assert.deepEqual(await (await get()).json(),[]);
  const caseId = "test-1";
  const capture = path.join(dir,"cases",createHash("sha256").update(caseId).digest("hex").slice(0,24));
  fs.mkdirSync(capture);
  fs.writeFileSync(path.join(dir,"batch","summary.json"), JSON.stringify({
    results:[{case_id:caseId}], planned_rounds:1, played_rounds:1,
  }));
  const voice = JSON.stringify({case_id:caseId, turn:1, expected_text:"测试问题", outcome:"no_reply", question_playback_completed:true});
  fs.writeFileSync(path.join(capture,"voice.json"),voice);
  const initial = await post();
  assert.equal(initial.status,202);
  let [entry] = await initial.json();
  for (let i=0; i<150 && entry.status==="running"; i++) {
    await delay(100);
    [entry] = await (await get()).json();
  }
  assert.equal(entry.status,"completed");
  assert.equal(entry.processed,1);
  assert.equal(entry.health.played,1);
  assert.equal(entry.health.processed,1);
  assert.equal(entry.health.captured,0);
  assert.equal(entry.health.issues.capture,1);
  assert.deepEqual(entry.health.models,{scored:0,failed:0,reused:0});
  assert.equal(entry.recording.played,1);
  assert.equal(entry.environment.unavailable,1);
  assert.equal(entry.environment.analyzed,0);
  assert.ok(entry.metricProgress.rows.length >= 7);
  assert.ok(entry.metricProgress.rows.every(row => row.total === 1 && row.submitted === 0));
  const download = (file, auth=headers) => report(new Request(url+"/"+entry.id+"/"+file,{headers:auth}),
    {params:Promise.resolve({id,attempt:"1",run:entry.id,file})});
  assert.equal((await download("turns.html",{})).status,401);
  const html = await download("turns.html");
  assert.equal(html.status,200);
  assert.match(html.headers.get("Content-Security-Policy"), /sandbox/);
  assert.match(await html.text(),/case-test-1/);
  const csv = await (await download("turns.csv")).text();
  assert.match(csv, /测试问题/);
  assert.match(csv, /回复录音证据 JSON/);
  assert.match(csv, /现场环境诊断 JSON/);
  const review = await download("ASR待复核.csv");
  assert.equal(review.status,200);
  assert.ok(await review.text());
  assert.equal((await (await download("summary.json")).json()).replay.mode,"offline");
  assert.equal((await download("request.json")).status,404);
  assert.equal(fs.readFileSync(path.join(capture,"voice.json"),"utf8"),voice);
});
