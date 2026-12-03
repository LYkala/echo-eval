import { createHash, randomBytes, timingSafeEqual } from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { cloudMode } from "./cloud-mode";
import { webDataRoot } from "./paths";

export type CloudAgentSettings = {
  agentId: string;
  configured: boolean;
  source: "console" | "environment" | "unset";
  updatedAt?: string;
};

const agentIdPattern = /^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$/;
export const validAgentId = (value: unknown): value is string => typeof value === "string" && agentIdPattern.test(value);
const settingsPath = () => path.join(webDataRoot(), "agent-config.json");
const hashToken = (token: string) => createHash("sha256").update(token).digest();

function readConfig(): CloudAgentSettings & { tokenHash: Buffer | null } {
  try {
    const saved = JSON.parse(fs.readFileSync(settingsPath(), "utf8"));
    if (!validAgentId(saved.agentId) || typeof saved.updatedAt !== "string" ||
        typeof saved.tokenHash !== "string" || !/^[0-9a-f]{64}$/.test(saved.tokenHash)) {
      throw new Error("Invalid Agent configuration");
    }
    return { agentId: saved.agentId, configured: true, source: "console", updatedAt: saved.updatedAt,
      tokenHash: Buffer.from(saved.tokenHash, "hex") };
  } catch (err) {
    if ((err as NodeJS.ErrnoException).code !== "ENOENT") throw err;
  }

  const agentId = process.env.ECHO_EVAL_AGENT_ID || "s50-site";
  const token = process.env.ECHO_EVAL_AGENT_TOKEN || "";
  return token.length >= 32
    ? { agentId, configured: true, source: "environment", tokenHash: hashToken(token) }
    : { agentId, configured: false, source: "unset", tokenHash: null };
}

export function cloudAgentSettings(): CloudAgentSettings {
  const { agentId, configured, source, updatedAt } = readConfig();
  return { agentId, configured, source, updatedAt };
}

export function issueAgentToken(agentId: string): CloudAgentSettings & { token: string } {
  const token = randomBytes(32).toString("base64url");
  const updatedAt = new Date().toISOString();
  const file = settingsPath();
  const temporary = `${file}.tmp`;
  fs.mkdirSync(path.dirname(file), { recursive: true });
  try {
    fs.writeFileSync(temporary, JSON.stringify({ agentId, updatedAt, tokenHash: hashToken(token).toString("hex") }), { mode: 0o600 });
    fs.renameSync(temporary, file);
  } finally {
    fs.rmSync(temporary, { force: true });
  }
  return { agentId, configured: true, source: "console", updatedAt, token };
}

export function authenticateAgentBearer(req: Request): string | null {
  const header = req.headers.get("authorization") || "";
  if (!cloudMode() || !header.startsWith("Bearer ")) return null;
  const { agentId, tokenHash } = readConfig();
  return tokenHash && timingSafeEqual(tokenHash, hashToken(header.slice(7))) ? agentId : null;
}
