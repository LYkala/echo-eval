import assert from "node:assert/strict";
import { mkdtemp, mkdir, writeFile, rm } from "node:fs/promises";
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
const { readAttemptCoverage, readCoverage, readDialogueDashboardMetrics, readDisplayMetrics, voiceCaseDir } = await import("../src/lib/cloud-voice-reports.ts");
const { readVoiceCase, readCaptureSummary } = await import("../src/lib/cloud-voice-turns.ts");
const { bargeBreakdown, readDialogueMetrics } = await import("../src/lib/dialogue-metrics.ts");
const { readDialogueDiagnostics } = await import("../src/lib/dialogue-diagnostics.ts");
hook.deregister();

const asr = "ASR 首字时延（ms）", audio = "端到端首音时延（ms）";
async function report(t, extra = {}) {
  const dir = await mkdtemp(path.join(tmpdir(), "echo-voice-latency-"));
  t.after(() => rm(dir, {recursive:true,force:true}));
  const quality = path.join(dir, "batch", "quality");
  await mkdir(quality,{recursive:true});
  const summary = {
    display_metrics: {[asr]:"100.0（3 轮）",[audio]:"1400.0（2 轮）","文本回复质量（百分制）":"80.00（2 轮）"},
    asr_first_ms_count:3, asr_first_ms_mean:100, first_audio_ms_count:2, first_audio_ms_mean:1400, ...extra,
  };
  await writeFile(path.join(quality,"summary.json"),JSON.stringify(summary));
  return {dir,csv:path.join(quality,"turns.csv")};
}

const independent = {
  version: 1, played: 8,
  text: {eligible: 6, scored: 4, inferred: 5, standalone: 3, without_output: 4},
  recording: {speech: 3, no_speech: 2, uncertain: 2, unavailable: 1, clip_ready: 2},
};

test("each attempt separates text eligibility, inference, scoring and acoustic evidence", async t => {
  const {dir} = await report(t, {independent: {...independent, extra: "private"}});
  const {version, ...expected} = independent;
  assert.deepEqual(readAttemptCoverage(dir), {coverage: [], independent: expected});
  const silent = {...independent, text: {...independent.text, scored: 0, without_output: 6},
    recording: {speech: 0, no_speech: 8, uncertain: 0, unavailable: 0, clip_ready: 0}};
  const second = await report(t, {independent: silent});
  assert.deepEqual(readAttemptCoverage(second.dir).independent, {played: 8, text: silent.text, recording: silent.recording});
  assert.equal(readAttemptCoverage(dir).independent.text.scored, 4);
});

test("platform health separates processed turns, overlapping issues and model items", async t => {
  const health = {
    played: 8, processed: 6, captured: 4, measured: 5, audio_only: 3,
    models: {scored: 8, failed: 2, reused: 3},
    issues: {capture: 2, acoustic: 3, response: 4, scoring: 2, insufficient: 1},
  };
  const platform_health = {version: 1, ...health, path: "private",
    models: {...health.models, raw: "private"}, issues: {...health.issues, reason: "private"}};
  const summary = {independent, platform_health, processed_played_rounds: 6, metric_retries: {attempted: 2, recovered: 1}};
  const {dir} = await report(t, summary);
  const result = readAttemptCoverage(dir);
  assert.deepEqual(result.health, health);
  const file = path.join(dir, "batch", "quality", "summary.json");
  for (const change of [
    {version: 2}, {played: 9}, {played: 5}, {processed: 7}, {captured: 7}, {measured: -1}, {audio_only: "3"},
    {models: null}, {models: {...health.models, failed: 0.5}}, {models: {...health.models, scored: Number.MAX_SAFE_INTEGER}},
    {issues: []}, {issues: {...health.issues, capture: 7}}, {issues: {...health.issues, scoring: undefined}},
  ]) {
    await writeFile(file, JSON.stringify({...summary, platform_health: {...platform_health, ...change}}));
    const current = readAttemptCoverage(dir);
    assert.equal(current.health, undefined);
    assert.deepEqual(current.retries, result.retries);
    assert.deepEqual(current.independent, result.independent);
  }
  const pending = {
    played: 1, processed: 0, captured: 0, measured: 0, audio_only: 0,
    models: {scored: 0, failed: 0, reused: 0},
    issues: {capture: 0, acoustic: 0, response: 0, scoring: 0, insufficient: 0},
  };
  await writeFile(file, JSON.stringify({platform_health: {version: 1, ...pending}}));
  assert.deepEqual(readAttemptCoverage(dir).health, pending);
});

test("supplementary clips count toward eligibility, independent content accepts a real zero", async t => {
  const segment = {played: 8, eligible: 3, scored: 0, mean: null, reset_eligible: 1, errors: 0};
  const supplementary = {played: 8, multi_output: 4, first_phrase: 2, soft_attack: 1, transcribed: 3,
    transcription_errors: 1, content_scored: 2, content_mean: 0, content_errors: 1};
  const summary = {independent, segment_mos: {version: 1, ...segment},
    supplementary: {version: 1, ...supplementary, text: "private", path: "private"}};
  const {dir} = await report(t, summary);
  const result = readAttemptCoverage(dir);
  assert.deepEqual(result.supplementary, supplementary);
  assert.deepEqual(result.segment, segment);
  const file = path.join(dir, "batch", "quality", "summary.json");
  for (const change of [
    {version: 2}, {played: 9}, {multi_output: 9}, {multi_output: 1}, {first_phrase: -1}, {soft_attack: 2},
    {transcribed: 9}, {transcription_errors: 6}, {transcription_errors: 0.5}, {content_scored: 4},
    {content_errors: 2}, {content_errors: undefined}, {content_scored: 0}, {content_mean: -1},
    {content_mean: 100.1}, {content_mean: "0"}, {content_mean: null},
  ]) {
    await writeFile(file, JSON.stringify({...summary, supplementary: {...summary.supplementary, ...change}}));
    const invalid = readAttemptCoverage(dir);
    assert.equal(invalid.supplementary, undefined);
    assert.deepEqual(invalid.independent, result.independent);
    assert.deepEqual(invalid.segment, segment);
  }
  await writeFile(file, JSON.stringify({...summary, segment_mos: undefined}));
  assert.equal(readAttemptCoverage(dir).supplementary, undefined);
});

test("no empty supplement, but transcription and multi-output evidence can stand alone", async t => {
  const empty = {played: 8, multi_output: 0, first_phrase: 0, soft_attack: 0, transcribed: 0,
    transcription_errors: 0, content_scored: 0, content_mean: null, content_errors: 0};
  const {dir} = await report(t, {supplementary: {version: 1, ...empty}});
  assert.equal(readAttemptCoverage(dir).supplementary, undefined);
  const file = path.join(dir, "batch", "quality", "summary.json");
  for (const change of [{multi_output: 1}, {transcription_errors: 1}, {transcribed: 1},
    {transcribed: 2, content_scored: 1, content_mean: 100}]) {
    const expected = {...empty, ...change};
    await writeFile(file, JSON.stringify({supplementary: {version: 1, ...expected}}));
    assert.deepEqual(readAttemptCoverage(dir).supplementary, expected);
  }
});

test("segment MOS and retries are independent of TTS and session coverage", async t => {
  const coverage = {mos: {scored: 1, total: 8, inferred: 0}, e2e_mos: {scored: 0, total: 2, inferred: 0}};
  const segment = {played: 8, eligible: 3, scored: 2, mean: 3.75, reset_eligible: 1, errors: 1};
  const retries = {attempted: 4, recovered: 3};
  const {dir} = await report(t, {independent, coverage, segment_mos: {version: 1, ...segment, audio: "private"},
    metric_retries: {...retries, raw: "private"}});
  const result = readAttemptCoverage(dir);
  assert.deepEqual(result.segment, segment);
  assert.deepEqual(result.retries, retries);
  assert.deepEqual(result.coverage.map(row => [row.scored, row.total]), [[1, 8], [0, 2]]);
  const file = path.join(dir, "batch", "quality", "summary.json");
  for (const change of [{version: 2}, {played: 9}, {eligible: 9}, {scored: 4}, {scored: -1}, {errors: 2},
    {reset_eligible: 4}, {reset_eligible: 0.5}, {mean: "5"}, {mean: null}, {mean: 5.1}, {mean: 0}, {scored: 0}]) {
    await writeFile(file, JSON.stringify({independent, coverage, segment_mos: {version: 1, ...segment, ...change},
      metric_retries: retries}));
    const current = readAttemptCoverage(dir);
    assert.equal(current.segment, undefined);
    assert.deepEqual(current.retries, retries);
    assert.deepEqual(current.independent, result.independent);
    assert.deepEqual(current.coverage, result.coverage);
  }
  const empty = {...segment, eligible: 0, scored: 0, mean: null, reset_eligible: 0, errors: 0};
  for (const change of [{attempted: -1}, {attempted: 1.5}, {attempted: "5"}, {recovered: 5}, {recovered: -1}]) {
    await writeFile(file, JSON.stringify({segment_mos: {version: 1, ...empty}, metric_retries: {...retries, ...change}}));
    assert.deepEqual(readAttemptCoverage(dir), {coverage: [], independent: undefined, segment: empty});
  }
});

test("invalid independent counters never obscure an existing coverage report", async t => {
  const coverage = {text: {scored: 4, total: 8, inferred: 2}};
  const {dir} = await report(t, {coverage});
  const original = readCoverage(dir);
  assert.equal(original[0].percent, "50.0");
  assert.deepEqual(readAttemptCoverage(dir), {coverage: original, independent: undefined});
  const file = path.join(dir, "batch", "quality", "summary.json");
  for (const data of [
    null, {}, {...independent, version: 2}, {...independent, played: "8"}, {...independent, text: null},
    ...[{eligible: 9}, {scored: 7}, {inferred: -1}, {standalone: 3.2}, {without_output: 7}]
      .map(values => ({...independent, text: {...independent.text, ...values}})),
    ...[{speech: 2}, {no_speech: 4}, {uncertain: null}, {unavailable: -1}, {clip_ready: 4}]
      .map(values => ({...independent, recording: {...independent.recording, ...values}})),
  ]) {
    await writeFile(file, JSON.stringify({coverage, independent: data}));
    assert.deepEqual(readAttemptCoverage(dir), {coverage: original, independent: undefined});
  }
  await writeFile(file, "{");
  assert.deepEqual(readAttemptCoverage(dir), {coverage: [], independent: undefined});
});

test("diagnostics separate resume points, affected questions and early finals within each attempt", async t => {
  const {dir, csv} = await report(t, {state:"completed",processed_rounds:3,asr_tail:{early:2},
    interaction:{reasons:{"原会话已中断，新会话补播":2}}});
  const resume = {case_id:"14",turn:2,reason:"ERROR",kind:"resume_turn"};
  await writeFile(path.join(dir,"batch","summary.json"), JSON.stringify({recovery_events:[
    resume, resume, {...resume,kind:"idle_probe"}, {...resume,kind:"caption_warning"},
    {...resume,turn:4,reason:"IDLE_TIMEOUT"}]}));
  const rows = ["用例 ID,轮次,正文已播放,交互说明,ASR 尾字判定,疑似截断",
    "14,1,是,,提前终稿,否", "14,2,是,原会话已中断，新会话补播,提前终稿,是",
    "14,3,是,原会话已中断，新会话补播,有效,否"];
  for (const data of [rows.slice(0,3),[...rows.slice(0,3),rows[2]]]) {
    await writeFile(csv, data.join("\n"));
    assert.equal(readDialogueDiagnostics(dir), undefined);
  }
  await writeFile(csv, rows.join("\n"));
  assert.deepEqual(readDialogueDiagnostics(dir),{starts:["14/2"],cases:1,errors:1,idle:0,resumed:2,
    early:2,truncated:1,alsoResumed:1,warnings:["14/2"]});
});

test("main dialogue uses new latency summaries even when no CSV remains", async t => {
  const {dir} = await report(t, {asr_first_ms_p50:60,asr_first_ms_p90:204,first_audio_ms_p50:1400,first_audio_ms_p90:1480});
  assert.deepEqual(readDisplayMetrics(dir),[
    [asr,"平均 100.0（3 轮）","P50 60.0 · P90 204.0"],
    [audio,"平均 1400.0（2 轮）","P50 1400.0 · P90 1480.0"],
    ["文本回复质量（百分制）","80.00（2 轮）"],
  ]);
  assert.deepEqual(readDialogueDashboardMetrics(dir).asrFirst,{value:100,samples:"3 轮",p50:60,p90:204});
});

test("legacy dialogue reads quoted CSV and only uses complete matching samples", async t => {
  const {dir,csv} = await report(t);
  const header = "\uFEFF用例 ID,轮次,ASR 首字时延（ms）,端到端首音时延（ms）,参考问句\r\n";
  const rows = 'a,1,0,1300,"含有,标点\n和""引号"""\r\na,2,60,,第二句\r\n';
  await writeFile(csv,header+rows);
  assert.deepEqual(readDialogueDashboardMetrics(dir).asrFirst,{value:100,samples:"3 轮",p50:null,p90:null});
  await writeFile(csv,header+rows+"b,1,240,1500,第三句\r\n");
  const metrics = readDialogueDashboardMetrics(dir);
  assert.deepEqual(metrics.asrFirst,{value:100,samples:"3 轮",p50:60,p90:204});
  assert.deepEqual(metrics.firstAudio,{value:1400,samples:"2 轮",p50:1400,p90:1480});
  assert.equal(readVoiceCase(dir, "a").turns[0].question, '含有,标点\n和"引号"');
  assert.equal(readDisplayMetrics(dir)[0][2],"P50 60.0 · P90 204.0");
});

test("QA-aware batches keep zeroes, signs and sample denominators, legacy reports do not invent QA", async t => {
  const old = await report(t);
  assert.equal(readDialogueMetrics(old.dir), undefined);
  assert.equal(readDialogueDashboardMetrics(old.dir).qaSuccess, undefined);
  const {dir} = await report(t, {
    qa:{planned:6,success:0,played:3,asr_accuracy:0,asr_count:2,not_run:3,pending:1},
    latency_segments:{tail_to_final_ms:{mean:-17,count:2,p50:-17,p90:0}},
    first_audio_ms_count:0, asr_first_ms_count:0,
  });
  const stats = readDialogueMetrics(dir);
  assert.equal(stats.success, 0);
  assert.equal(stats.played, 3);
  assert.equal(stats.asr.mean, 0);
  assert.equal(stats.audio.mean, null);
  assert.deepEqual(stats.segments.tail_to_final_ms,{count:2,mean:-17,p50:-17,p90:0});
  assert.deepEqual(readDialogueDashboardMetrics(dir).qaSuccess,{value:0,samples:"0/6 轮"});
  assert.equal(readDialogueDashboardMetrics(dir).successAsr, undefined);
  assert.deepEqual(readDisplayMetrics(dir)[0],["本批问答成功率","0.00%（0/6 轮）"]);
});

test("reruns deduplicate by case and turn, weight ASR by characters and limit voice metrics to eligible turns",async t=>{
  const {dir} = await report(t);
  const header = ["用例 ID","轮次","问答结果","问答原因","正文已播放","参考字符数","字符错误数","疑似截断",
    "尾音至末次终稿(ms)","尾音至首播(ms)",audio,"ASR文本事件",asr,"文本回复质量（百分制）",
    "TTS 播报 MOS（5 分制）","端到端 MOS（每场一次，5 分制）"].join(",")+"\n";
  const first = path.join(dir,"attempts","1","batch","quality");
  const latest = path.join(dir,"attempts","2"), second=path.join(latest,"batch","quality");
  for (const [quality, planned, processed] of [[first,5,3],[second,2,2]]) {
    await mkdir(quality,{recursive:true});
    await writeFile(path.join(quality,"summary.json"),JSON.stringify({
      qa:{planned,success:1,threshold:80},processed_rounds:processed,state:"completed",
    }));
  }
  await writeFile(path.join(first,"turns.csv"),header+
    "a,1,失败,空识别,是,10,10,否,-200,700,800,ASR_FIRST,12,65,2,3\n"+
    "a,2,成功,,是,10,0,否,20,800,1000,ASR_FINAL,42,100,5,\n"+
    "b,1,失败,空识别,是,20,20,是,-800,900,1100,ASR_FIRST,30,10,1,2\n");
  assert.equal(readDialogueMetrics(latest),undefined);
  const file=path.join(second,"turns.csv");
  const partial = header+"a,1,成功,,是,30,3,否,80,1000,1200,ASR_FIRST,0,90,4,5\n";
  await writeFile(file,partial);
  assert.equal(readDialogueMetrics(latest),undefined);
  assert.deepEqual(readDialogueDashboardMetrics(latest),{});
  await writeFile(file,partial+"c,1,待确认,播完未确认,是,10,0,否,100,800,900,ASR_FIRST,42,60,2,\n");
  const m = readDialogueMetrics(latest);
  assert.equal(m.planned,5);
  assert.equal(m.success,2);
  assert.equal(m.pending,1);
  assert.equal(m.notRun,1);
  assert.equal(m.truncated,1);
  assert.deepEqual(m.reasons,{"空识别":1,"播完未确认":1,"未播放":1});
  assert.equal(m.asr.mean,1-23/70);
  assert.equal(m.successAsr.mean,1-3/40);
  assert.deepEqual(m.asrFirst,{count:1,mean:0,p50:0,p90:0});
  assert.equal(m.text.mean,95);
  assert.equal(m.mos.mean,4.5);
  assert.equal(m.session.mean,3.5);
  assert.equal(m.segments.tail_to_final_ms.mean,-150);
  assert.equal(m.segments.tail_to_output_ms.mean,900);
  assert.deepEqual(m.audio,{count:2,mean:1100,p50:1100,p90:1180});
  assert.equal(readDialogueDashboardMetrics(latest).qaSuccess.value,40);
  // New attempts retain measured values on pending/failed rows. A legacy
  // failed row is still excluded, and the old attempt's replaced row is gone.
  await writeFile(path.join(second,"summary.json"),JSON.stringify({
    qa:{planned:2,success:1,threshold:80},processed_rounds:2,state:"completed",metric_scope:"per_metric",
  }));
  const combined = readDialogueMetrics(latest);
  assert.equal(combined.perMetric,true);
  assert.equal(combined.success,2);
  assert.equal(combined.asrFirst.mean,21);
  assert.equal(combined.segments.tail_to_output_ms.count,3);
  assert.equal(combined.text.count,3);
  assert.equal(combined.audio.count,3);
  assert.equal(combined.mos.count,3);
  await writeFile(file,"");
  assert.equal(readDialogueMetrics(latest),undefined);
});

test("review-only interrupted captions never become scored replies",async t=>{
  const {dir,csv} = await report(t);
  await writeFile(csv,"用例 ID,轮次,已归属回复原文,回复归属,中断时字幕（仅复核）\n"+
    "a,1,,,中断片段\na,2,回放内容,推定·本轮播放器排空与末次非终稿字幕,其他片段\n");
  const [interrupted,inferred] = readVoiceCase(dir,"a").turns;
  assert.equal(interrupted.reply,"");
  assert.equal(interrupted.interruptedCaption,"中断片段");
  assert.equal(interrupted.inferredCaption,false);
  assert.equal(inferred.reply,"回放内容");
  assert.equal(inferred.interruptedCaption,undefined);
  assert.equal(inferred.inferredCaption,true);
});

test("a full rerun after an unclaimed language can supply the first report", async t => {
  const {dir} = await report(t);
  const second = path.join(dir, "attempts", "2");
  const quality = path.join(second, "batch", "quality");
  await mkdir(quality, {recursive:true});
  const cases = [{case_id:"ar1"}, {case_id:"ar2"}];
  const job = {taskType:"dialogue-voice", remote:{attempt:2,caseIds:["ar1","ar2"]},
    results:cases, progress:{total:2,done:2,cases}, voiceScoringByAttempt:{2:{}}};
  const save = changes => writeFile(path.join(dir, "job.json"), JSON.stringify({...job,...changes}));
  const summary = {qa:{planned:2,success:1,played:2},state:"completed",processed_rounds:2};
  await writeFile(path.join(quality, "summary.json"),JSON.stringify(summary));
  const file = path.join(quality, "turns.csv");
  const partial = "用例 ID,轮次,问答结果\nar1,1,成功\n";
  await save({});
  await writeFile(file,partial);
  assert.equal(readDialogueMetrics(second),undefined);
  await writeFile(file,partial + "ar2,1,失败\n");
  assert.equal(readDialogueMetrics(second).played,2);
  assert.equal(readDialogueDashboardMetrics(second).qaSuccess.value,50);
  await save({remote:{attempt:2,caseIds:["ar1"]}});
  assert.equal(readDialogueMetrics(second),undefined);
  await save({voiceScoringByAttempt:{1:{},2:{}}});
  assert.equal(readDialogueMetrics(second),undefined);
  await save({});
  await mkdir(path.join(dir,"attempts","1"));
  assert.equal(readDialogueMetrics(second),undefined);
});

test("capture diagnostics and recording links stay independent of scored answers", async t => {
  const {dir,csv} = await report(t);
  const target = voiceCaseDir(dir,"a");
  const turn = path.join(target,"turn-2");
  await mkdir(turn,{recursive:true});
  await writeFile(path.join(dir,"batch","turn_results.csv"),
    "用例ID,轮次,正文已播放,ASR日志状态,窗口用户发言数,关联首播的发言数,明确关联输出相对预计尾字(ms)\n"+
    "a,1,True,仅有ASR摘要，缺少原文,2,1,1300\na,2,True,仅有ASR摘要，缺少原文,1,1,0\n"+
    "a,3,True,未见有效终稿,0,0,\na,4,False,未见有效终稿,0,0,\n");
  await writeFile(csv,"用例 ID,轮次,已归属回复原文,中断时字幕（仅复核）\na,2,,\n");
  await writeFile(path.join(target,"capture-status.json"),JSON.stringify({
    tracks:[{file:"turn-2/steps/microphone.wav",offset_ms:21000,duration_ms:18000}]}));
  await writeFile(path.join(turn,"voice.json"),JSON.stringify({
    question_playback_completed:true,question_device_start_ms:2000,speech_offset_ms:"3100",
    mic_start_device_bounds_ms:[1000,1200],window_diagnostics:{timing_log_setup:"enabled"},
    match_status:"matched",reply_text:"仅供复核"}));
  assert.deepEqual(readCaptureSummary(dir),{observed:3,compact:2,missing:1,delay:{count:1,mean:0,p50:0,p90:0}});
  const [a,b] = readVoiceCase(dir,"a").turns;
  assert.equal(a.diagnostics.delay,undefined);
  assert.equal(b.diagnostics.delay,0);
  assert.equal(b.setup,"enabled");
  assert.equal(b.videoOffset,24);
  assert.equal(b.reply,"");
  assert.equal(b.reviewReply,"仅供复核");
});

test("execution and interaction have distinct denominators and reject incomplete summaries", async t => {
  const qa = {planned:5, success:0, played:4, planned_interruptions:1};
  const execution = {completed:3, incomplete:1, not_run:2, pending:0};
  const interaction = {success:1, failed:0, pending:1, planned_interruptions:1, reasons:{"播完未确认":1}};
  const {dir} = await report(t, {qa, execution, interaction});
  assert.deepEqual(readDialogueMetrics(dir).verdicts, {
    total:6, completed:3, incomplete:1, pending:0, notRun:2,
    ordinary:2, interruptions:1, success:1, failed:0, unconfirmed:1, reasons:{"播完未确认":1},
  });
  const legacy = await report(t, {qa});
  assert.equal(readDialogueMetrics(legacy.dir).verdicts, undefined);
  const broken = await report(t, {qa, execution, interaction:{...interaction,failed:1}});
  assert.equal(readDialogueMetrics(broken.dir).verdicts, undefined);
  const live = await report(t, {qa, execution:{...execution,not_run:0}, interaction, state:"running"});
  assert.equal(readDialogueMetrics(live.dir).verdicts.notRun,0);
});

test("rerun replaces only latest execution and interaction observations, leaving older QA usable", async t => {
  const {dir} = await report(t);
  const header = "用例 ID,轮次,问答结果,测试执行,设备交互,交互说明\n";
  const first = path.join(dir,"attempts","1","batch","quality");
  const latest = path.join(dir,"attempts","2"), second = path.join(latest,"batch","quality");
  for (const [quality, planned, processed] of [[first,5,3],[second,1,1]]) {
    await mkdir(quality,{recursive:true});
    await writeFile(path.join(quality,"summary.json"),JSON.stringify({
      qa:{planned,success:0},processed_rounds:processed,state:"completed",
    }));
  }
  await writeFile(path.join(first,"turns.csv"),header+
    "a,1,失败,已完成,失败,等待回复超时\na,2,失败,已完成,待确认,播完未确认\nb,1,失败,未完成,未评估,\n");
  const file = path.join(second,"turns.csv");
  await writeFile(file,header+"a,1,失败,已完成,成功,\n");
  const metrics = readDialogueMetrics(latest);
  assert.equal(metrics.success,0);
  assert.deepEqual(metrics.verdicts,{
    total:5,completed:2,incomplete:1,pending:0,notRun:2,ordinary:2,interruptions:0,
    success:1,failed:0,unconfirmed:1,reasons:{"播完未确认":1},
  });
  assert.equal(readVoiceCase(latest,"a").turns[0].score["设备交互"],"成功");
  await writeFile(file,"用例 ID,轮次,问答结果\na,1,成功\n");
  assert.equal(readDialogueMetrics(latest).verdicts,undefined);
  assert.equal(readDialogueMetrics(latest).success,1);
});

test("tail latency hides inconsistent new data without affecting old QA", async t => {
  const qa = {planned:4, played:4, success:1};
  const asr_tail = {count:1, mean:150, p50:150, p90:150, early:1, boundary:1, missing:1};
  const good = await report(t, {qa, asr_tail});
  assert.deepEqual(readDialogueMetrics(good.dir).asrTail, asr_tail);
  for (const entry of [undefined, {...asr_tail,missing:2}, {...asr_tail,p90:-1}, {...asr_tail,mean:null}]) {
    const {dir} = await report(t, {qa,asr_tail:entry});
    const metrics = readDialogueMetrics(dir);
    assert.equal(metrics.asrTail,undefined);
    assert.equal(metrics.success,1);
  }
});

test("tail P90 uses latest played turn per case, excludes early finals, and stays optional", async t => {
  const {dir} = await report(t);
  const latest = path.join(dir,"attempts","2");
  const header = "用例 ID,轮次,问答结果,正文已播放,ASR 尾字判定,ASR 尾字时延原值(ms)\n";
  for (const [id, planned, rows] of [[1,3,"a,1,失败,是,有效,900\na,2,失败,是,提前终稿,-40\nb,1,失败,是,有效,100\n"],
                                     [2,1,"a,1,失败,是,有效,300\n"]]) {
    const q = path.join(dir,"attempts",String(id),"batch","quality");
    await mkdir(q,{recursive:true});
    await writeFile(path.join(q,"summary.json"),JSON.stringify({
      qa:{planned,success:0},processed_rounds:planned,state:"completed",
    }));
    await writeFile(path.join(q,"turns.csv"),header+rows);
  }
  assert.deepEqual(readDialogueMetrics(latest).asrTail,{count:2,mean:200,p50:200,p90:280,early:1,boundary:0,missing:0});
  await writeFile(path.join(latest,"batch","quality","turns.csv"),"用例 ID,轮次,问答结果,正文已播放\na,1,成功,是\n");
  assert.equal(readDialogueMetrics(latest).asrTail,undefined);
  assert.equal(readDialogueMetrics(latest).success,1);
});

test("barge timing uses successful overlap and excludes missing measurements", () => {
  const detail = bargeBreakdown([
    {outcome:"passed",overlap:true,stop_ms:180,onset_delay_ms:3100,recognized:true,acoustic_stop_ms:-3},
    {outcome:"passed",overlap:true,stop_ms:220,acoustic_stop_ms:Infinity},
    {outcome:"failed",overlap:true,stop_ms:900,replied:true,onset_delay_ms:3500},
    {outcome:"uncertain",overlap:true,stop_ms:120,recognized:null},
    {outcome:"no_overlap",recognized:true,replied:true},
  ]);
  assert.deepEqual([detail.overlap,detail.recognized,detail.replied],[4,1,1]);
  assert.deepEqual(detail.stop,{count:2,mean:200,p50:200,p90:216});
  assert.equal(detail.onset.mean,3300);
  assert.equal(detail.acoustic.mean,null);
});

test("verified teardown pairs are visible without changing successful latency", () => {
  const paired = { overlap: true, stop_pair_verified: true, request_ms: 200, stop_ms: 215, flush_ms: 15 };
  const result = bargeBreakdown([
    { ...paired, outcome: "uncertain" },
    { ...paired, outcome: "passed", stop_ms: 225, flush_ms: 25 },
    { ...paired, outcome: "no_overlap", overlap: false },
    { outcome: "uncertain", overlap: true, stop_ms: 950 },
  ]);
  assert.equal(result.stop.mean, 225);
  assert.equal(result.paired.stop.count, 2);
  assert.equal(result.paired.stop.mean, 220);
  assert.equal(result.paired.flush.mean, 20);
});
