import { execFile } from "node:child_process";
import { createHash, sign, verify, createPublicKey } from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { promisify } from "node:util";
import { repoRoot, webDataRoot } from "./paths";

const digest = (data: Buffer | string) => createHash("sha256").update(data).digest("hex");
const library = () => path.join(webDataRoot(), "s50-releases");
export const runtimeDir = () => path.join(repoRoot(), ".runtime", "s50-publisher");
const activeSigner = "126f071432d06dcaf851eaee868cbaa1ed291d84e3efe920c8a9c0623d237a03";
export const validId = (id: unknown): id is string => typeof id === "string" && /^[0-9a-f]{64}$/.test(id);
const key = () => fs.readFileSync(path.join(runtimeDir(), "publisher.pem"));

type FileInfo = { size: number; sha256: string; signer: string; version: string; label: string };
type Manifest = { schema: 1; site: "CN-B" | "EG"; app: FileInfo; test: FileInfo };
type Release = Manifest & { id: string; reason: string; createdAt: string };

function reason(data: Manifest) {
  if (data.app.signer !== data.test.signer) return "主包和测试包签名不配套";
  if (data.app.signer !== activeSigner) return "与内置版本签名不兼容，已隔离";
  if (data.app.version !== "84" || data.test.version !== "-") return "与内置版本不等版，待验证双向回装";
  return "";
}

export function release(id: string): Release {
  if (!validId(id)) throw Error("安装包版本标识无效");
  const file = path.join(library(), id, "manifest.json");
  const { data, signature } = JSON.parse(fs.readFileSync(file, "utf8"));
  if (typeof data !== "string" || digest(data) !== id ||
      !verify(null, Buffer.from(data), createPublicKey(key()), Buffer.from(signature, "base64"))) {
    throw Error("版本清单校验失败");
  }
  const item = JSON.parse(data) as Manifest;
  return { ...item, id, reason: reason(item), createdAt: fs.statSync(file).mtime.toISOString() };
}

export function requireRelease(id: string) {
  if (id === "builtin") return;
  let item: Release;
  try { item = release(id); } catch { throw Error("请重新选择已入库的 S50 版本"); }
  if (item.reason) throw Error(item.reason);
}

// File names are taken exclusively from the server's pinned catalog.
export function builtinAsset(name: string) {
  const id = name.slice("builtin-".length);
  if (!name.startsWith("builtin-") || !validId(id)) return null;
  const catalogFile = path.join(repoRoot(), "src", "echo_eval", "s50_local", "pairs.json");
  try {
    const pairs = JSON.parse(fs.readFileSync(catalogFile, "utf8"));
    const pinned = ["CN-B","EG"].flatMap(site => ["app","test"].map(role => pairs[site][role]))
      .find(item => item.sha256 === id);
    if (!pinned) return null;
    const file = path.join(runtimeDir(), "builtin", id + ".apk");
    const stat = fs.lstatSync(file);
    return stat.isFile() && stat.size === pinned.size ? file : null;
  } catch { return null; }
}

export function asset(id: string, name: string | null) {
  if (!validId(id) || !(name === "app" || name === "test" || name === "manifest")) return null;
  try {
    requireRelease(id);
    return path.join(library(), id, name === "manifest" ? "manifest.json" : name + ".apk");
  } catch { return null; }
}

export function versions() {
  const root = library();
  if (!fs.existsSync(root)) return [];
  return fs.readdirSync(root).filter(validId).map(release).sort((a,b) => b.createdAt.localeCompare(a.createdAt));
}

export async function addPair(site: Manifest["site"], files: [File,File]) {
  const root = library();
  fs.mkdirSync(root, {recursive:true, mode:0o700});
  if (fs.readdirSync(root).filter(validId).length >= 80) throw Error("版本库已满");
  const tmp = fs.mkdtempSync(path.join(root, ".check-"));
  try {
    const parts: {sha256:string;size:number}[] = [];
    const args = [];
    for (const [i, role] of ["app", "test"].entries()) {
      const file = files[i];
      if (!file || !file.name?.toLowerCase().endsWith(".apk") || file.size < 22 || file.size > 67108864)
        throw Error("请选择完整的主包和 androidTest 包，每个不超过 64 MiB");
      const buf = Buffer.from(await file.arrayBuffer());
      const dest = path.join(tmp, role + ".apk");
      fs.writeFileSync(dest, buf, {flag:"wx",mode:0o600});
      parts.push({sha256:digest(buf),size:buf.length});
      args.push(dest);
    }
    const tools = runtimeDir();
    const { stdout } = await promisify(execFile)("java", ["-Xmx256m","-cp",
      [tools, path.join(tools, "apksig.jar")].join(path.delimiter), "CheckPair", site, ...args],
      {cwd:tmp, timeout:30000, maxBuffer:4096, env:{NODE_ENV:process.env.NODE_ENV,PATH:process.env.PATH,LANG:"C"}});
    const lines = stdout.trim().split(/\r?\n/);
    if (lines.length !== 2) throw Error("未取得签名结果");
    const parse = (i: number) => {
      const [signer,version,label] = lines[i].split(" ");
      if (!validId(signer) || !version || !label) throw Error("无效的 APK 元数据");
      return {...parts[i], signer, version, label};
    };
    const info: Manifest = {schema:1,site,app:parse(0),test:parse(1)};
    const data = JSON.stringify(info);
    const id = digest(data);
    const signature = sign(null,Buffer.from(data),key()).toString("base64");
    fs.writeFileSync(path.join(tmp,"manifest.json"), JSON.stringify({data,signature}), {mode:0o600});
    const target = path.join(root,id);
    if (!fs.existsSync(target)) fs.renameSync(tmp,target);
    return release(id);
  } finally {
    fs.rmSync(tmp, {force:true,recursive:true});
  }
}

export function agentFile() {
  const dir = path.join(runtimeDir(),"agent");
  const {name,sha256} = JSON.parse(fs.readFileSync(path.join(dir,"current.json"),"utf8"));
  if (typeof name !== "string" || !/^S50-Agent-[a-zA-Z0-9-]+\.zip$/.test(name) || !validId(sha256))
    throw Error("Agent 版本记录无效");
  const file = path.join(dir,name);
  const size = fs.statSync(file).size;
  return {name,sha256,file,size};
}
