import { spawn } from "node:child_process";
import { repoRoot } from "@/lib/paths";
import { pythonChildEnv } from "@/lib/python-env";

export function runPythonSettings(module: string, label: string, body?: unknown) {
  return new Promise<{ data: unknown; status: number }>((resolve) => {
    const python = process.env.ECHO_EVAL_PYTHON || (process.platform === "win32" ? "python" : "python3");
    const args = ["-B", "-m", module];
    if (body !== undefined) args.push("save");
    const child = spawn(python, args, {
      cwd: repoRoot(), env: pythonChildEnv(), windowsHide: true,
      stdio: ["pipe", "pipe", "ignore"],
    });
    let output = "";
    const timer = setTimeout(() => {
      resolve({ data: { error: `${label}操作超时` }, status: 504 });
      child.kill();
    }, 10_000);
    child.stdout.setEncoding("utf8").on("data", (chunk: string) => { output += chunk; });
    child.stdin.on("error", () => {});
    child.on("error", () => {
      clearTimeout(timer);
      resolve({ data: { error: `无法启动 Python 读取${label}` }, status: 500 });
    });
    child.on("close", (code) => {
      clearTimeout(timer);
      try {
        resolve({ data: JSON.parse(output), status: code === 0 ? 200 : 400 });
      } catch {
        resolve({ data: { error: `${label}服务无响应` }, status: 500 });
      }
    });
    child.stdin.end(body === undefined ? undefined : JSON.stringify(body));
  });
}
