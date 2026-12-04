import type { Metadata } from "next";
import type { ReactNode } from "react";
import Link from "next/link";
import { Button } from "@/components/ui/button";
import { cloudMode } from "@/lib/cloud-mode";

export const metadata: Metadata = { title: "使用指南 · 秒控测试平台" };

const sections = {
  setup: "启动与联机",
  dataset: "数据集与预置",
  input: "语音与文字模式",
  run: "开测与任务控制",
  results: "结果与指标",
  troubleshooting: "常见问题",
} as const;

function GuideSection({ id, children }: { id: keyof typeof sections; children: ReactNode }) {
  return (
    <section id={id} aria-labelledby={`${id}-title`} className="scroll-mt-6 space-y-4">
      <h2 id={`${id}-title`} className="font-display text-xl font-semibold tracking-tight">{sections[id]}</h2>
      {children}
    </section>
  );
}

function PageLink({ href, children }: { href: string; children: ReactNode }) {
  return <Link href={href} className="font-medium text-primary underline-offset-4 hover:underline">{children}</Link>;
}

export default function GuidePage() {
  const cloud = cloudMode();
  return (
    <div className="mx-auto max-w-6xl animate-rise space-y-8">
      <header className="space-y-3">
        <h1 className="font-display text-3xl font-semibold tracking-tight">使用指南</h1>
        <p className="text-sm text-muted-foreground">连接 S50，选择输入方式，执行评测并回看证据。</p>
        <div className="flex flex-wrap gap-2">
          <Button asChild><Link href="/env">环境检查</Link></Button>
          <Button asChild variant="outline"><Link href="/run">开始测试</Link></Button>
        </div>
      </header>

      <div className="grid items-start gap-8 xl:grid-cols-[minmax(0,1fr)_11rem]">
        <nav aria-label="本页目录" className="row-start-1 rounded-lg border bg-card p-4 xl:sticky xl:top-6 xl:col-start-2">
          <p className="text-sm font-semibold">本页目录</p>
          <ul className="mt-2 flex flex-wrap gap-x-4 gap-y-2 text-sm text-muted-foreground xl:flex-col xl:gap-2">
            {Object.entries(sections).map(([id, label]) => (
              <li key={id}><a href={`#${id}`} className="underline-offset-4 hover:text-primary hover:underline">{label}</a></li>
            ))}
          </ul>
        </nav>

        <div className="min-w-0 space-y-8 text-sm leading-relaxed xl:col-start-1 xl:row-start-1">
          <GuideSection id="setup">
            <ol className="list-decimal space-y-4 rounded-lg border bg-card py-4 pl-9 pr-4 marker:font-semibold marker:text-primary sm:pr-6">
              {cloud ? <li>
                <h3 className="font-semibold">启动现场执行端</h3>
                <p>在「<PageLink href="/agents">中转设备管理</PageLink>」为每台笔记本添加设备并生成令牌。在与 S50 同一局域网的 Windows 笔记本配置 <code>configs/device.yaml</code>，再双击项目根目录的 <code>start-agent.cmd</code>。</p>
                <p>首次启动填写云端 WebSocket 地址（例如 <code>ws://服务器IP:8780</code>）、设备 ID 和令牌。在「中转设备管理」查看该笔记本是否在线以及 S50 连接状态。</p>
              </li> : <><li>
                <h3 className="font-semibold">启动 Windows 控制台</h3>
                <p>在项目根目录双击 <code>start.cmd</code>，或在终端运行 <code>.\start.cmd</code>。启动后访问 <code>http://127.0.0.1:59372</code>。</p>
                <p className="text-muted-foreground">脚本优先使用项目的 <code>.venv</code>，缺少前端依赖时执行 <code>npm ci</code>。再次运行会重启同一项目的旧服务，建议在测试结束后重启。</p>
                <p className="text-muted-foreground">首次在电脑上使用时，准备 Node.js、Python、ADB 和 FFmpeg。带声录屏使用 scrcpy，读取 Excel 需要 Python 的 <code>openpyxl</code>。</p>
              </li>
              <li>
                <h3 className="font-semibold">连接 S50</h3>
                <p>让电脑和 S50 接入同一局域网，在 S50 开启无线 ADB，并在弹出授权提示时允许调试。</p>
                <p>在「系统配置 → 设备与评测 → S50 设备连接」填写设备 IP 和 ADB 端口。填写设备序列号时会优先使用它。保存后运行「环境检查」，确认设备可连接，FFmpeg 和所选录屏工具可用。</p>
                <p><PageLink href="/system-config">打开系统配置</PageLink></p>
              </li></>}
              <li>
                <h3 className="font-semibold">配置大模型判分</h3>
                <p>在「系统配置 → 模型配置」选中 <code>vl_eval</code>，填写支持图片输入的模型 ID、OpenAI 兼容 API 基础地址，以及该地址对应的 API Key，点击保存。「开始测试」默认勾选「开启模型评判秒控结果」。</p>
              </li>
            </ol>
          </GuideSection>

          <GuideSection id="dataset">
            <div className="space-y-3 rounded-lg border bg-card p-4 sm:p-5">
              <p>在「数据集」上传 Excel 或 CSV，并选用本次评测集。重点检查用例 ID、文本语料和预期结果。同一用例 ID 的多行按顺序执行，每行填写对应语料和预期。</p>
              <p>预置条件写每步的具体命令。可由 ADB 直接执行的预置会按规则处理。{cloud ? "需界面回放的预置使用现场 CLI 校准。" : "对需要界面回放的预置，在「预置校准」先点「查看覆盖情况」，按提示补做校准。"}启用覆盖检查时，预置未就绪的用例会被跳过。</p>
              <div className="flex flex-wrap gap-x-4 gap-y-1">
                <PageLink href="/datasets">打开数据集</PageLink>
                {cloud ? null : <PageLink href="/datasets/calibrate">查看预置校准</PageLink>}
              </div>
            </div>
          </GuideSection>

          <GuideSection id="input">
            <div className="grid gap-4 md:grid-cols-2">
              <article className="space-y-3 rounded-lg border bg-card p-4 sm:p-5">
                <h3 className="text-base font-semibold">语音外放</h3>
                <p>验证从笔记本播报、S50 收音与语音识别到设备操控的完整流程。开测时关闭「使用 S50 文字接口（ADB）」。</p>
                <ul className="list-disc space-y-2 pl-4">
                  <li>把笔记本扬声器朝向 S50 麦克风。开启用例前唤醒时，先上传真实唤醒录音。</li>
                  <li>语音库有可用音色后即可开测。在「预合成语音」可批量生成正式语料，也可补齐缺失的 WAV。</li>
                  <li>保持「运行时优先用语音库」开启时，优先复用同一音色的 WAV，缺失条目在该用例录屏前合成。</li>
                </ul>
                <div className="flex flex-wrap gap-x-4 gap-y-1">
                  <PageLink href="/wake-audio">上传唤醒录音</PageLink>
                  <PageLink href="/datasets/tts">打开预合成语音</PageLink>
                </div>
              </article>
              <article className="space-y-3 rounded-lg border bg-card p-4 sm:p-5">
                <h3 className="text-base font-semibold">ADB 文字指令</h3>
                <p>在「开始测试」勾选「使用 S50 文字接口（ADB）」。适合 S50 收音暂不可用，或单独验证文本到设备操控的场景。</p>
                <ul className="list-disc space-y-2 pl-4">
                  <li>每轮通过 S50 的 ADB 广播接口提交一条语料，跳过唤醒、TTS 合成、外放及 ASR。</li>
                  <li>录屏、抽帧和 GUI 判分照常执行，可按需开启文字指令时延和设备回复音质评估。</li>
                </ul>
                <p><PageLink href="/run">打开开始测试</PageLink></p>
              </article>
            </div>
          </GuideSection>

          <GuideSection id="run">
            <div className="space-y-4 rounded-lg border bg-card p-4 sm:p-5">
              <p>在「开始测试」选好数据集和输入方式。填写用例编号可跑单条，留空则跑整份数据集。首次联调可先跑单条，也可用「打开演示任务」预览已有结果。</p>
              <p>「开启模型评判秒控结果」默认勾选，使用系统配置中的 <code>vl_eval</code> 评判。取消勾选后，有截图且预期结果非空即判 GUI 通过。「TTS MOS」默认关闭，可按本次测试勾选。</p>
              <p>用例表里的「等待时间」优先于页面的默认等待时间。遇到支持的 App 开屏广告时，可尝试启用「打开 App 后尝试点击开屏广告的『跳过』」。</p>
              <dl className="grid gap-3 border-t pt-4 sm:grid-cols-3">
                <div><dt className="font-semibold">暂停</dt><dd className="text-muted-foreground">当前设备用例收尾后生效，已提交的评判继续完成。</dd></div>
                <div><dt className="font-semibold">继续</dt><dd className="text-muted-foreground">从下一条待执行用例继续。</dd></div>
                <div><dt className="font-semibold">停止</dt><dd className="text-muted-foreground">结束任务进程，保留已完成用例的结果。</dd></div>
              </dl>
              <p>在「开始测试」的当前任务区或「任务管理」的详情页操作。<PageLink href="/runs">打开任务管理</PageLink></p>
            </div>
          </GuideSection>

          <GuideSection id="results">
            <div className="space-y-4 rounded-lg border bg-card p-4 sm:p-5">
              <p>在「任务管理」打开任务，再进入用例详情查看录屏、抽帧和判分理由。任务结束后可重跑单条用例，也可重跑原任务内全部非成功用例，包括失败、错误、跳过、已停止和未执行的用例。重跑结果会覆盖对应的旧结果。</p>
              <dl className="divide-y border-y">
                <div className="grid gap-1 py-3 sm:grid-cols-[8.5rem_1fr]"><dt className="font-semibold">GUI 成功率</dt><dd>按预期结果评判界面证据。音量、亮度和静音先看截图，截图不足时参考当前轮次的 ADB 前后读数。</dd></div>
                <div className="grid gap-1 py-3 sm:grid-cols-[8.5rem_1fr]"><dt className="font-semibold">ASR 准确率</dt><dd>在语音模式下，将 S50 显示的识别结果与正式语料对比。</dd></div>
                <div className="grid gap-1 py-3 sm:grid-cols-[8.5rem_1fr]"><dt className="font-semibold">时延</dt><dd>语音播放结束或 ADB 广播返回后，立即读取 S50 系统时间作为起点。终点取 SecPerf 记录的目标动作开始时间。用例详情和导出表逐句展示实测快慢路径。</dd></div>
                <div className="grid gap-1 py-3 sm:grid-cols-[8.5rem_1fr]"><dt className="font-semibold">MOS</dt><dd>评估设备回复音质。音频可从 scrcpy 录屏或电脑麦克风获得；无有效回复时可显示 N/A。</dd></div>
              </dl>
              <p className="break-words text-muted-foreground">任务日志默认在 <code>artifacts/web/jobs/</code>，用例录屏、时间线和评判内容在各用例的输出目录。清理任务媒体可释放磁盘空间并保留文字评判结果。</p>
            </div>
          </GuideSection>

          <GuideSection id="troubleshooting">
            <div className="divide-y rounded-lg border bg-card">
              <details className="px-4 py-3 sm:px-5">
                <summary className="cursor-pointer font-semibold">环境检查中 S50 连接超时</summary>
                <p className="mt-2 text-muted-foreground">核对两端网络、S50 的无线 ADB 地址和授权状态。若设置了设备序列号，先确认它指向当前设备，再重新运行环境检查。</p>
              </details>
              <details className="px-4 py-3 sm:px-5">
                <summary className="cursor-pointer font-semibold">「开始测试」按钮不可用</summary>
                <p className="mt-2 text-muted-foreground">检查是否已有测试或校准在运行。语音模式还需要至少一个已入库的音色。可去「预合成语音」生成音频，或切换到 ADB 文字模式。</p>
              </details>
              <details className="px-4 py-3 sm:px-5">
                <summary className="cursor-pointer font-semibold">模型请求失败</summary>
                <p className="mt-2 text-muted-foreground">检查 <code>vl_eval</code> 中的 API 地址、模型 ID 和密钥。地址填写基础地址，例如以 <code>/v1</code> 结尾；具体格式以网关提供的信息为准。</p>
              </details>
              <details className="px-4 py-3 sm:px-5">
                <summary className="cursor-pointer font-semibold">录屏没有设备内录声</summary>
                <p className="mt-2 text-muted-foreground">确认「录屏与抽帧」选用 <code>scrcpy</code>，可执行文件路径和音频编码配置可用。需要替代音源时，在「音质 MOS」选择主机麦克风。</p>
              </details>
            </div>
          </GuideSection>
        </div>
      </div>
    </div>
  );
}
