import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { registerHooks } from "node:module";
import { tmpdir } from "node:os";
import path from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import test from "node:test";

test("module tests follow inventory, voice execution, evidence and completion on the module page", async (t) => {
  const root = await mkdtemp(path.join(tmpdir(), "echo-module-test-"));
  const previous = { ...process.env };
  const hook = registerHooks({
    resolve(specifier, context, next) {
      if (specifier === "next/server") return next("next/server.js", context);
      if (specifier.startsWith("@/lib/")) return next(new URL(`../src/${specifier.slice(2)}.ts`, import.meta.url).href, context);
      return next(context.parentURL?.endsWith(".ts") && /^\.\/[\w-]+$/.test(specifier) ? specifier + ".ts" : specifier, context);
    },
  });
  t.after(async () => {
    hook.deregister();
    process.env = previous;
    await rm(root, { recursive: true, force: true, maxRetries: 3 });
  });
  Object.assign(process.env, { ECHO_EVAL_ROOT: root, ECHO_EVAL_MODE: "cloud", ECHO_EVAL_AGENT_SERVER_ID: "test",
    ECHO_EVAL_AGENT_BRIDGE_KEY: "bridge", ECHO_EVAL_WEB_USER: "admin", ECHO_EVAL_WEB_PASSWORD: "123456" });
  const python = path.join(root, "src", "echo_eval", "judge");
  await mkdir(python, { recursive: true });
  await writeFile(path.join(python, "module_elements.py"), `import json, sys
frame = json.load(sys.stdin)
print(json.dumps({"elements": [
  {"name":"测试节目", "section":"热播", "imageText":["海报艺术字"], "format":"video", "bounds":[0,0,1,1], "expected":"播放测试节目", "risk":False},
  {"name":"立即续费", "format":"text", "bounds":[0,0,1,1], "expected":"提交付款", "risk":False},
  {"name":"第二个节目", "section":"热播", "format":"video", "bounds":[0,0,1,1], "expected":"播放第二个节目", "risk":False},
]}))`);
  const { createCloudAgent } = await import("../src/lib/cloud-agent-config.ts");
  const { connectAgentState } = await import("../src/lib/agent-state.ts");
  const { GET, PATCH, POST } = await import("../src/app/api/module-tests/route.ts");
  const { POST: agentPost } = await import("../src/app/api/agent/route.ts");
  const { jobDir, listJobSummaryPage, listJobs, readActiveRunJob, readJob } = await import("../src/lib/jobs.ts");
  const { frameElements, moduleDataset } = await import("../src/lib/module-testing.ts");
  const { moduleElementPage } = await import("../src/lib/module-evaluation.ts");
  const { getDataset, listDatasets } = await import("../src/lib/datasets.ts");
  const visible = (name, bounds, format = "text", section = "") => ({ name, bounds, format, section, expected: "显示页面", risk: false });
  const node = (label, box, resource = "") => ({ labels: [label], box, clickable: true, resource });
  const bodyElements = frameElements([
    visible("热播", [90, 30, 110, 52]),
    visible("个人中心", [900, 12, 940, 40]),
    visible("工具入口", [780, 74, 800, 93], "icon", "顶部功能栏"),
    visible("正文第一排", [30, 62, 150, 130], "video"),
  ], { index: 0, width: 1000, height: 600, nodes: [
    node("其他页签", [145, 28, 205, 45]), node("图标入口", [930, 71, 960, 99], "com.test.app:id/top_toolbar_share"),
    node("正文按钮", [30, 140, 150, 170]),
  ] }, [[0, 0, 1000, 58], [0, 0, 1000, 580]]);
  assert.deepEqual(bodyElements.map(({ name }) => name), ["正文第一排", "正文按钮"]);
  const titleFrame = { index: 0, width: 1000, height: 600, vertical: 0, row: 0, horizontal: 0, nodes: [] };
  const title = "《星河航线：穿越蓝色情报站的二十七个夜晚》";
  const shared = "一起去城市之外寻找那些被我们忽略的世界";
  const titleElements = frameElements([
    { ...visible(title, [40, 150, 160, 210], "video"), spokenName: "星河航线" },
    visible("熊出没·重启未来！", [170, 150, 290, 210], "video"),
    { ...visible(shared + "：春日篇", [300, 150, 420, 210], "video"), spokenName: "一起去城市之外" },
    visible(shared + "：秋日篇", [430, 150, 550, 210], "video"),
    { ...visible("下一站去看看全国各地独特风景名胜长纪录片", [560, 150, 680, 210], "video"), spokenName: "随便编一个名字" },
  ], titleFrame);
  const shortCases = moduleDataset({ app: "测试 App", tab: "热播", packageName: "com.test.app" }, [titleFrame], titleElements);
  assert.equal(shortCases.count, 5);
  assert.equal(titleElements[0].utterance, "点击星河航线");
  assert.equal(titleElements[0].name, title);
  assert.ok(shortCases.content.includes('"target"":""' + title));
  assert.equal(titleElements[1].utterance, "点击熊出没重启未来");
  assert.equal(titleElements[2].utterance, "点击" + shared + "春日篇");
  assert.equal(titleElements[3].utterance, "点击" + shared + "秋日篇");
  assert.ok(titleElements[4].utterance.length <= 18 && !titleElements[4].utterance.includes("随便编"));
  const pagedElements = Array.from({ length: 65 }, (_, index) => ({ caseId: `C${index}` }));
  const pagedRows = new Map(pagedElements.map(({ caseId }, index) => [
    caseId, { status: index < 24 ? "passed" : "failed" },
  ]));
  const failedPage = moduleElementPage(pagedElements, pagedRows, "failed", 2);
  assert.equal(failedPage.filteredElementCount, 41);
  assert.equal(failedPage.totalPages, 3);
  assert.deepEqual(failedPage.elements, pagedElements.slice(44, 64));
  assert.equal(moduleElementPage(pagedElements, pagedRows, "error", 3).page, 1);
  const url = "http://localhost/api/module-tests";
  const admin = { authorization: `Basic ${Buffer.from("admin:123456").toString("base64")}` };
  const agentId = "test-s50";
  const { token } = createCloudAgent(agentId, "S50");
  connectAgentState({ agentId, onlineAt: new Date().toISOString(), connectionId: "test:device", deviceOk: true,
    moduleScanSupported: true, moduleRealtimeSupported: true, detail: "" });
  const rpc = (action, payload = {}) => agentPost(new Request("http://localhost/api/agent", { method: "POST", headers: {
    authorization: `Bearer ${token}`, "x-echo-agent": agentId, "x-echo-agent-connection": "test:device", "x-echo-agent-bridge-key": "bridge",
  }, body: JSON.stringify({ action, ...payload }) }));
  const start = () => POST(new Request(url, { method: "POST", headers: admin, body: JSON.stringify({ agentId,
    app: "测试 App", tab: "热播", packageName: "com.test.app", maxFrames: 3, textMode: false }) }));
  const detail = (id, suffix = "") => GET(new Request(`${url}?id=${id}${suffix}`, { headers: admin })).then((response) => response.json());
  const created = await start();
  assert.equal(created.status, 201);
  const { id } = await created.json();
  assert.equal((await start()).status, 409);
  assert.equal((await (await rpc("signal")).json()).moduleScanId, id);
  assert.equal((await (await rpc("module-claim", { id })).json()).scan.tab, "热播");
  const image = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jY1cAAAAASUVORK5CYII=";
  for (let index = 0; index < 2; index++) {
    assert.equal((await rpc("module-frame", { id, image, frame: { index, width: 1, height: 1,
      vertical: index, row: 0, horizontal: 0, nodes: [] } })).status, 200);
  }
  assert.equal((await rpc("module-finish", { id, packageName: "com.test.app", complete: true })).status, 200);
  let scan;
  const until = Date.now() + 12_000;
  do {
    scan = await (await GET(new Request(`${url}?id=${id}`, { headers: admin }))).json();
    if (scan.status !== "recognizing") break;
    await delay(80);
  } while (Date.now() < until);
  assert.equal(scan.status, "started", scan.error);
  assert.equal(scan.complete, true);
  assert.equal(scan.recognized, 2);
  assert.equal(scan.elementCount, 3);
  assert.equal(scan.executable, 2);
  assert.equal(scan.elements[1].risk, true);
  assert.equal(scan.evaluation.status, "queued");
  assert.equal(scan.evaluation.total, 2);
  assert.equal(scan.evaluation.done, 0);
  assert.equal(scan.evaluation.rows[0].status, "pending");
  assert.equal(scan.evaluation.active, true);
  assert.equal(readJob(scan.jobId).remote.targetAgentId, agentId);
  assert.equal(readJob(scan.jobId).params.use_text_interface, false);
  assert.equal(readJob(scan.jobId).moduleRealtime, true);
  assert.equal(listJobs().some((job) => job.id === scan.jobId), false);
  assert.equal(listJobSummaryPage({ label: "all", page: 1, pageSize: 10 }).total, 0);
  assert.equal(readActiveRunJob().job, null);
  assert.equal(readActiveRunJob(undefined, agentId).busy, true);
  const meta = getDataset(scan.datasetId);
  assert.equal(listDatasets().some((dataset) => dataset.id === scan.datasetId), false);
  const csv = await readFile(meta.storedPath, "utf8");
  assert.match(csv, /MOD-001.*点击测试节目.*慢路径.*海报艺术字/);
  assert.doesNotMatch(csv, /立即续费/);
  const screenshot = await GET(new Request(`${url}?id=${id}&frame=1`, { headers: admin }));
  assert.equal(screenshot.headers.get("Content-Type"), "image/png");
  const { job: legacy } = await (await rpc("claim", { deviceOk: true, moduleScanSupported: true })).json();
  assert.equal(legacy, null);
  assert.equal((await (await rpc("heartbeat", { deviceOk: true, moduleScanSupported: true, moduleRealtimeSupported: true })).json()).ok, true);
  assert.equal((await (await rpc("signal")).json()).ready, true);
  const { job: claimed } = await (await rpc("claim", { deviceOk: true, moduleScanSupported: true, moduleRealtimeSupported: true })).json();
  assert.equal(claimed.id, scan.jobId);
  assert.equal(claimed.moduleRealtime, true);
  assert.equal(claimed.params.latency_enabled, true);
  assert.equal(claimed.params.wake_enabled, true);
  assert.equal(claimed.extension, ".csv");
  const claim = { id: claimed.id, claimId: claimed.claimId };
  const rerun = (caseId) => PATCH(new Request(url, { method: "PATCH", headers: admin,
    body: JSON.stringify({ id, action: "rerun-case", caseId, page: 1 }) }));
  const batch = (scope, result = "all") => PATCH(new Request(url, { method: "PATCH", headers: admin,
    body: JSON.stringify({ id, action: "rerun-batch", scope, page: 1, result }) }));
  const targetCase = { case_id: "MOD-001", name: "点击测试节目", index: 1 };
  const failedCase = { case_id: "MOD-002", name: "点击第二个节目", index: 2 };
  const progress = { current_name: targetCase.name, current_case_id: targetCase.case_id, current_index: 1, total: 2,
    phase: "device_running", phase_label: "正在播放语料", cases: [{ ...targetCase, status: "running", device_status: "running" },
      { ...failedCase, status: "pending", device_status: "pending" }] };
  assert.equal((await rpc("progress", { ...claim, progress })).status, 200);
  const running = await detail(id);
  assert.equal(running.evaluation.status, "running");
  assert.equal(running.evaluation.phase, "正在播放语料");
  assert.equal(running.evaluation.rows[0].status, "running");
  assert.equal((await rerun(failedCase.case_id)).status, 409);
  assert.equal((await batch("non_success")).status, 409);

  const caseKey = createHash("sha256").update(targetCase.case_id).digest("hex").slice(0, 24);
  const caseDir = path.join(jobDir(claimed.id), "attempts", String(claimed.attempt), "cases", caseKey);
  await mkdir(path.join(caseDir, "frames"), { recursive: true });
  await Promise.all([
    writeFile(path.join(caseDir, "case.json"), "{}"),
    writeFile(path.join(caseDir, "capture.mp4"), "recorded screen"),
    writeFile(path.join(caseDir, "evaluation.json"), JSON.stringify({ result_parsed: [{ reason: "片名一致" }] })),
    writeFile(path.join(caseDir, "latency_summary.json"), JSON.stringify({ mode: "secperf", enabled: true })),
    writeFile(path.join(caseDir, "timeline.json"), JSON.stringify({ actual_title: "测试节目", frames: [{ second: 1, file: "after-01.png" }],
      attempts: [{ number: 1, status: "failed", reason: "片名不同", dispatched: true }, { number: 2, status: "passed", dispatched: true }],
      return: { status: "returned", attempts: [{ number: 1, file: "return-01.png", returned: true }] } })),
    ...["00-before.png", "after-01.png", "return-01.png"].map((file) => writeFile(path.join(caseDir, "frames", file), Buffer.from(image, "base64"))),
  ]);
  const screenshotError = "exec-out screencap -p 截图超时";
  assert.equal((await rpc("finish", { ...claim, exitCode: 1, results: [{ ...targetCase, passed: true },
    { ...failedCase, passed: null, error: screenshotError }],
    progress: { ...progress, phase: "finished", phase_label: "评测结束", cases: [
      { ...targetCase, status: "passed", device_status: "done", judge_status: "passed" },
      { ...failedCase, status: "error", device_status: "error", judge_status: "skipped", error: screenshotError },
    ] } })).status, 200);
  const finished = await detail(id);
  assert.equal(finished.evaluation.status, "error");
  assert.equal(finished.evaluation.active, false);
  assert.equal(finished.evaluation.done, 2);
  assert.equal(finished.evaluation.counts.passed, 1);
  assert.equal(finished.evaluation.counts.error, 1);
  assert.equal(finished.evaluation.rows[0].evidence, true);
  assert.equal(finished.evaluation.rows[1].error, screenshotError);
  const onlyErrors = await detail(id, "&result=error&page=2");
  assert.equal(onlyErrors.page, 1);
  assert.equal(onlyErrors.elementCount, 3);
  assert.equal(onlyErrors.filteredElementCount, 1);
  assert.deepEqual(onlyErrors.elements.map(({ caseId }) => caseId), [failedCase.case_id]);
  assert.deepEqual(onlyErrors.evaluation.rows.map(({ status }) => status), ["error"]);
  assert.deepEqual(onlyErrors.evaluation.counts, finished.evaluation.counts);
  assert.deepEqual((await detail(id, "&result=failed")).elements, []);
  assert.equal((await GET(new Request(`${url}?id=${id}&result=bad`, { headers: admin }))).status, 400);
  assert.equal((await batch("failed")).status, 400);
  assert.equal((await batch("all")).status, 400);
  const evidence = await detail(id, `&case=${targetCase.case_id}`);
  assert.equal(evidence.reason, "片名一致");
  assert.equal(evidence.actualTitle, "测试节目");
  assert.equal(evidence.back.status, "returned");
  assert.match(evidence.video.url, /file=capture\.mp4&attempt=1$/);
  assert.deepEqual(evidence.attempts.map(({ status }) => status), ["failed", "passed"]);
  assert.equal(evidence.latency.mode, "secperf");
  assert.deepEqual(evidence.frames.map(({ label }) => label), ["下发前", "点击后第 1 秒", "第 1 次返回核验"]);
  assert.equal((await rerun("INVALID")).status, 404);
  const rescheduled = await rerun(failedCase.case_id);
  assert.equal(rescheduled.status, 202);
  const queued = await rescheduled.json();
  assert.equal(queued.jobId, scan.jobId);
  assert.equal(queued.evaluation.attempt, 2);
  assert.equal(queued.evaluation.done, 1);
  assert.deepEqual(queued.evaluation.rows.map(({status}) => status), ["passed", "pending"]);
  assert.equal(queued.evaluation.rows[1].error, undefined);
  assert.equal((await rerun(failedCase.case_id)).status, 409);
  const { job: rerunJob } = await (await rpc("claim", { deviceOk: true, moduleScanSupported: true, moduleRealtimeSupported: true })).json();
  assert.deepEqual(rerunJob.caseIds, [failedCase.case_id]);
  assert.equal((await rpc("finish", { id: rerunJob.id, claimId: rerunJob.claimId, exitCode: 0, results: [{ ...failedCase, passed: true }],
    progress: { ...progress, total: 1, phase: "finished", cases: [
      { ...failedCase, index: 1, status: "passed", device_status: "done", judge_status: "passed" },
    ] } })).status, 200);
  const rerunFinished = await detail(id);
  assert.equal(rerunFinished.evaluation.counts.passed, 2);
  assert.equal(rerunFinished.evaluation.counts.error, 0);
  const keptEvidence = await detail(id, `&case=${targetCase.case_id}`);
  assert.equal(keptEvidence.reason, "片名一致");
  assert.match(keptEvidence.video.url, /file=capture\.mp4&attempt=2$/);
  assert.equal((await (await GET(new Request(url, { headers: admin }))).json()).items[0].evaluationStatus, "passed");
  assert.equal((await batch("non_success")).status, 400);
  const bulkResponse = await batch("passed", "passed");
  assert.equal(bulkResponse.status, 202);
  const bulk = await bulkResponse.json();
  assert.equal(bulk.jobId, scan.jobId);
  assert.equal(bulk.evaluation.attempt, 3);
  assert.equal(bulk.evaluation.counts.pending, 2);
  assert.equal(bulk.filteredElementCount, 0);
  const { job: bulkJob } = await (await rpc("claim", { deviceOk: true, moduleScanSupported: true, moduleRealtimeSupported: true })).json();
  assert.deepEqual(bulkJob.caseIds, [targetCase.case_id, failedCase.case_id]);
  assert.equal((await rpc("finish", { id: bulkJob.id, claimId: bulkJob.claimId, exitCode: 1,
    results: [{ ...targetCase, passed: false }, { ...failedCase, passed: true }],
    progress: { ...progress, phase: "finished", cases: [
      { ...targetCase, status: "failed", device_status: "done", judge_status: "failed" },
      { ...failedCase, status: "passed", device_status: "done", judge_status: "passed" },
    ] } })).status, 200);
  const bulkFinished = await detail(id, "&result=failed");
  assert.deepEqual(bulkFinished.evaluation.rows.map(({ id }) => id), [targetCase.case_id]);
  assert.equal(bulkFinished.evaluation.counts.passed, 1);
  assert.equal((await PATCH(new Request(url, { method: "PATCH", headers: admin, body: JSON.stringify({ id: scan.jobId, action: "stop" }) }))).status, 404);
});
