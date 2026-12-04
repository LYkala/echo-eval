import assert from "node:assert/strict";
import { once, on } from "node:events";
import { createHash, randomUUID } from "node:crypto";
import { createServer } from "node:http";
import { test } from "node:test";
import { WebSocket } from "ws";
import { attachAgentGateway } from "../server-agent-ws.mjs";

const token = "gateway-test-token";
const bridgeKey = "gateway-test-bridge-key";
const device = "s50-test";
const headers = { Authorization: `Bearer ${token}`, "X-Echo-Agent": device };
const chunkLength = 256 * 1024;

async function bodyOf(request) {
  const parts = [];
  for await (const part of request) parts.push(part);
  return Buffer.concat(parts);
}

test("WebSocket authenticates devices, pushes commands and streams both file directions", async (t) => {
  let valid = true;
  const file = Buffer.alloc(chunkLength * 2 + 13, 3);
  const sha256 = createHash("sha256").update(file).digest("hex");
  let state = { ready: false, command: null };
  const reportedChecks = [];
  const server = createServer(async (request, response) => {
    const reply = (data, status = 200) => response.writeHead(status, { "Content-Type": "application/json" }).end(JSON.stringify(data));
    if (!valid || request.headers.authorization !== `Bearer ${token}` || request.headers["x-echo-agent-bridge-key"] !== bridgeKey) {
      return reply({ error: "unauthorized" }, 401);
    }
    if (request.method === "GET") {
      response.writeHead(200, { "Content-Type": "application/octet-stream" }).end(file);
      return;
    }
    if (request.method === "PUT") {
      const uploaded = await bodyOf(request);
      assert.deepEqual(uploaded, file);
      assert.equal(request.headers["x-content-sha256"], sha256);
      return reply({ ok: true });
    }
    const body = JSON.parse(await bodyOf(request));
    if (body.action === "env-check-claim" || body.action === "env-check-finish") reportedChecks.push(body);
    reply(body.action === "signal" ? state : { ok: true });
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  const origin = `http://127.0.0.1:${server.address().port}`;
  const gateway = attachAgentGateway(server, { origin, bridgeKey });
  t.after(() => {
    gateway.close();
    server.close();
    server.closeAllConnections();
  });
  const address = origin.replace("http:", "ws:") + "/ws/agent";

  const unauthenticated = new WebSocket(address);
  const [, denial] = await once(unauthenticated, "unexpected-response");
  assert.equal(denial.statusCode, 401);
  denial.resume();
  unauthenticated.terminate();
  unauthenticated.on("error", () => {});

  const ws = new WebSocket(address, { headers });
  const inbox = on(ws, "message", { signal: AbortSignal.timeout(10_000) });
  const nextFrame = async () => (await inbox.next()).value;
  const nextMessage = async () => JSON.parse((await nextFrame())[0]);
  await once(ws, "open");
  assert.deepEqual(await nextMessage(), { type: "state", ...state });

  const duplicate = new WebSocket(address, { headers });
  const [, duplicateDenial] = await once(duplicate, "unexpected-response");
  assert.equal(duplicateDenial.statusCode, 409);
  duplicateDenial.resume();
  duplicate.terminate();
  duplicate.on("error", () => {});

  state = { ready: false, command: "pause", jobId: "job_test" };
  process.emit("echo-eval-cloud-job-change");
  assert.deepEqual(await nextMessage(), { type: "state", ...state });
  const messageId = () => randomUUID().replaceAll("-", "");
  const send = (message) => ws.send(JSON.stringify({ type: "request", ...message }));

  const checkId = randomUUID();
  state = { ready: false, command: null, envCheckId: checkId };
  process.emit("echo-eval-cloud-agent-change");
  assert.deepEqual(await nextMessage(), { type: "state", ...state });
  const envMessages = [
    { action: "env-check-claim", checkId },
    { action: "env-check-finish", checkId, items: [{ key: "device", label: "S50", ok: false, detail: "离线", required: true }] },
  ];
  for (const body of envMessages) {
    const id = messageId();
    send({ id, method: "POST", path: "/api/agent", body });
    assert.deepEqual(await nextMessage(), { type: "response", id, status: 200, body: { ok: true } });
  }
  assert.deepEqual(reportedChecks, envMessages);

  const downloadId = messageId();
  send({ id: downloadId, method: "GET", path: "/api/agent?kind=dataset", download: true });
  assert.deepEqual(await nextMessage(), { type: "response", id: downloadId, status: 200, binary: true });
  const received = [];
  let frame;
  while ((frame = await nextFrame())[1]) {
    const data = frame[0];
    assert.equal(data.subarray(0, 16).toString("hex"), downloadId);
    assert.ok(data.length <= chunkLength + 16);
    received.push(data.subarray(16));
  }
  assert.deepEqual(JSON.parse(frame[0]), { type: "end", id: downloadId });
  assert.deepEqual(Buffer.concat(received), file);

  const uploadId = messageId();
  send({ id: uploadId, method: "PUT", path: "/api/agent?name=capture.mp4", length: file.length, sha256 });
  const controlId = messageId();
  send({ id: controlId, method: "POST", path: "/api/agent", body: { action: "progress" } });
  assert.deepEqual(await nextMessage(), { type: "response", id: controlId, status: 200, body: { ok: true } });
  for (let offset = 0; offset < file.length; offset += chunkLength) {
    ws.send(Buffer.concat([Buffer.from(uploadId, "hex"), file.subarray(offset, offset + chunkLength)]));
  }
  assert.deepEqual(await nextMessage(), { type: "response", id: uploadId, status: 200, body: { ok: true } });

  const blockedId = messageId();
  send({ id: blockedId, method: "GET", path: "/api/config/agent" });
  const blocked = await nextMessage();
  assert.equal(blocked.id, blockedId);
  assert.equal(blocked.status, 400);

  valid = false;
  const didClose = once(ws, "close");
  process.emit("echo-eval-cloud-agent-change");
  assert.equal((await didClose)[0], 4003);
  await inbox.return();
});
