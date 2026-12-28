import assert from "node:assert/strict";
import { mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { registerHooks } from "node:module";
import { tmpdir } from "node:os";
import path from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import test from "node:test";

test("module screenshots generate a deduplicated dataset and queue evaluation on the selected S50", async (t) => {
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
]}))`);
  const { createCloudAgent } = await import("../src/lib/cloud-agent-config.ts");
  const { connectAgentState } = await import("../src/lib/agent-state.ts");
  const { GET, POST } = await import("../src/app/api/module-tests/route.ts");
  const { POST: agentPost } = await import("../src/app/api/agent/route.ts");
  const { readJob } = await import("../src/lib/jobs.ts");
  const { getDataset } = await import("../src/lib/datasets.ts");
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
    app: "测试 App", tab: "热播", packageName: "com.test.app", maxFrames: 3, textMode: true }) }));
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
  assert.equal(scan.elementCount, 2);
  assert.equal(scan.executable, 1);
  assert.equal(scan.elements[1].risk, true);
  assert.equal(readJob(scan.jobId).remote.targetAgentId, agentId);
  assert.equal(readJob(scan.jobId).params.use_text_interface, true);
  assert.equal(readJob(scan.jobId).moduleRealtime, true);
  const meta = getDataset(scan.datasetId);
  const csv = await readFile(meta.storedPath, "utf8");
  assert.match(csv, /MOD-001.*点击测试节目.*慢路径.*海报艺术字/);
  assert.doesNotMatch(csv, /立即续费/);
  const screenshot = await GET(new Request(`${url}?id=${id}&frame=1`, { headers: admin }));
  assert.equal(screenshot.headers.get("Content-Type"), "image/png");
  const { job: legacy } = await (await rpc("claim", { deviceOk: true, moduleScanSupported: true })).json();
  assert.equal(legacy, null);
  const { job: claimed } = await (await rpc("claim", { deviceOk: true, moduleScanSupported: true, moduleRealtimeSupported: true })).json();
  assert.equal(claimed.id, scan.jobId);
  assert.equal(claimed.moduleRealtime, true);
  assert.equal(claimed.params.latency_enabled, true);
  assert.equal(claimed.extension, ".csv");
});
