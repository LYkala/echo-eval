import assert from "node:assert/strict";
import { test } from "node:test";
import { scoringSignal, scoringStatus } from "../src/lib/voice-scoring.ts";

test("a worker failure wins even when the last summary still says running or is missing", () => {
  const signal = { played: 7, interrupted: true };
  assert.deepEqual(scoringStatus(signal, { state: "running", processed_played_rounds: 1 }),
    { played: 7, processed: 1, interrupted: true });
  assert.deepEqual(scoringStatus(signal, undefined), { played: 7, processed: null, interrupted: true });
  assert.equal(scoringStatus(undefined, { state: "interrupted" }).interrupted, true);
});

test("normal lag, incomplete model results and a completed rescore do not raise an alarm", () => {
  const signal = { played: 10, interrupted: false };
  assert.equal(scoringStatus(signal, { state: "running", processed_played_rounds: 0 }).interrupted, false);
  assert.equal(scoringStatus({ ...signal, interrupted: true }, { state: "completed" }).interrupted, false);
  assert.equal(scoringStatus(undefined, undefined), undefined);
});

test("legacy coverage excludes preview rows and unplayed turns", () => {
  const summary = { state: "running", processed_rounds: 17, coverage: { asr: { total: 8 } }, text_status: { pending: 1 } };
  assert.deepEqual(scoringStatus(undefined, summary, 10), { played: 10, processed: 7, interrupted: false });
});

test("a finished auto-resume clears an earlier failure while keeping actual metric errors", () => {
  const old = scoringSignal({played:70, interrupted:true});
  const next = scoringSignal({played:null, interrupted:false}, old);
  const result = scoringStatus(next, {state:"completed", processed_played_rounds:70,
    metric_errors:{text:1, mos:-1, other:"private", timing:0}});
  assert.deepEqual(result, {played:70, processed:70, interrupted:false, metricErrors:["文本 1 项"]});
});

test("show automatic retry progress and keep an incomplete second attempt visible", () => {
  const recovery = {attempt:2, previous_processed_played_rounds:12, played_rounds:70};
  const running = scoringStatus(undefined, {state:"running", recovery, processed_played_rounds:14});
  assert.deepEqual(running, {played:70, processed:14, interrupted:false, recovery:{state:"running", previous:12}});
  const finished = n => scoringStatus({played:70, interrupted:true},
    {state:"completed", recovery, processed_played_rounds:n});
  assert.equal(finished(70).recovery.state, "completed");
  assert.equal(finished(70).interrupted, false);
  assert.equal(finished(69).recovery.state, "interrupted");
  assert.equal(finished(69).interrupted, true);
  assert.equal(scoringStatus(undefined, {state:"interrupted", recovery}).recovery.state, "interrupted");
});

test("ignore invalid payloads and retain the last count during a temporary file error", () => {
  assert.equal(scoringSignal({ played: 4, interrupted: "false" }), undefined);
  assert.deepEqual(scoringSignal({ played: null, interrupted: true }, { played: 5, interrupted: false }),
    { played: 5, interrupted: true });
  assert.deepEqual(scoringSignal({ played: -1, interrupted: true, message: "private" }),
    { played: null, interrupted: true });
});

test("playback and processed progress use distinct counters with the planned batch denominator", () => {
  const summary = {planned_rounds:12, qa:{played:6}, processed_played_rounds:3};
  assert.deepEqual(scoringStatus(undefined,summary), {played:6,processed:3,planned:12,interrupted:false});
  assert.equal(scoringStatus({played:8,interrupted:false},summary).played,8);
});
