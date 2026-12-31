import assert from "node:assert/strict";
import test from "node:test";
import { turnTranscription } from "../src/components/turn-transcription.ts";

const row = {"本机转写状态":"transcribed", "独立转写正文":"本机结果", "独立内容状态":"scored",
  "独立内容分（百分制）":"0", "已归属回复原文":"设备回复", "ASR 评分原文":"设备输入"};

test("local turn evidence stays separate and preserves zero", () => {
  assert.equal(turnTranscription(), undefined);
  assert.equal(turnTranscription({"已归属回复原文":"旧回复", "本机转写状态":""}), undefined);
  assert.deepEqual(turnTranscription(row), {status:"已转写", text:"本机结果", note:undefined, content:"0.00 / 100"});
  assert.equal(turnTranscription({...row,"独立内容分（百分制）":"100"}).content,"100.00 / 100");
  for (const score of ["", " ", "101", "-1", "NaN", "0x20"]) {
    assert.equal(turnTranscription({...row,"独立内容分（百分制）":score}).content,"成绩无效");
  }
});

test("recognizer and content errors remain distinct and stale fields are ignored", () => {
  const error = turnTranscription({...row, "本机转写状态":"error", "独立内容状态":"", "独立转写说明":"本机转写超时"});
  assert.deepEqual(error, {status:"处理异常", note:"本机转写超时", text:undefined, content:"未评分"});
  assert.equal(turnTranscription({...row, "独立内容状态":"configuration_error"}).content,"配置异常");
  assert.equal(turnTranscription({...row, "独立内容状态":"error"}).text,"本机结果");
  assert.equal(turnTranscription({...row, "独立内容状态":"skipped"}).content,"已跳过");
});
