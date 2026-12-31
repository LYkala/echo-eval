import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import { test } from "node:test";
import { recordingDetails } from "../src/lib/voice-recording.ts";

const hook = registerHooks({
  resolve(specifier, context, next) {
    return next(context.parentURL?.endsWith(".ts") && /^\.\/[\w-]+$/.test(specifier)
      ? specifier + ".ts" : specifier, context);
  },
});
const { qualityExtras } = await import("../src/lib/voice-quality-extras.ts");
const { readVoiceCase, recordingReviews } = await import("../src/lib/cloud-voice-turns.ts");
hook.deregister();

const audio = "回复录音证据 JSON", env = "现场环境诊断 JSON";
const clip = { version: 1, source: "microphone.wav", status: "review", capture_status: "complete", reply_end: "unknown",
  start_ms: 0, end_ms: 2400, active_ms: 1800, tail_quiet_ms: 0, private: "private",
  intervals: [{start_ms: 0, end_ms: 1000}, {start_ms: 1400, end_ms: 2200}, {start_ms: 2300, end_ms: 2900}] };
const condition = { version: 1, status: "warning", noise_dbfs: -51, question_dbfs: -23, contrast_db: 28, clipped_pct: 0,
  events: [{code:"dropout", label:"疑似断流", start_ms:0, end_ms:310, advice:"复听前后"}] };

test("reply playback keeps source, device completion and candidate boundaries separate", () => {
  const reply = recordingDetails({ [audio]: JSON.stringify(clip) }).reply;
  assert.equal(reply.capture, "采集完成");
  assert.equal(reply.ending, "设备播完未确认");
  assert.equal(reply.review, true);
  assert.equal(reply.tail, 0);
  assert.equal(reply.span, 2400);
  assert.equal(reply.active, 1800);
  assert.deepEqual(reply.range, {start:0, end:2400});
  assert.deepEqual(reply.intervals, [{start:0, end:1000}, {start:1400, end:2200}]);
  assert.ok(!JSON.stringify(reply).includes("private"));
  for (const value of [{source:"question.wav"}, {start_ms:-1}, {end_ms:0}, {end_ms:"2400"}, {end_ms:3600001}]) {
    assert.equal(recordingDetails({ [audio]: JSON.stringify({...clip, ...value}) }).reply.range, undefined);
  }
  assert.equal(recordingDetails({ [audio]: JSON.stringify({...clip, status:"onset", end_ms:null}) }).reply.onset, 0);
});

test("old and malformed evidence degrades independently without inventing data", () => {
  for (const input of [undefined, {}, {[audio]:"{"}, {[env]:"null"}, {[env]:"[]"},
    {[audio]:JSON.stringify({...clip, version:2})}, {[env]:JSON.stringify({...condition, status:"__proto__"})}]) {
    assert.equal(recordingDetails(input), undefined);
  }
  const details = recordingDetails({ [audio]: "{", [env]: JSON.stringify({...condition, noise_dbfs: 20,
    events: [...condition.events, null, {code:"__proto__",start_ms:1,end_ms:5}, {code:"clipping",start_ms:30,end_ms:12}]}) });
  assert.equal(details.reply, undefined);
  assert.equal(details.environment.noise, undefined);
  assert.equal(details.environment.clipped, 0);
  assert.equal(details.environment.contrast, 28);
  assert.deepEqual(details.environment.events, [{ label:"疑似断流", advice:"复听前后", range:{start:0,end:310} }]);
});

test("review list and detail resolve the same uploaded CSV columns by case and turn", async t => {
  const dir = await mkdtemp(path.join(tmpdir(), "recording-review-"));
  t.after(() => rm(dir, {recursive:true,force:true}));
  const quality = path.join(dir, "batch", "quality");
  await mkdir(quality, {recursive:true});
  const quoted = value => '"' + JSON.stringify(value).replaceAll('"', '""') + '"';
  const csv = ["用例 ID,轮次,"+audio+","+env, "a,2,"+quoted(clip)+","+quoted(condition), "a,4,,", "b,3,"+quoted(clip)+","];
  await writeFile(path.join(quality, "turns.csv"), "\ufeff" + csv.join("\r\n"));
  const [turn] = readVoiceCase(dir, "a").turns;
  const { reply, environment } = recordingDetails(turn.score);
  assert.deepEqual(recordingReviews(dir, new Set(["a"])), [
    {caseId:"a", turn:2, labels:[reply.status, environment.events[0].label]},
  ]);
  assert.equal(turn.audio, undefined);
});

test("batch and replay summaries only expose valid counts from one snapshot", () => {
  const reply_audio = { version:1, played:4, counts:{whole:1, review:2, segment:1} };
  const environment = { version:1, played:4, analyzed:3, partial:1, warning:2, unavailable:1,
    noise_rise:1, baseline_count:2, baseline_dbfs:-55, issues:{dropout:2, clipping:1, private:3}, raw:"private" };
  const counts = qualityExtras({reply_audio, environment},4);
  assert.equal(counts.recording.items[1].count, 2);
  assert.equal(counts.environment.noiseRise, 1);
  assert.equal(counts.environment.items.length, 2);
  assert.ok(!JSON.stringify(counts).includes("private"));
  assert.deepEqual(qualityExtras({reply_audio, environment},5), {});
  assert.deepEqual(qualityExtras({reply_audio:{...reply_audio, counts:{whole:3}}}), {});
  for (const invalid of [{warning:3}, {noise_rise:2}, {baseline_dbfs:null}, {unavailable:0}, {issues:{dropout:5}}]) {
    assert.deepEqual(qualityExtras({environment:{...environment,...invalid}}), {});
  }
});

test("metric counts distinguish real zeroes, transcription, model failures, reuse and session scope", () => {
  const success = {total:3, eligible:3, scored:3, zero:0, failed:0, skipped:0, pending:0, disabled:0,
    reused:0, submitted:0, reasons:{}};
  const metrics = {
    asr:{...success, zero:1}, first_audio_ms:success,
    transcription:{...success, scored:1, skipped:1, disabled:1, reasons:{disabled:1,existing_reply:1}},
    transcript_content:{...success, scored:2, submitted:1, reused:1, zero:1, pending:1, reasons:{pending:1}},
    mos:{...success, scored:1, submitted:3, failed:2, reasons:{outcome_unknown:1,private:1}},
    e2e_mos:{...success, total:1, scored:1, submitted:1, eligible:1},
    internal:success,
  };
  const result = qualityExtras({metric_progress:{version:1, played:3, metrics}},3).metricProgress;
  assert.equal(result.unconfirmed, 1);
  assert.equal(result.rows.length, 6);
  const [asr, first, transcription, content, mos, session] = result.rows;
  assert.equal(asr.zero, 1);
  assert.equal(first.model, false);
  assert.equal(transcription.model, false);
  assert.equal(transcription.scored, 1);
  assert.equal(transcription.disabled, 1);
  assert.equal(content.reused, 1);
  assert.equal(content.zero, 1);
  assert.equal(content.pending, 1);
  assert.equal(session.total, 1);
  assert.equal(mos.failed, 2);
  assert.deepEqual(mos.reasons, ["待查回执 1","其他 1"]);
  assert.ok(!JSON.stringify(result).includes("private"));
  for (const invalid of [{scored:2},{eligible:1},{skipped:-1},{zero:4},{failed:1},{reused:4},{submitted:1}]) {
    const bad = {version:1,played:3,metrics:{asr:{...success,...invalid}}};
    assert.deepEqual(qualityExtras({metric_progress:bad},3), {});
  }
  assert.deepEqual(qualityExtras({metric_progress:{version:1,played:3,metrics}},4), {});
  assert.deepEqual(qualityExtras({}), {});
});
