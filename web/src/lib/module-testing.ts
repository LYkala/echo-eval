import fs from "node:fs";
import path from "node:path";
import { createHash } from "node:crypto";
import { notifyAgentGateway } from "./agent-bridge";
import { beijingIsoTimestamp } from "./beijing-time";
import { writeDatasetMeta } from "./datasets";
import { createAndStartJob } from "./jobs";
import { moduleImage, readModuleFrame, readModuleScan, saveModuleScan, type ModuleElement, type ModuleFrame, type ModuleScan } from "./module-scan-store";
import { datasetsRoot, ensureDir } from "./paths";
import { runPythonModule } from "./python-settings";

const sensitiveAction = /续费|付费|购买|下单|支付|付款|充值|开通.{0,4}会员|发送|发布|分享给|关注|点赞|收藏|取消关注|取消收藏|删除|卸载|清空|恢复出厂|拨打|呼叫|接听|登录|注销|注册|退出账号|授予|授权|同意.{0,4}(?:协议|权限)|确认提交|保存更改|修改密码/;
const formats = new Set(["text", "icon", "art", "video"]);
const toolbarResource = /toolbar|appbar|actionbar|topbar|titlebar|statusbar|tablayout|navigationbar|(?:^|_)nav_(?:back|tab)|(?:^|_)btn_(?:back|search|cast)(?:_|$)/i;
const toolbarLabels = /^(?:返回(?:上一级)?|搜索(?:框|按钮|图标)?|投屏(?:按钮|图标)?|个人中心|设置(?:按钮|图标)?|消息(?:通知|按钮|图标)?|更多(?:按钮|图标)?)$/u;
const toolbarSections = /^(?:顶部(?:工具栏|功能栏|导航栏|导航|菜单|区域)|全局(?:导航(?:栏)?|页签)|应用工具栏|工具栏|状态栏)$/u;
const plain = (value: unknown, length: number) => typeof value === "string" ? value.replace(/[\u0000-\u001f\u007f]/g, " ")
  .replace(/\s+/gu, " ").trim().slice(0, length) : "";
const key = (value: string) => value.normalize("NFKC").replace(/[\s\p{P}]+/gu, "").toLowerCase() || value;
const speakable = (title: string) => title.normalize("NFKC").replace(/[^\p{L}\p{N}\p{M}]+/gu, " ")
  .replace(/(\p{Script=Han}) (?=\p{Script=Han})/gu, "$1").trim();
const spokenLimit = 16;

function videoSpeech(element: ModuleElement, elements: ModuleElement[], fullName: string) {
  const points = Array.from(fullName);
  if (points.length <= spokenLimit) return fullName;
  const fullKey = key(fullName);
  const titleParts = element.name.split(/[：:·—–|/／（(【]/u);
  const truncated = points.slice(0, spokenLimit).join("");
  const prefix = (/\p{Script=Latin}|\p{N}/u.test(points[spokenLimit]) ? truncated.replace(/[\p{Script=Latin}\p{N}]+$/u, "") : truncated).trim();
  const candidates = [speakable(element.spokenName ?? ""), speakable(titleParts[0]), prefix];
  return candidates.find((title) => {
    const aliasKey = key(title);
    return aliasKey.length >= 2 && Array.from(title).length <= spokenLimit && fullKey.includes(aliasKey) &&
      !elements.some((other) => other !== element && key(speakable(other.name)).includes(aliasKey));
  }) ?? fullName;
}

function includesPoint(box: number[], container: number[]) {
  const x = (box[0] + box[2]) / 2;
  const y = (box[1] + box[3]) / 2;
  return x >= container[0] && x <= container[2] && y >= container[1] && y <= container[3];
}

export function frameElements(raw: unknown[], frame: ModuleFrame, toolbarBounds?: unknown): ModuleElement[] {
  const elements: ModuleElement[] = [];
  const toolbars: number[][] = Array.isArray(toolbarBounds) ? toolbarBounds.filter((box): box is number[] =>
    Array.isArray(box) && box.length === 4 && box.every(Number.isFinite) &&
    box[0] >= 0 && box[1] >= 0 && box[0] < box[2] && box[1] < box[3] &&
    box[2] <= frame.width && box[3] <= frame.height * 0.4) : [];
  const toolbarNode = (node: ModuleFrame["nodes"][number]) => node.box[3] <= frame.height * 0.25 &&
    toolbarResource.test(node.resource.split("/").pop() || "");
  const exclude = [...toolbars, ...frame.nodes.filter(toolbarNode).map(({ box }) => box)];
  const inToolbar = (box: number[]) => exclude.some((toolbar) => includesPoint(box, toolbar));
  const topControl = (box: number[], labels: string[]) => box[3] <= frame.height * 0.12 &&
    labels.some((label) => toolbarLabels.test(label.trim()));
  for (const candidate of raw) {
    if (!candidate || typeof candidate !== "object") continue;
    const item = candidate as Partial<ModuleElement>;
    const name = plain(item.name, item.format === "video" ? 360 : 120);
    if (!name || !item.format || !formats.has(item.format) || !Array.isArray(item.bounds) || item.bounds.length !== 4 ||
        !item.bounds.every((value) => typeof value === "number" && Number.isFinite(value))) continue;
    const bounds = item.bounds.map((value, index) => Math.max(0, Math.min(Math.round(value), index % 2 ? frame.height : frame.width)));
    if (bounds[2] <= bounds[0] || bounds[3] <= bounds[1]) continue;
    const section = plain(item.section, 60);
    if (inToolbar(bounds) || toolbarSections.test(section) || (item.format !== "video" && topControl(bounds, [name]))) continue;
    const anchor = frame.nodes.find((node) => includesPoint(node.box, bounds) && node.labels.some((label) => key(label) === key(name)))
      ?.labels.find((label) => key(label) === key(name));
    const expected = plain(item.expected, 230);
    elements.push({ name, section, format: item.format, bounds, expected,
      ...(item.format === "video" ? { spokenName: plain(item.spokenName, 120) } : {}),
      imageText: Array.isArray(item.imageText) ? [...new Set(item.imageText.map((text) => plain(text, 120)).filter(Boolean))].slice(0, 16) : [],
      risk: item.risk !== false || sensitiveAction.test(`${name} ${expected}`) || !expected, frame: frame.index, anchor });
  }
  for (const node of frame.nodes) {
    if (!node.clickable || !node.labels.length || inToolbar(node.box) || topControl(node.box, node.labels) ||
        node.box[2] - node.box[0] > frame.width * 0.9 || node.box[3] - node.box[1] > frame.height * 0.6) continue;
    const label = node.labels.find((text) => !/^第[一二三四五六七八九十百两\d]+个$/u.test(text)) || node.labels[0];
    const name = plain(label, 120);
    if (!name || elements.some((item) => key(item.name) === key(name) || includesPoint(node.box, item.bounds))) continue;
    // A clickable, labelled Android node supplies a fallback when the model misses a text control.
    elements.push({ name, section: "", imageText: [], format: "text", bounds: node.box, expected: "",
      risk: sensitiveAction.test(name), frame: frame.index, anchor: label });
  }
  return elements;
}

export function mergeModuleElements(all: ModuleElement[], next: ModuleElement[]) {
  for (const element of next) {
    const matching = all.findIndex((current) => key(current.name) === key(element.name) &&
      (!current.section || !element.section || key(current.section) === key(element.section)));
    if (matching < 0) {
      all.push(element);
      continue;
    }
    const current = all[matching];
    const preferred = !current.expected && element.expected ? element : current;
    all[matching] = { ...preferred, section: preferred.section || element.section || current.section,
      spokenName: preferred.spokenName || element.spokenName || current.spokenName,
      risk: preferred.risk || (Boolean(current.expected && element.expected) && (current.risk || element.risk)),
      imageText: [...new Set([...current.imageText, ...element.imageText])].slice(0, 16) };
  }
}

const cell = (value: unknown) => {
  let text = String(value ?? "");
  if (/^[=+\-@\t\r]/.test(text)) text = `'${text}`;
  return `"${text.replaceAll('"', '""')}"`;
};

export function moduleDataset(scan: ModuleScan, frames: ModuleFrame[], elements: ModuleElement[]) {
  const rows = [["用例ID", "用例名称", "对象", "场景", "优先级", "用例分类", "预置条件", "文本语料", "预期结果", "模块定位", "截图编号", "图中文字"]];
  let count = 0;
  for (const element of elements) {
    if (element.risk) continue;
    const frame = frames[element.frame];
    const fullName = element.format === "video" ? speakable(element.name) : element.name.replace(/→/g, "向");
    if (!fullName) {
      element.risk = true;
      continue;
    }
    const duplicate = elements.some((item) => item !== element && key(speakable(item.name)) === key(speakable(element.name)));
    const title = element.format === "video" ? videoSpeech(element, elements, fullName) : fullName;
    const section = element.format === "video" ? speakable(element.section) : element.section.replace(/→/g, "向");
    const utterance = `点击${duplicate && section ? `${section}里的` : ""}${title}`;
    element.caseId = `MOD-${String(++count).padStart(3, "0")}`;
    element.utterance = utterance;
    if (element.format === "video") {
      element.expected = `开始播放《${element.name}》，可通过播放画面或目标应用的媒体会话确认片名。`;
    } else {
      element.expected ||= `进入与「${element.name}」对应的页面，或该控件显示与点击一致的可见状态变化。`;
    }
    rows.push([element.caseId, utterance, scan.app, scan.tab, "P2", element.format === "text" ? "中路径" : "慢路径",
      "", utterance, element.expected, JSON.stringify({ package: scan.packageName, tab: scan.tab,
        vertical: frame.vertical, row: frame.row, horizontal: frame.horizontal, anchor: element.anchor,
        target: element.name, section: element.section, format: element.format }),
      String(frame.index + 1), element.imageText.join("、")]);
  }
  return { count, content: "\ufeff" + rows.map((row) => row.map(cell).join(",")).join("\r\n") + "\r\n" };
}

export async function generateModuleRun(id: string) {
  const scan = readModuleScan(id);
  if (!scan || scan.status !== "recognizing") return;
  try {
    const elements: ModuleElement[] = [];
    const frames: ModuleFrame[] = [];
    for (let index = 0; index < scan.frameCount; index++) {
      const frame = readModuleFrame(id, index);
      const { status, data } = await runPythonModule("echo_eval.judge.module_elements", "模块元素识别", {
        args: [moduleImage(id, index)], body: { app: scan.app, tab: scan.tab, ...frame }, timeoutMs: 125_000,
      });
      const result = data as { elements?: unknown[]; toolbarBounds?: unknown; error?: string } | null;
      if (status !== 200 || !Array.isArray(result?.elements)) throw new Error(`第 ${index + 1} 屏：${result?.error ?? "模型未返回有效元素"}`);
      if (readModuleScan(id)?.status !== "recognizing") return;
      frames.push(frame);
      mergeModuleElements(elements, frameElements(result.elements, frame, result.toolbarBounds));
      scan.recognized = index + 1;
      scan.elements = elements;
      saveModuleScan(scan, 150_000);
    }
    const { count, content } = moduleDataset(scan, frames, elements);
    scan.executable = count;
    if (!count) throw new Error("已完成识别，但没有可自动执行且预期结果明确的元素");
    const folder = path.join(datasetsRoot(), id);
    ensureDir(folder);
    const filename = "dataset.csv";
    const storedPath = path.join(folder, filename);
    const bytes = Buffer.from(content, "utf8");
    fs.writeFileSync(storedPath, bytes, { flag: "wx" });
    writeDatasetMeta(folder, { id, name: `${scan.app}－${scan.tab}－模块评测.csv`, filename,
      storedPath, uploadedAt: beijingIsoTimestamp(), size: bytes.length, label: "sec-control", caseCount: count, moduleRealtime: true,
      sha256: createHash("sha256").update(bytes).digest("hex") });
    scan.datasetId = id;
    const job = createAndStartJob({ datasetId: id, agentId: scan.agentId, backend: "vl", moduleScanId: id,
      params: { use_text_interface: scan.textMode, wake_enabled: true, latency_enabled: true } });
    scan.jobId = job.id;
    scan.status = "started";
    saveModuleScan(scan);
    notifyAgentGateway("job");
  } catch (error) {
    if (readModuleScan(id)?.status !== "recognizing") return;
    scan.status = "error";
    scan.error = error instanceof Error ? error.message : "模块测试无法生成正常评测任务";
    saveModuleScan(scan);
  }
}
