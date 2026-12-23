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
  const backgroundMessages = [];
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
    if (body.action?.startsWith("background-")) backgroundMessages.push(body);
    if (body.action === "confirm-run") {
      assert.equal(body.id, "job_test");
      assert.equal(body.claimId, "test-claim");
      assert.equal(body.attempt, 2);
      return reply({ ok: true, id: body.id, claimId: body.claimId, attempt: body.attempt, command: "pause" });
    }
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

  const background = [
    {action:"background-begin", id:"job_test", claimId:"test-claim"},
    {action:"background-result", id:"job_test", claimId:"test-claim", round:1, outcomes:["output"]},
    {action:"background-tick", id:"job_test", claimId:"test-claim", launched:2, batches:[]},
    {action:"background-error", id:"job_test", claimId:"test-claim"},
  ];
  for (const body of background) {
    const id = messageId();
    send({ id, method:"POST", path:"/api/agent", body });
    assert.deepEqual(await nextMessage(), {type:"response", id, status:200, body:{ok:true}});
  }
  assert.deepEqual(backgroundMessages, background);

  // A 22-minute session can exceed the legacy 25 MiB frame limit.
  const pathForAudio = "/api/agent/model/job_test/claim/chat/completions";
  const largeAudio = "A".repeat(25 * 1024 * 1024 + 512);
  for (const [profile, expected] of [["audio_mos", 200], ["vl_eval", 413]]) {
    const id = messageId();
    send({ id, method: "POST", path: pathForAudio, body: { profile, messages: [largeAudio] } });
    const response = await nextMessage();
    assert.equal(response.id, id);
    assert.equal(response.status, expected);
  }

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
  send({ id: controlId, method: "POST", path: "/api/agent", body: {
    action: "confirm-run", id: "job_test", claimId: "test-claim", attempt: 2,
  } });
  assert.deepEqual(await nextMessage(), {
    type: "response", id: controlId, status: 200,
    body: { ok: true, id: "job_test", claimId: "test-claim", attempt: 2, command: "pause" },
  });
  const progressId = messageId();
  send({ id: progressId, method: "POST", path: "/api/agent", body: { action: "progress" } });
  assert.deepEqual(await nextMessage(), { type: "response", id: progressId, status: 200, body: { ok: true } });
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

async function openTestGateway(t, respond) {
  const server = createServer(async (request, response) => {
    const reply = (data, status = 200) => response.writeHead(status, { "Content-Type": "application/json" }).end(JSON.stringify(data));
    if (request.method === "PUT") {
      request.on("error", () => {});
      request.once("data", () => reply({ error: "bridge rejected upload" }, 502));
      return;
    }
    const { action } = JSON.parse(await bodyOf(request));
    await respond(action, request, reply);
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  const origin = "http://127.0.0.1:" + server.address().port;
  const gateway = attachAgentGateway(server, { origin, bridgeKey });
  t.after(() => {
    gateway.close();
    server.close();
    server.closeAllConnections();
  });
  const address = origin.replace("http:", "ws:") + "/ws/agent";
  return () => {
    const socket = new WebSocket(address, { headers });
    const inbox = on(socket, "message", { signal: AbortSignal.timeout(10_000) });
    const nextMessage = async () => JSON.parse((await inbox.next()).value[0]);
    const send = message => socket.send(JSON.stringify({ type: "request", ...message }));
    t.after(() => { void inbox.return(); });
    return { socket, nextMessage, send };
  };
}

function controlRequest(id, action = "heartbeat") {
  return { id, method: "POST", path: "/api/agent", body: { action } };
}

test("a rejected upload discards only its outstanding bytes and leaves requests working", { timeout: 10_000 }, async (t) => {
  const connect = await openTestGateway(t, (action, _request, reply) =>
    reply(action === "signal" ? { ready: false } : { ok: true }));
  const { socket, nextMessage, send } = connect();
  await once(socket, "open");
  assert.deepEqual(await nextMessage(), { type: "state", ready: false });
  const upload = randomUUID().replaceAll("-", "");
  const heartbeat = randomUUID().replaceAll("-", "");
  send({ id: upload, method: "PUT", path: "/api/agent?name=capture.mp4", length: 3000, sha256: "a".repeat(64) });
  const chunk = Buffer.concat([Buffer.from(upload, "hex"), Buffer.alloc(1000)]);
  socket.send(chunk);
  const failed = await nextMessage();
  assert.equal(failed.id, upload);
  assert.equal(failed.status, 502);
  socket.send(chunk);
  socket.send(chunk);
  send(controlRequest(heartbeat));
  assert.deepEqual(await nextMessage(), { type: "response", id: heartbeat, status: 200, body: { ok: true } });
  const closed = once(socket, "close");
  socket.send(chunk);
  assert.equal((await closed)[0], 1008);
});

for (const failure of ["503", "reset"]) {
  test("registration retries " + failure + " on the same socket", { timeout: 10_000 }, async (t) => {
    let registrations = 0;
    const connectionIds = [];
    const connect = await openTestGateway(t, (action, request, reply) => {
      if (action === "socket-connect") {
        connectionIds.push(request.headers["x-echo-agent-connection"]);
        registrations++;
        if (registrations === 1) {
          if (failure === "reset") return request.socket.destroy();
          return reply({ error: "not ready" }, 503);
        }
      }
      reply(action === "signal" ? { ready: true } : { ok: true });
    });
    const { socket, nextMessage, send } = connect();
    await once(socket, "open");
    assert.deepEqual(await nextMessage(), { type: "state", ready: true });
    assert.equal(registrations, 2);
    assert.equal(connectionIds[0], connectionIds[1]);
    const heartbeat = randomUUID().replaceAll("-", "");
    send(controlRequest(heartbeat));
    assert.deepEqual(await nextMessage(), { type: "response", id: heartbeat, status: 200, body: { ok: true } });
  });
}

for (const [status, expectedClose, expectedAttempts, expectedReason] of [
  [403, 4003, 1, "Agent access revoked"],
  [503, 1013, 2, "Agent registration unavailable"],
]) {
  test("registration maps HTTP " + status + " to close code " + expectedClose, { timeout: 10_000 }, async (t) => {
    let registrations = 0;
    const connect = await openTestGateway(t, (action, _request, reply) => {
      if (action === "socket-connect") {
        registrations++;
        return reply({ error: "registration failed" }, status);
      }
      reply({ ok: true });
    });
    const { socket } = connect();
    const [code, reason] = await once(socket, "close");
    assert.equal(code, expectedClose);
    assert.equal(reason.toString(), expectedReason);
    assert.equal(registrations, expectedAttempts);
  });
}

test("the same ID can reconnect while old connection-scoped cleanup is pending", { timeout: 10_000 }, async (t) => {
  const disconnectStarted = Promise.withResolvers();
  const finishDisconnect = Promise.withResolvers();
  const connectionIds = [];
  const connect = await openTestGateway(t, async (action, request, reply) => {
    if (action === "socket-connect") connectionIds.push(request.headers["x-echo-agent-connection"]);
    if (action === "socket-disconnect") {
      disconnectStarted.resolve(request.headers["x-echo-agent-connection"]);
      await finishDisconnect.promise;
    }
    reply(action === "signal" ? { ready: true } : { ok: true });
  });
  t.after(finishDisconnect.resolve);
  const previous = connect();
  assert.equal((await previous.nextMessage()).type, "state");
  previous.socket.close();
  assert.equal(await disconnectStarted.promise, connectionIds[0]);
  const current = connect();
  assert.equal((await current.nextMessage()).type, "state");
  assert.notEqual(connectionIds[0], connectionIds[1]);
  finishDisconnect.resolve();
  const heartbeat = randomUUID().replaceAll("-", "");
  current.send(controlRequest(heartbeat));
  assert.deepEqual(await current.nextMessage(), { type: "response", id: heartbeat, status: 200, body: { ok: true } });
});

test("request saturation returns a per-request error and keeps the socket open", { timeout: 10_000 }, async (t) => {
  const release = Promise.withResolvers();
  const connect = await openTestGateway(t, async (action, _request, reply) => {
    if (action === "progress") await release.promise;
    reply(action === "signal" ? { ready: true } : { ok: true });
  });
  t.after(release.resolve);
  const { socket, nextMessage, send } = connect();
  assert.equal((await nextMessage()).type, "state");
  const pending = Array.from({ length: 8 }, () => randomUUID().replaceAll("-", ""));
  for (const id of pending) send(controlRequest(id, "progress"));
  const excess = randomUUID().replaceAll("-", "");
  send(controlRequest(excess));
  const limited = await nextMessage();
  assert.equal(limited.id, excess);
  assert.equal(limited.status, 429);
  release.resolve();
  const completed = [];
  for (let index = 0; index < pending.length; index++) {
    const result = await nextMessage();
    assert.equal(result.status, 200);
    completed.push(result.id);
  }
  assert.deepEqual(completed.sort(), pending.sort());
  assert.equal(socket.readyState, WebSocket.OPEN);
});
