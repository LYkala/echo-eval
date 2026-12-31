import assert from "node:assert/strict";
import {mkdtemp, mkdir, rm, writeFile} from "node:fs/promises";
import {registerHooks} from "node:module";
import {tmpdir} from "node:os";
import path from "node:path";
import {test} from "node:test";

const hook = registerHooks({resolve(s, c, next) {
  return next(c.parentURL?.endsWith(".ts") && /^\.\/[\w-]+$/.test(s) ? s + ".ts" : s, c);
}});
const {reviewCaption} = await import("../src/lib/dialogue-caption-review.ts");
const {keyLog} = await import("../src/lib/dialogue-key-log.ts");
const {readVoiceCase} = await import("../src/lib/cloud-voice-turns.ts");
const {voiceCaseDir} = await import("../src/lib/cloud-voice-reports.ts");
hook.deregister();

const wake = {run:"run",request_id:"req",generation:2};
const meta = {wake_event:wake,match_status:"matched",question_event_index:1,
  expected_text:"问句",question_playback_completed:true};
const event = (record_seq, event, extra={}) =>
  ({...wake, session_id:"s", utterance:7, record_seq, event, ...extra});
const caption = (seq, extra={}) => JSON.parse(JSON.stringify(event(seq,"TTS_TEXT",{
  turn:"bot", revision:9, text_id:12, complete:false, text:"内容", ...extra,
})));
const prefix = [event(1,"WAKE_ACCEPTED"),event(2,"ASR_FINAL",{turn:"user",complete:true}),
  event(3,"TTS_FIRST_OUTPUT",{request_turn:"user"}),
  event(4,"TTS_FIRST_OUTPUT",{utterance:8,reason:"asr_final_not_observed"})];
const parts = [caption(6,{part:1,parts:2,text:"答案"}),caption(7,{part:2,parts:2,text:"🙂"})];
const stop = event(8,"INTERRUPT_REQUESTED",{origin:"cloud_playback_stop"});
const review = (rows, extra=[], overrides={}, owners=new Map()) =>
  reviewCaption(rows,extra,{...meta,...overrides},owners,1);

test("a multipart draft and matching UTF-16 summary stay explicitly review-only",()=>{
  const events = [...prefix, ...parts, stop];
  const snapshot = structuredClone(events);
  const result = review(events,[caption(5,{text:undefined,text_length:4})]);
  assert.deepEqual(result,{kind:"draft",text:"答案🙂",multiple:false,stopRequested:true});
  assert.deepEqual(events,snapshot);
  assert.equal(review(events,[caption(5,{text:undefined,text_length:3})]),undefined);
});

test("a draft cannot cross turns, requests, versions, gaps or the stop boundary",()=>{
  for(const patch of [{request_id:"other"},{turn:"other"},{session_id:"other"},{generation:3},
    {revision:10},{text_id:13},{complete:true},{part:1},{parts:3},{gap:true},{interrupted:true},
    {suppressed:true},{afterAudioClosed:true},{record_seq:10},{request_turn:"another"}]){
    assert.equal(review([...prefix,parts[0],{...parts[1],...patch},stop]),undefined,JSON.stringify(patch));
  }
  const events=[...prefix,...parts,stop];
  for (const patch of [{question_playback_completed:false},{match_status:"ambiguous"},
      {question_event_index:2},{question_event_index:-1},{question_event_index:1.5}])
    assert.equal(review(events,[],patch),undefined);
  assert.equal(review(events.slice(0,-1)),undefined);
  assert.equal(review(events,[],{},new Map([["run/req/s/7",2]])),undefined);
  assert.equal(review([...prefix,caption(5),caption(6,{turn:"another"}),stop]),undefined);
  assert.equal(review([...prefix,caption(5),caption(6,{text:"conflict"}),stop]),undefined);
  assert.equal(review([...prefix,caption(5),event(6,"ASR_FINAL",{turn:"other"}),stop]),undefined);
});

test("never substitute stale text for a damaged or unconfirmed later revision",()=>{
  const old=caption(5,{complete:true});
  for(const patch of [{parts:2,part:1},{text:undefined,text_length:4},{suppressed:true},{gap:true},{complete:false}]){
    assert.equal(review([...prefix,old,caption(6,{complete:true,revision:10,...patch})]),undefined);
  }
  assert.equal(review([...prefix], [caption(1,{complete:true})]),undefined);
  assert.equal(review([...prefix,old],[],{},new Map([["run/req/s/7",2]])),undefined);
});

test("avoid turning a partial caption into a final even when legacy events lack a sequence",()=>{
  const batch = [caption(undefined,{complete:true,part:2,parts:2,text:"乙"}),
    caption(undefined,{complete:true,part:1,parts:2,text:"甲"})];
  assert.equal(review([...prefix,...batch])?.text,"甲乙");
  assert.equal(review([...prefix,batch[0]]),undefined);
});

test("multiple finals stay separate, deduplicated and marked for review",()=>{
  const final=caption(5,{complete:true,text:"早一份"});
  const same=caption(6,{complete:true,turn:"bot2",text:"早一份"});
  const later=caption(7,{complete:true,turn:"bot3",text:"另一份",interrupted:true});
  assert.deepEqual(review([...prefix,final,same,later]),{
    kind:"final",text:"另一份",interrupted:true,multiple:true,stopRequested:false,
    others:[{text:"早一份",interrupted:false}],
  });
  assert.equal(review([...prefix,final,same]).others,undefined);
  assert.equal(review([...prefix,{...final,session_id:"different"}]),undefined);
});

test("a late previous utterance is blocked even if its ASR was missing",()=>{
  const owners=new Map();
  keyLog([event(1,"TTS_FIRST_OUTPUT"),caption(2)],meta,1,owners);
  const second=[event(3,"WAKE_ACCEPTED"),event(4,"ASR_FINAL",{turn:"user2",utterance:8}),
    event(5,"TTS_FIRST_OUTPUT",{request_turn:"user2",utterance:8}),caption(6,{complete:true})];
  assert.equal(reviewCaption(second,[],meta,owners,2),undefined);
  assert.equal(reviewCaption([...second,caption(7,{complete:true,utterance:8,turn:"new",text:"本轮"})],
    [],meta,owners,2).text,"本轮");
});

test("a compact line appended last cannot hide the final in the turn card or key log",async t=>{
  const dir = await mkdtemp(path.join(tmpdir(),"caption-review-"));
  t.after(()=>rm(dir,{recursive:true,force:true}));
  const d=voiceCaseDir(dir,"id");
  const report=path.join(dir,"batch","quality");
  await mkdir(d,{recursive:true});
  await mkdir(report,{recursive:true});
  await writeFile(path.join(d,"voice.json"),JSON.stringify(meta));
  const final=caption(6,{text:"第一份终稿。",complete:true});
  const later=caption(7,{turn:"other",utterance:8,text:"另"});
  const summary=caption(5,{text:undefined,text_length:final.text.length,complete:true});
  await writeFile(path.join(d,"timeline.json"),JSON.stringify([...prefix,final,later]));
  await writeFile(path.join(d,"s50-events.log"),"12-17 18:01:02.003  123  456 I AISF_VOICE_TIMING: "+JSON.stringify(summary));
  const header="用例 ID,轮次,已归属回复原文,中断时字幕（仅复核）,文本回复质量（百分制）,问答结果\n";
  const read=()=>readVoiceCase(dir,"id").turns[0];
  await writeFile(path.join(report,"turns.csv"),header+"id,1,,,,待确认\n");
  const r=read();
  assert.deepEqual(r.captionReview,{kind:"final",text:final.text,multiple:true,stopRequested:false});
  assert.equal(r.captions,final.text);
  assert.equal(r.reply,"");
  assert.equal(r.score["文本回复质量（百分制）"],"");
  assert.equal(r.score["问答结果"],"待确认");
  assert.equal(r.log.rows.find(row=>row.seq===6).text,final.text);
  assert.equal(r.log.originals.length,1);
  await writeFile(path.join(d,"timeline.json"),JSON.stringify([...prefix,...parts,stop]));
  await writeFile(path.join(d,"s50-events.log"),"");
  assert.equal(read().captionReview.kind,"draft");
  assert.equal(read().captions,"");
  for(const row of ["id,1,正式回复,,0,失败","id,1,,已记录的中断字幕,,失败"]){
    await writeFile(path.join(report,"turns.csv"),header+row+"\n");
    assert.equal(read().captionReview,undefined);
  }
});
