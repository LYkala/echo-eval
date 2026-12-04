import { randomBytes, randomUUID } from "node:crypto";
import { createServer } from "node:http";
import next from "next";
import { attachAgentGateway } from "./server-agent-ws.mjs";

const hostname = process.env.ECHO_EVAL_WEB_HOST || "127.0.0.1";
const port = Number(process.env.PORT || 8780);
const origin = `http://127.0.0.1:${port}`;
const bridgeKey = randomBytes(32).toString("hex");
const serverId = randomUUID();
process.env.ECHO_EVAL_AGENT_BRIDGE_KEY = bridgeKey;
process.env.ECHO_EVAL_AGENT_SERVER_ID = serverId;

const app = next({ dev: false, hostname, port });
await app.prepare();
const handle = app.getRequestHandler();
const server = createServer((request, response) => {
  if (request.url === "/ws/agent") {
    response.writeHead(426, { Upgrade: "websocket" }).end("WebSocket upgrade required");
    return;
  }
  void handle(request, response).catch(() => {
    if (response.headersSent) response.destroy();
    else response.writeHead(500).end("Internal server error");
  });
});

const gateway = attachAgentGateway(server, { origin, bridgeKey, serverId });
server.listen(port, hostname, () => {
  console.log(`Echo Eval is listening on ${hostname}:${port}`);
  console.log("Field Agent WebSocket endpoint: /ws/agent");
});

function shutdown() {
  gateway.close();
  server.close(() => process.exit(0));
  server.closeAllConnections();
}

process.once("SIGINT", shutdown);
process.once("SIGTERM", shutdown);
