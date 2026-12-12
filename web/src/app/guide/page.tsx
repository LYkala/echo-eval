import type { Metadata } from "next";
import type { ReactNode } from "react";
import Link from "next/link";
import { ArrowUpRight, AudioLines, BookOpen, ChartNoAxesCombined, CircleHelp, Database, List, ListTodo, Mic, Play, Plug, Terminal } from "lucide-react";
import { PageHeading } from "@/components/page-heading";
import { Button } from "@/components/ui/button";

export const metadata: Metadata = { title: "使用指南 · 秒控测试平台" };

const sections = {
  setup: { label: "启动与联机", icon: Plug },
  dataset: { label: "数据集与预置", icon: Database },
  input: { label: "语音与文字输入", icon: AudioLines },
  run: { label: "运行批量测试", icon: Play },
  exploration: { label: "探索式评测", icon: ListTodo },
  results: { label: "批量结果与指标", icon: ChartNoAxesCombined },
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
  return (
    <div className="mx-auto max-w-6xl animate-rise space-y-6">
      <PageHeading
        icon={BookOpen}
        title="使用指南"
        description="用数据集批量测试已知用例，或让模型根据 S50 截图发现并验证可见操作。"
        actions={(
          <>
            <Button asChild variant="outline"><Link href="/agent-task"><ListTodo className="size-4" aria-hidden="true" />探索式评测</Link></Button>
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
              <li className="space-y-1 pb-4 pl-1.5">
                <h3 className="font-semibold">启动 Windows 控制台</h3>
                <p>在项目根目录双击 <code>start.cmd</code>，或在终端运行 <code>.\start.cmd</code>。启动后访问 <code>http://127.0.0.1:59371</code>。</p>
                <p className="text-muted-foreground">首次使用需准备 Node.js、Python、ADB 和 FFmpeg。读取 Excel 需要 <code>openpyxl</code>，设备内录声使用 scrcpy。再次运行脚本会重启同一项目正在运行的服务。</p>
              </li>
              <li className="space-y-1 py-4 pl-1.5">
                <h3 className="font-semibold">连接 S50</h3>
                <p>让电脑和 S50 接入同一局域网，在 S50 开启无线 ADB，并在弹出授权提示时允许调试。</p>
                <p>在「系统配置 → 设备与评测 → S50 设备连接」填写设备 IP 和 ADB 端口。填写设备序列号时会优先使用它。需要验证联机和依赖时，到「环境检查」点击「开始检查」。</p>
                <div className="flex flex-wrap gap-x-4 gap-y-1">
                  <PageLink href="/system-config">打开系统配置</PageLink>
                  <PageLink href="/env">打开环境检查</PageLink>
                </div>
              </li>
              <li className="space-y-1 pt-4 pl-1.5">
                <h3 className="font-semibold">配置视觉模型</h3>
                <p>在「系统配置 → 模型配置」选中 <code>vl_eval</code>，填写支持图片输入的模型 ID、API 基础地址和对应密钥。探索式评测和批量测试的模型评判都使用这项配置。</p>
              </li>
            </ol>
          </GuideSection>

          <GuideSection id="dataset">
            <div className="space-y-3">
              <p>在「数据集」上传 Excel 或 CSV，并选用本次评测集。同一用例 ID 的多行按顺序执行，每行填写对应的文本语料、预期结果和用例分类。</p>
              <p>预置条件每行填写一条具体命令。音量、亮度、静音、回桌面等系统预置可由 ADB 执行。启用预置覆盖检查时，未就绪的用例可能被跳过。</p>
              <div className="flex flex-wrap gap-x-4 gap-y-1">
                <PageLink href="/datasets">打开数据集</PageLink>
              </div>
            </div>
          </GuideSection>

          <GuideSection id="input">
            <div className="grid gap-4 md:grid-cols-2">
              <article className="min-w-0 space-y-3 rounded-xl border bg-secondary/25 p-4">
                <h3 className="flex items-center gap-2 text-base font-semibold"><Mic className="size-4 text-primary" aria-hidden="true" />语音外放</h3>
                <p>验证从笔记本播报、S50 收音与语音识别到设备操控的完整流程。开测时关闭「使用 S50 文字接口（ADB）」。</p>
                <ul className="list-disc space-y-2 pl-4">
                  <li>把笔记本扬声器朝向 S50 麦克风。启用用例前唤醒时，先上传真实录音，运行时每次随机选用一条。</li>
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
                  <li>录屏、抽帧和 GUI 评判仍可运行。按需勾选文字指令时延和设备回复音质评估。</li>
                </ul>
                <p><PageLink href="/run">打开开始测试</PageLink></p>
              </article>
            </div>
          </GuideSection>

          <GuideSection id="run">
            <div className="space-y-4">
              <p>在「开始测试」选好数据集和输入方式。填写用例编号可执行单条，留空则执行整份数据集。「打开演示任务」可以预览结果页。</p>
              <p>「开启模型评判秒控结果」默认勾选。取消勾选后，有截图且预期结果非空即判 GUI 通过。「TTS MOS」默认关闭，「每条用例结束后将音量设为 0」默认勾选，可按需调整。</p>
              <p>用例表中的「等待时间」优先于页面的「句间等待默认」。开启时延统计后，可另外调整「指令执行等待窗口」，工程默认值为 8 秒。需要跳过支持的 App 开屏广告时，可勾选「打开 App 后尝试点击开屏广告的『跳过』」。</p>
              <dl className="grid gap-3 sm:grid-cols-3 [&>div]:space-y-1 [&>div]:rounded-xl [&>div]:border [&>div]:bg-secondary/25 [&>div]:p-3">
                <div><dt className="font-semibold">暂停</dt><dd className="text-muted-foreground">当前设备用例收尾后生效，已提交的评判继续完成。</dd></div>
                <div><dt className="font-semibold">继续</dt><dd className="text-muted-foreground">从下一条待执行用例继续。</dd></div>
                <div><dt className="font-semibold">停止</dt><dd className="text-muted-foreground">结束任务进程，保留已完成用例的结果。</dd></div>
              </dl>
              <p>在「开始测试」的当前任务区或「任务管理」的详情页操作。已结束的任务在「任务管理」查看。批量测试、重跑和探索式评测共用 S50，同一时间运行一项。</p>
              <p><PageLink href="/runs">打开任务管理</PageLink></p>
            </div>
          </GuideSection>

          <GuideSection id="exploration">
            <ol className="list-decimal space-y-3 pl-6 marker:font-bold marker:text-primary">
              <li className="pl-1.5"><strong>选择范围和输入方式。</strong>选择 S50 首页、S50 设置、芒果TV或网易云音乐。勾选「使用 S50 文字接口（ADB）」时直接下发语料，取消勾选后使用系统配置中的音色实时合成并外放。启用唤醒时，先到「唤醒语音管理」上传录音，每条命令前会播放一条录音。</li>
              <li className="pl-1.5"><strong>填写任务目标。</strong>此项可以留空，模型会探索范围内的可见操作。填写后，模型会优先尝试能完成目标的操作，必要时滑动或切换页面。例如「寻找并点击艺术字」，可要求跳过与普通文字内容重复的艺术字。</li>
              <li className="pl-1.5"><strong>观察执行。</strong>点击「开始执行」。模型从截图发现可操作的目标，为每个动作生成一句语料。每句下发一次，最多验证两次。</li>
              <li className="pl-1.5"><strong>复核结果。</strong>执行记录显示语料、截图、耗时和验证依据，可筛选成功或失败。每条已执行并可复核的语料可人工标记成功、失败或恢复自动判定。人工标记优先用于筛选与统计，原始模型证据仍可查看。</li>
            </ol>
            <p className="mt-4">芒果TV可评测一句话倍速和搜索，网易云音乐可评测一句话收藏和搜索。搜索判定会核对关键词对应的结果或明确的无结果提示。</p>
            <p className="mt-3">点击「停止任务」可以结束本次探索。已结束任务的执行记录和标记可在「历史任务」中查看。</p>
            <div className="mt-3 flex flex-wrap gap-x-4 gap-y-1">
              <PageLink href="/agent-task">打开探索式评测</PageLink>
              <PageLink href="/agent-task/history">查看历史任务</PageLink>
            </div>
          </GuideSection>

          <GuideSection id="results">
            <div className="space-y-4">
              <p>在「任务管理」打开任务。用例列表支持按 ID 或名称搜索，并按结果及语料或实测路径筛选。进入用例详情可查看逐句时间线、录屏、抽帧和判分理由。</p>
              <p>任务结束后，可重跑单条、失败、错误、未执行或全部非成功用例。重跑会更新对应的用例结果和执行起止时间，并清除这些用例的人工标记。可在用例行或用例详情中手工标记通过、失败或恢复自动判定。结果筛选、统计和导出优先使用手工标记。</p>
              <p>点击「导出结果」可按原评测集格式下载表格，包含执行结果、评判摘要、语料时延和实际执行类型。</p>
              <dl className="divide-y rounded-xl border bg-secondary/25 [&>div]:grid [&>div]:gap-1 [&>div]:px-3 [&>div]:py-3 sm:[&>div]:grid-cols-[6.75rem_minmax(0,1fr)]">
                <div><dt className="font-semibold text-primary">GUI 成功率</dt><dd>任务列表显示整体用例成功率、整体语料成功率，以及按用例分类统计的快、中、慢路径语料成功率。评判音量、亮度或静音时先看截图，证据不足时参考相应轮次的 ADB 前后读数。</dd></div>
                <div><dt className="font-semibold text-primary">ASR 准确率</dt><dd>在语音模式下，将 S50 显示的识别结果与正式语料对比。</dd></div>
                <div><dt className="font-semibold text-primary">时延</dt><dd>秒控语音记录 ASR 尾字、端侧操控和端到端操控时延。ADB 文字记录从开始意图处理（SecPerf INTENT START）到目标 API 返回的端侧操控时延。看板按实测快、中、慢路径汇总操控时延。</dd></div>
                <div><dt className="font-semibold text-primary">MOS</dt><dd>评估设备回复音质。音频可从 scrcpy 录屏或电脑麦克风获得；无有效回复时可显示 N/A。</dd></div>
              </dl>
              <ul className="list-disc space-y-1.5 pl-4 text-muted-foreground">
                <li>在「系统配置 → 设备与评测 → 录屏与抽帧」调整「送模画面变化阈值（%）」，可减少提交给 GUI 评判模型的重复画面。</li>
                <li>任务列表按 GB 显示录屏、抽帧和音频占用。「清理媒体」可释放空间并保留文字评判结果。</li>
              </ul>
            </div>
          </GuideSection>

          <GuideSection id="troubleshooting">
            <div className="divide-y rounded-xl border bg-secondary/20 [&>details]:p-3 [&_summary]:text-foreground [&_summary]:marker:text-primary [&_summary]:hover:text-primary">
              <details>
                <summary className="cursor-pointer font-semibold">环境检查中 S50 连接超时</summary>
                <p className="mt-2 text-muted-foreground">核对两端网络、S50 的无线 ADB 地址和授权状态。若设置了设备序列号，先确认它指向当前设备，再重新运行环境检查。</p>
              </details>
              <details>
                <summary className="cursor-pointer font-semibold">「开始测试」按钮不可用</summary>
                <p className="mt-2 text-muted-foreground">检查是否已选用数据集、S50 是否正被其他任务占用。语音模式还需要选用已入库的音色。</p>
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
