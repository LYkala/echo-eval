import type { Metadata } from "next";
import type { ReactNode } from "react";
import Link from "next/link";
import { ArrowUpRight, AudioLines, BookOpen, ChartNoAxesCombined, CircleHelp, Database, List, Mic, Play, Plug, Terminal } from "lucide-react";
import { PageHeading } from "@/components/page-heading";
import { Button } from "@/components/ui/button";
import { cloudMode } from "@/lib/cloud-mode";

export const metadata: Metadata = { title: "使用指南 · 秒控测试平台" };

const sections = {
  setup: { label: "启动与联机", icon: Plug },
  dataset: { label: "数据集与预置", icon: Database },
  input: { label: "语音与文字模式", icon: AudioLines },
  run: { label: "开测与任务控制", icon: Play },
  results: { label: "结果与指标", icon: ChartNoAxesCombined },
  troubleshooting: { label: "常见问题", icon: CircleHelp },
} as const;

function GuideSection({ id, children }: { id: keyof typeof sections; children: ReactNode }) {
  const { label, icon: Icon } = sections[id];
  return (
    <section id={id} aria-labelledby={`${id}-title`} className="scroll-mt-24 rounded-2xl border bg-card shadow-sm">
      <div className="flex items-center gap-3 border-b px-4 py-3 sm:px-5 sm:py-4">
        <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-primary/10 text-primary" aria-hidden="true">
          <Icon className="size-4" strokeWidth={1.8} />
        </span>
        <h2 id={`${id}-title`} className="font-display text-lg font-bold tracking-tight">{label}</h2>
      </div>
      <div className="px-4 py-4 sm:p-5">{children}</div>
    </section>
  );
}

function PageLink({ href, children }: { href: string; children: ReactNode }) {
  return (
    <Link href={href} className="inline-flex items-center gap-1 font-semibold text-primary underline-offset-4 hover:underline">
      {children}<ArrowUpRight className="size-3.5" aria-hidden="true" />
    </Link>
  );
}

export default function GuidePage() {
  const cloud = cloudMode();
  return (
    <div className="mx-auto max-w-6xl animate-rise space-y-6">
      <PageHeading
        icon={BookOpen}
        title="使用指南"
        description="连接 S50，选择输入方式，执行评测并回看证据。"
        actions={(
          <>
            <Button asChild variant="outline"><Link href="/env"><Plug className="size-4" aria-hidden="true" />环境检查</Link></Button>
            <Button asChild><Link href="/run"><Play className="size-4" aria-hidden="true" />开始测试</Link></Button>
          </>
        )}
      />

      <div className="grid items-start gap-5 xl:grid-cols-[12rem_minmax(0,1fr)]">
        <nav aria-label="本页目录" className="rounded-2xl border bg-card p-3 shadow-sm xl:sticky xl:top-20">
          <p className="mb-2 flex items-center gap-2 px-2 text-sm font-semibold"><List className="size-4 text-primary" aria-hidden="true" />本页目录</p>
          <ul className="flex flex-wrap gap-1 text-sm text-muted-foreground xl:flex-col">
            {Object.entries(sections).map(([id, { label, icon: Icon }]) => (
              <li key={id}>
                <a href={`#${id}`} className="flex items-center gap-2 rounded-lg px-2.5 py-2 transition-colors hover:bg-accent hover:text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
                  <Icon className="size-3.5 shrink-0" aria-hidden="true" />{label}
                </a>
              </li>
            ))}
          </ul>
        </nav>

        <div className="min-w-0 space-y-5 text-sm leading-relaxed [&_code]:break-all [&_code]:rounded [&_code]:bg-muted [&_code]:px-1.5 [&_code]:py-0.5 [&_code]:text-xs [&_code]:text-foreground">
          <GuideSection id="setup">
            <ol className="list-decimal divide-y pl-6 marker:font-bold marker:text-primary">
              {cloud ? (
                <li className="space-y-1 pb-4 pl-1.5">
                  <h3 className="font-semibold">启动现场 Agent</h3>
                  <p>在「<PageLink href="/agents">设备管理</PageLink>」为每台 Windows 笔记本添加设备，复制设备 ID 和令牌。</p>
                  <p>让笔记本和 S50 接入同一局域网，在 S50 开启无线 ADB 并授权。在笔记本双击 <code>EchoEvalAgent.exe</code>，也可以在源码目录运行 <code>start-agent-gui.cmd</code>。</p>
                  <p>填写云端地址、设备 ID、令牌、S50 IP 和 ADB 端口后启动 Agent。公网 HTTPS 部署时将云端地址填为相应的 <code>wss://</code> 地址。在「设备管理」查看 Agent 在线与 S50 连接状态。</p>
                  <p>打开「<PageLink href="/env">环境检查</PageLink>」，选择在线设备后点击「开始检查」，查看该笔记本的 ADB、S50 和录屏工具检查结果。</p>
                </li>
              ) : (<>
              <li className="space-y-1 pb-4 pl-1.5">
                <h3 className="font-semibold">启动 Windows 控制台</h3>
                <p>在项目根目录双击 <code>start.cmd</code>，或在终端运行 <code>.\start.cmd</code>。启动后访问 <code>http://127.0.0.1:59372</code>。</p>
                <p className="text-muted-foreground">脚本默认启动生产构建。要启用开发模式，运行 <code>.\start.cmd --dev</code>。再次运行会重启同一项目的旧服务，建议在测试结束后重启。</p>
                <p className="text-muted-foreground">首次在电脑上使用时，准备 Node.js、Python、ADB 和 FFmpeg。带声录屏使用 scrcpy，读取 Excel 需要 Python 的 <code>openpyxl</code>。</p>
              </li>
              <li className="space-y-1 py-4 pl-1.5">
                <h3 className="font-semibold">连接 S50</h3>
                <p>让电脑和 S50 接入同一局域网，在 S50 开启无线 ADB，并在弹出授权提示时允许调试。</p>
                <p>在「系统配置 → 设备与评测 → S50 设备连接」填写设备 IP 和 ADB 端口。填写设备序列号时会优先使用它。保存后到「环境检查」点击「开始检查」，确认设备连接、FFmpeg 和所选录屏工具可用。</p>
                <p><PageLink href="/system-config">打开系统配置</PageLink></p>
              </li>
              </>)}
              <li className="space-y-1 pt-4 pl-1.5">
                <h3 className="font-semibold">配置大模型判分</h3>
                <p>在「系统配置 → 模型配置」选中 <code>vl_eval</code>，填写支持图片输入的模型 ID、OpenAI 兼容 API 基础地址，以及该地址对应的 API Key，点击保存。「开始测试」默认勾选「开启模型评判秒控结果」。</p>
              </li>
            </ol>
          </GuideSection>

          <GuideSection id="dataset">
            <div className="space-y-3">
              <p>在「数据集」上传 Excel 或 CSV，并选用本次评测集。重点检查用例 ID、文本语料和预期结果。同一用例 ID 的多行按顺序执行，每行填写对应语料和预期。</p>
              <p>预置条件写每步的具体命令。可由 ADB 直接执行的预置会按规则处理。{cloud ? "需要界面回放的预置在现场通过 CLI 校准。" : "对需要界面回放的预置，在「预置校准」先点「查看覆盖情况」，按提示补做校准。"}启用覆盖检查时，预置未就绪的用例会被跳过。</p>
              <div className="flex flex-wrap gap-x-4 gap-y-1">
                <PageLink href="/datasets">打开数据集</PageLink>
                {cloud ? null : <PageLink href="/datasets/calibrate">查看预置校准</PageLink>}
              </div>
            </div>
          </GuideSection>

          <GuideSection id="input">
            <div className="grid gap-4 md:grid-cols-2">
              <article className="min-w-0 space-y-3 rounded-xl border bg-secondary/25 p-4">
                <h3 className="flex items-center gap-2 text-base font-semibold"><Mic className="size-4 text-primary" aria-hidden="true" />语音外放</h3>
                <p>验证从笔记本播报、S50 收音与语音识别到设备操控的完整流程。开测时关闭「使用 S50 文字接口（ADB）」。</p>
                <ul className="list-disc space-y-2 pl-4">
                  <li>把笔记本扬声器朝向 S50 麦克风。开启用例前唤醒时，优先随机播放一条已上传的真实录音。无可用录音时，用 TTS 播放「开始测试」中的唤醒词。</li>
                  <li>语音库有可用音色后即可开测。在「预合成语音」可批量生成正式语料，也可补齐缺失的 WAV。</li>
                  <li>保持「运行时优先用语音库」开启时，优先复用同一音色的 WAV，缺失条目在该用例录屏前合成。</li>
                </ul>
                <div className="flex flex-wrap gap-x-4 gap-y-1">
                  <PageLink href="/wake-audio">上传唤醒录音</PageLink>
                  <PageLink href="/datasets/tts">打开预合成语音</PageLink>
                </div>
              </article>
              <article className="min-w-0 space-y-3 rounded-xl border bg-secondary/25 p-4">
                <h3 className="flex items-center gap-2 text-base font-semibold"><Terminal className="size-4 text-primary" aria-hidden="true" />ADB 文字指令</h3>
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
            <div className="space-y-4">
              <p>在「开始测试」选好数据集和输入方式。填写用例编号可跑单条，留空则跑整份数据集。首次联调可先跑单条，也可用「打开演示任务」预览已有结果。</p>
              <p>「开启模型评判秒控结果」默认勾选，使用系统配置中的 <code>vl_eval</code> 评判。取消勾选后，有截图且预期结果非空即判 GUI 通过。「TTS MOS」默认关闭，可按本次测试勾选。</p>
              <p>用例表里的「等待时间」优先于页面的默认等待时间。遇到支持的 App 开屏广告时，可尝试启用「打开 App 后尝试点击开屏广告的『跳过』」。</p>
              <dl className="grid gap-3 sm:grid-cols-3 [&>div]:space-y-1 [&>div]:rounded-xl [&>div]:border [&>div]:bg-secondary/25 [&>div]:p-3">
                <div><dt className="font-semibold">暂停</dt><dd className="text-muted-foreground">当前设备用例收尾后生效，已提交的评判继续完成。</dd></div>
                <div><dt className="font-semibold">继续</dt><dd className="text-muted-foreground">从下一条待执行用例继续。</dd></div>
                <div><dt className="font-semibold">停止</dt><dd className="text-muted-foreground">结束任务进程，保留已完成用例的结果。</dd></div>
              </dl>
              <p>在「开始测试」的当前任务区或「任务管理」的详情页操作。<PageLink href="/runs">打开任务管理</PageLink></p>
            </div>
          </GuideSection>

          <GuideSection id="results">
            <div className="space-y-4">
              <p>在「任务管理」打开任务，再进入用例详情查看录屏、抽帧和判分理由。任务结束后可重跑单条用例，也可选择「重跑失败用例」「重跑错误用例」或「重跑全部非成功用例」。批量重跑按任务范围选取用例，重跑结果会覆盖对应的旧结果。</p>
              <p>任务结束后，可在用例行或用例详情中手工标记通过或失败，也可恢复自动判定。手工标记用于任务详情筛选、统计和导出。</p>
              <dl className="divide-y rounded-xl border bg-secondary/25 [&>div]:grid [&>div]:gap-1 [&>div]:px-3 [&>div]:py-3 sm:[&>div]:grid-cols-[6.75rem_minmax(0,1fr)]">
                <div><dt className="font-semibold text-primary">GUI 成功率</dt><dd>按预期结果评判界面证据。音量、亮度和静音先看截图，截图不足时参考当前轮次的 ADB 前后读数。</dd></div>
                <div><dt className="font-semibold text-primary">ASR 准确率</dt><dd>在语音模式下，将 S50 显示的识别结果与正式语料对比。</dd></div>
                <div><dt className="font-semibold text-primary">时延</dt><dd>文字模式在调用接口前读取 S50 系统时间作为起点。语音模式在播放结束后立即读取。终点取 SecPerf 记录的目标动作开始时间。用例详情和导出表逐句展示实测快慢路径。</dd></div>
                <div><dt className="font-semibold text-primary">MOS</dt><dd>评估设备回复音质。音频可从 scrcpy 录屏或电脑麦克风获得；无有效回复时可显示 N/A。</dd></div>
              </dl>
              <p className="break-words text-muted-foreground">任务日志默认在 <code>artifacts/web/jobs/</code>，用例录屏、时间线和评判内容在各用例的输出目录。清理任务媒体可释放磁盘空间并保留文字评判结果。</p>
            </div>
          </GuideSection>

          <GuideSection id="troubleshooting">
            <div className="divide-y rounded-xl border bg-secondary/20 [&>details]:p-3 [&_summary]:text-foreground [&_summary]:marker:text-primary [&_summary]:hover:text-primary">
              <details>
                <summary className="cursor-pointer font-semibold">环境检查中 S50 连接超时</summary>
                <p className="mt-2 text-muted-foreground">{cloud ? "先在设备管理确认 Agent 在线，再从笔记本核对 S50 的无线 ADB 地址和授权状态。" : "核对两端网络、S50 的无线 ADB 地址和授权状态。若设置了设备序列号，先确认它指向当前设备，再重新运行环境检查。"}</p>
              </details>
              <details>
                <summary className="cursor-pointer font-semibold">「开始测试」按钮不可用</summary>
                <p className="mt-2 text-muted-foreground">检查是否已有测试或校准在运行。语音模式还需要至少一个已入库的音色。可去「预合成语音」生成音频，或切换到 ADB 文字模式。</p>
              </details>
              <details>
                <summary className="cursor-pointer font-semibold">模型请求失败</summary>
                <p className="mt-2 text-muted-foreground">检查 <code>vl_eval</code> 中的 API 地址、模型 ID 和密钥。地址填写基础地址，例如以 <code>/v1</code> 结尾；具体格式以网关提供的信息为准。</p>
              </details>
              <details>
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
