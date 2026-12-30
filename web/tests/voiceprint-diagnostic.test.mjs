import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { test } from "node:test";
import { readVoiceprintDiagnostic } from "../src/lib/voiceprint-diagnostic.ts";

function fixture(t) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "s50-voiceprint-"));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  return (data, played = 0, attempt = "1") => {
    const dir = path.join(root, "attempts", attempt);
    fs.mkdirSync(path.join(dir, "batch"), { recursive: true });
    const report = { played_rounds: played, voiceprint_diagnostic: data, stop_reason: "private" };
    fs.writeFileSync(path.join(dir, "batch", "summary.json"), JSON.stringify(report));
    return readVoiceprintDiagnostic(dir);
  };
}

const failed = (stage, step, extra) => ({ stage, step, error: "illegal_state", ...extra });

test("a zero-turn registration error is readable without cases or a quality report", t => {
  const read = fixture(t);
  const result = read({
    version: 1, failure: failed("registration", "enroll", {
      receipt: "rejected", http_status: 403, business_code: -18, details: "private",
    }),
    capacity: 32, speakers: 4, registered: 0, reused: 1, groups: 0, restored: true, aliases: ["private"],
  });
  assert.equal(result.noPlayback, true);
  assert.match(result.failure, /声纹注册失败.*请求注册.*IllegalStateException.*注册未确认成功.*HTTP 403.*业务码 -18/);
  assert.match(result.counts, /每库容量 32.*说话人数 4.*新注册 0.*复用 1.*已确认组数 0/);
  assert.doesNotMatch(JSON.stringify(result), /private/);
});

test("check, enrollment, switching and restoration use distinct, attempt-specific labels", t => {
  const read = fixture(t);
  assert.match(read({ version: 1, failure: failed("preflight", "samples") }).failure, /准备检查失败.*检查声纹素材/);
  assert.match(read({ version: 1, failure: failed("members", "verify") }).failure, /成员库检查失败.*核对成员/);
  const save = failed("registration", "save", { receipt: "accepted", http_status: 201, business_code: 0 });
  assert.match(read({ version: 1, failure: save }).failure, /保存注册结果.*已收到成功状态码，注册结果或本机保存未确认.*HTTP 201.*业务码 0/);
  assert.match(read({ version: 1, failure: { ...save, http_status: 200 } }).failure, /未确认.*HTTP 200/);
  const failure = failed("switch", "verify", { error: "timeout" });
  const restore_failure = failed("restore", "restart");
  const both = read({ version: 1, failure, restore_failure, restored: false }, 7, "2");
  assert.equal(both.noPlayback, false);
  assert.match(both.failure, /切组失败.*复核成员.*超时/);
  assert.match(both.restoreFailure, /恢复失败.*重启语音助手/);
  assert.match(both.restoration, /恢复未确认/);
  const recovered = read({ version: 1, restore_failure, restored: true }, 12, "3");
  assert.equal(recovered.failure, undefined);
  assert.match(recovered.restoreFailure, /恢复失败/);
  assert.match(recovered.restoration, /后续恢复已确认/);
});

test("untrusted values never become labels, receipts, counts or recovery confirmations", t => {
  const read = fixture(t);
  for (const failure of [
    failed("__proto__", "constructor"), failed("members", "toString"), failed("members", "save"),
    failed("switch", ["verify"]), failed("switch", "verify", { error: "constructor" }),
  ]) assert.equal(read({ version: 1, failure }), undefined);
  const result = read({
    version: 1, failure: failed("registration", "enroll", {
      receipt: "rejected", http_status: 600, business_code: -2147483649,
    }),
    restore_failure: failed("switch", "verify"), restored: "true", registered: "1", capacity: 100,
    speakers: -1, groups: 100001, reused: 0.1,
  });
  assert.doesNotMatch(result.failure, /HTTP|业务码/);
  assert.equal(result.counts, "");
  assert.equal(result.restoreFailure, undefined);
  assert.equal(result.restoration, "未记录恢复状态");
  for (const receipt of ["private", "accepted", null]) {
    const failure = failed("registration", "enroll", { receipt, http_status: 403, business_code: "private" });
    assert.match(read({ version: 1, failure }).failure, /无有效注册回执$/);
  }
});

test("old, successful, missing or unsupported reports leave the view unchanged", t => {
  const read = fixture(t);
  assert.equal(read(undefined), undefined);
  assert.equal(read({ version: 1, restored: true }), undefined);
  assert.equal(read({ version: 2, failure: failed("members", "identity") }), undefined);
  assert.equal(readVoiceprintDiagnostic("no-such-attempt"), undefined);
});
