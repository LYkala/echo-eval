import { randomUUID } from "node:crypto";
import { PassThrough } from "node:stream";
import { WebSocket, WebSocketServer } from "ws";

const agentPath = "/api/agent";
const socketPath = "/ws/agent";
const requestId = /^[a-f0-9]{32}$/;
const agentIdPattern = /^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$/;
const modelPath = /^\/api\/agent\/model\/job_[0-9a-zA-Z_-]+\/[0-9a-zA-Z_-]+\/chat\/completions$/;
const actions = new Set([
  "heartbeat", "claim", "recover", "progress", "finish", "env-check-claim", "env-check-finish",
]);
const maxFile = 256 * 1024 * 1024;
const maxChunk = 256 * 1024;
const maxMessage = 25 * 1024 * 1024;
const loggedAssetKinds = new Set(["dataset", "tts", "wake"]);

function logRequestFailure(agentId, target, message, status, reason) {
  const isModel = target.pathname !== agentPath;
  const { method } = message;
  const job = isModel ? target.pathname.split("/")[4]
    : method === "POST" ? message.body?.id : target.searchParams.get("job");
  const kind = target.searchParams.get("kind") || "dataset";
  let operation = "vision-judge";
  if (!isModel) {
    if (method === "GET") operation = loggedAssetKinds.has(kind) ? kind : "asset-download";
    else if (method === "PUT") operation = "evidence-upload";
    else operation = message.body.action;
  }
  const jobId = typeof job === "string" && /^job_[0-9A-Za-z_-]{1,96}$/.test(job) ? job : undefined;
  console.warn("[cloud-agent] request failed", {
    at: new Date().toISOString(), agentId, jobId, requestId: message.id, operation, status, reason,
  });
}

function rejectUpgrade(socket, code, reason) {
  if (!socket.destroyed) {
    socket.end(`HTTP/1.1 ${code} ${reason}\r\nConnection: close\r\nContent-Length: 0\r\n\r\n`);
  }
}

function send(ws, message) {
  const data = Buffer.isBuffer(message) ? message : JSON.stringify(message);
  return new Promise((resolve, reject) => {
    if (ws.readyState !== WebSocket.OPEN) {
      reject(new Error("WebSocket is closed"));
      return;
    }
    ws.send(data, (error) => error ? reject(error) : resolve());
  });
}

function requestTarget(origin, message) {
  if (typeof message.path !== "string" || !message.path.startsWith(agentPath) || message.path.length > 4096) return null;
  const target = new URL(message.path, origin);
  if (target.origin !== origin || target.hash) return null;
  if (target.pathname === agentPath) {
    if (message.method === "POST" && !target.search && actions.has(message.body?.action)) return target;
    if (message.method === "GET" || message.method === "PUT") return target;
  }
  if (message.method === "POST" && !target.search && modelPath.test(target.pathname)) return target;
  return null;
}

async function sendDownload(ws, id, response) {
  await send(ws, { type: "response", id, status: response.status, binary: true });
  const prefix = Buffer.from(id, "hex");
  for await (const value of response.body ?? []) {
    const bytes = Buffer.from(value);
    for (let offset = 0; offset < bytes.length; offset += maxChunk) {
      await send(ws, Buffer.concat([prefix, bytes.subarray(offset, offset + maxChunk)]));
    }
  }
  await send(ws, { type: "end", id });
}

function readUploadChunk(session, bytes) {
  const upload = session.upload;
  if (!upload || bytes.length <= 16 || bytes.length > maxChunk + 16 ||
      bytes.subarray(0, 16).toString("hex") !== upload.id || bytes.length - 16 > upload.remaining) {
    session.ws.close(1008, "Unexpected upload data");
    return;
  }
  const chunk = bytes.subarray(16);
  upload.remaining -= chunk.length;
  if (upload.remaining === 0) {
    clearTimeout(upload.timer);
    upload.stream.end(chunk);
  } else {
    upload.timer.refresh();
    if (!upload.stream.write(chunk)) {
      session.ws.pause();
      upload.stream.once("drain", () => session.ws.resume());
    }
  }
}

async function handleRequest(session, origin, message) {
  const { ws, requests, headers } = session;
  const agentId = headers["x-echo-agent"];
  const { id, method } = message;
  const target = requestTarget(origin, message);
  if (!target) {
    await send(ws, { type: "response", id, status: 400, body: { error: "不支持的 Agent 请求" } });
    return;
  }

  requests.add(id);
  let upload;
  let streaming = false;
  try {
    const options = {
      method,
      headers: { ...headers },
      redirect: "manual",
      signal: AbortSignal.any([session.abort.signal, AbortSignal.timeout(300_000)]),
    };
    if (method === "PUT") {
      const { length, sha256 } = message;
      if (session.upload || !Number.isSafeInteger(length) || length < 0 || length > maxFile ||
          typeof sha256 !== "string" || !/^[a-f0-9]{64}$/.test(sha256)) {
        logRequestFailure(agentId, target, message, 400, "invalid-upload");
        await send(ws, { type: "response", id, status: 400, body: { error: "无效证据上传请求" } });
        return;
      }
      options.headers["content-type"] = "application/octet-stream";
      options.headers["x-content-sha256"] = sha256;
      options.headers["content-length"] = String(length);
      if (length === 0) {
        options.body = Buffer.alloc(0);
      } else {
        const stream = new PassThrough({ highWaterMark: maxChunk * 2 });
        stream.on("error", () => {});
        const timer = setTimeout(() => {
          logRequestFailure(agentId, target, message, 408, "upload-timeout");
          ws.terminate();
        }, 45_000);
        upload = { id, stream, timer, remaining: length };
        session.upload = upload;
        options.body = stream;
        options.duplex = "half";
      }
    } else if (method === "POST") {
      options.headers["content-type"] = "application/json";
      options.body = JSON.stringify(message.body);
    }

    if (!await session.registration) return;
    const response = await fetch(target, options);
    const contentType = response.headers.get("content-type") ?? "";
    if (response.ok && method === "GET" && message.download === true) {
      streaming = true;
      await sendDownload(ws, id, response);
    } else {
      const body = contentType.includes("application/json")
        ? await response.json()
        : { error: "云端未返回 JSON" };
      if (!contentType.includes("application/json")) await response.body?.cancel();
      const status = response.ok && !contentType.includes("application/json") ? 502 : response.status;
      const isHeartbeat = method === "POST" && target.pathname === agentPath && message.body.action === "heartbeat";
      if (status >= 500 || (status >= 400 && !isHeartbeat)) {
        logRequestFailure(agentId, target, message, status, "bridge-response");
      }
      await send(ws, { type: "response", id, status, body });
    }
  } catch (error) {
    const reason = session.abort.signal.aborted ? "agent-disconnected"
      : error?.name === "TimeoutError" ? "bridge-timeout" : "bridge-error";
    logRequestFailure(agentId, target, message, 502, reason);
    if (streaming) ws.terminate();
    else if (ws.readyState === WebSocket.OPEN) {
      await send(ws, { type: "response", id, status: 502, body: { error: "云端处理 Agent 请求失败" } });
    }
  } finally {
    requests.delete(id);
    if (upload) {
      clearTimeout(upload.timer);
      upload.stream.destroy();
      session.upload = null;
      ws.resume();
    }
  }
}

export function attachAgentGateway(server, { origin, bridgeKey, serverId = randomUUID() }) {
  const sessions = new Map();
  const wss = new WebSocketServer({ noServer: true, maxPayload: maxMessage, perMessageDeflate: false });
  let scheduled;
  let closed = false;

  function control(headers, action) {
    return fetch(origin + agentPath, {
      method: "POST",
      headers: { ...headers, "content-type": "application/json" },
      body: JSON.stringify({ action }),
      redirect: "error",
      signal: AbortSignal.timeout(5000),
    });
  }

  async function sendState(session) {
    if (!session.registered || session.ws.readyState !== WebSocket.OPEN) return;
    if (session.checking) {
      session.refresh = true;
      return;
    }
    session.checking = true;
    try {
      do {
        session.refresh = false;
        const response = await control(session.headers, "signal");
        if (response.status === 401 || response.status === 403) {
          await response.body?.cancel();
          session.ws.close(4003, "Agent access revoked");
          return;
        }
        if (!response.ok) {
          await response.body?.cancel();
          return;
        }
        const data = await response.json();
        const dataKey = JSON.stringify(data);
        if (dataKey !== session.lastState) {
          await send(session.ws, { type: "state", ...data });
          session.lastState = dataKey;
        }
      } while (session.refresh && session.ws.readyState === WebSocket.OPEN);
    } catch {
      // Periodic reconciliation refreshes state after a transient local failure.
    } finally {
      session.checking = false;
    }
  }

  function scheduleState() {
    if (closed || scheduled) return;
    scheduled = setTimeout(() => {
      scheduled = undefined;
      for (const session of sessions.values()) void sendState(session);
    }, 40);
  }

  function accept(ws, agentId, headers) {
    const session = { ws, headers, abort: new AbortController(), requests: new Set(), upload: null, lastPong: Date.now() };
    sessions.set(agentId, session);
    session.registration = control(headers, "socket-connect").then(async (response) => {
      await response.body?.cancel();
      session.registered = response.ok;
      if (response.ok) console.info("[cloud-agent] WebSocket connected", { at: new Date().toISOString(), agentId });
      else {
        console.warn("[cloud-agent] WebSocket registration rejected", { at: new Date().toISOString(), agentId, status: response.status });
        ws.close(4003, "Agent access revoked");
      }
      return response.ok;
    }).catch(() => {
      console.warn("[cloud-agent] WebSocket registration failed", { at: new Date().toISOString(), agentId });
      ws.terminate();
      return false;
    });
    ws.on("pong", () => { session.lastPong = Date.now(); });
    ws.on("error", () => ws.terminate());
    ws.on("close", (code) => {
      const pendingRequests = session.requests.size;
      session.abort.abort();
      if (session.upload) {
        clearTimeout(session.upload.timer);
        session.upload.stream.destroy();
      }
      void session.registration.then(async (registered) => {
        if (registered) {
          const context = { at: new Date().toISOString(), agentId, code, pendingRequests };
          if (closed || code === 1000 || code === 1001) console.info("[cloud-agent] WebSocket disconnected", context);
          else console.warn("[cloud-agent] WebSocket disconnected", context);
        }
        if (registered && !closed) {
          const response = await control(headers, "socket-disconnect");
          await response.body?.cancel();
        }
      }).catch(() => {}).finally(() => {
        if (sessions.get(agentId) === session) sessions.delete(agentId);
      });
    });
    ws.on("message", (frame, binary) => {
      if (binary) {
        readUploadChunk(session, frame);
        return;
      }
      let message;
      try { message = JSON.parse(frame.toString()); } catch { /* Leave invalid messages undefined. */ }
      if (message?.type !== "request" || typeof message.id !== "string" || !requestId.test(message.id) ||
          session.requests.has(message.id) || session.requests.size >= 8) {
        ws.close(1008, "Invalid request");
        return;
      }
      void handleRequest(session, origin, message).catch(() => ws.terminate());
    });
    void session.registration.then(() => sendState(session));
  }

  server.on("upgrade", (request, socket, head) => {
    const onError = () => socket.destroy();
    socket.on("error", onError);
    if (closed || request.url !== socketPath) {
      rejectUpgrade(socket, 404, "Not Found");
      return;
    }
    const agentId = request.headers["x-echo-agent"];
    const authorization = request.headers.authorization;
    if (typeof agentId !== "string" || !agentIdPattern.test(agentId) || !authorization ||
        !authorization.startsWith("Bearer ") || authorization.length > 512) {
      rejectUpgrade(socket, 401, "Unauthorized");
      return;
    }
    const headers = {
      authorization,
      "x-echo-agent": agentId,
      "x-echo-agent-bridge-key": bridgeKey,
      "x-echo-agent-connection": `${serverId}:${randomUUID()}`,
    };
    void control(headers, "socket-auth").then(async (response) => {
      await response.body?.cancel();
      if (!response.ok) {
        rejectUpgrade(socket, response.status === 401 ? 401 : 503, response.status === 401 ? "Unauthorized" : "Unavailable");
      } else if (sessions.has(agentId)) {
        console.warn("[cloud-agent] duplicate WebSocket rejected", { at: new Date().toISOString(), agentId });
        rejectUpgrade(socket, 409, "Agent already connected");
      } else if (!closed && !socket.destroyed) {
        socket.off("error", onError);
        wss.handleUpgrade(request, socket, head, (ws) => accept(ws, agentId, headers));
      }
    }).catch(() => rejectUpgrade(socket, 503, "Unavailable"));
  });

  const stateTimer = setInterval(() => {
    scheduleState();
    // An offline agent cannot supply heartbeats. Sweep even with no clients.
    void control({ "x-echo-agent-bridge-key": bridgeKey }, "sweep-offline")
      .then(response => response.body?.cancel()).catch(() => {});
  }, 8000);
  const pingTimer = setInterval(() => {
    for (const session of sessions.values()) {
      if (Date.now() - session.lastPong > 35_000) session.ws.terminate();
      else if (session.ws.readyState === WebSocket.OPEN) session.ws.ping();
    }
  }, 15_000);
  process.on("echo-eval-cloud-job-change", scheduleState);
  process.on("echo-eval-cloud-agent-change", scheduleState);

  return {
    close() {
      closed = true;
      clearTimeout(scheduled);
      clearInterval(stateTimer);
      clearInterval(pingTimer);
      process.off("echo-eval-cloud-job-change", scheduleState);
      process.off("echo-eval-cloud-agent-change", scheduleState);
      for (const session of sessions.values()) session.ws.terminate();
      wss.close();
    },
  };
}
