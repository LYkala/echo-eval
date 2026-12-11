# 端到端时延（P2）与 TTS MOS（P3）

与 GUI 成功率、ASR 准确率**并行**，互不影响。

## 现场 vs pull 后

| 阶段 | 做什么 |
|------|--------|
| **现场** | 唤醒与下发语料、录屏、ASR 采图或录音。用例设备部分结束后读取一次 SecPerf。 |
| **后台** | GUI VL、ASR VL、MOS 打分 |

ASR 默认 `capture_mode: offline`：录屏结束后按同样时间轴从 `capture.mp4` 抽帧，适合字幕一闪而过；`live`/`hybrid` 仍保留现场截屏路径。

## P2 端到端时延（SecPerf）

文字模式在调用 ADB 文字接口前读取 S50 系统时间作为时延起点。语音模式在笔记本播完语料后立即读取。两种模式都通过 `adb shell date +%s.%N` 取时。终点取首个目标动作接口返回的 `ACTION END.epochMs`，在同一执行计划内按线程、序号和动作名配对。找不到对应的结束记录时，保留动作开始时间和实测路径，时延留空。

用例结束后读取 `files/secperf/secperf.log`。在语料时间窗口内，按归一化后的文本精确匹配 `ASR ENTRY`，再按 `trace` 查找目标动作。归一化处理空格、部分标点、大小写和全半角差异。日志缺少 `epochMs` 时使用带时区的 `ts`。

语音转写与语料的归一化文本不一致时，按时间窗口查找语音 `ASR ENTRY`。窗口从本句开始播放到观察窗口结束，下一句开始播放时提前截止。窗口内只有一个候选 `trace` 时，沿这个 `trace` 查找目标动作。出现多个候选时标记为关联不明确。按窗口关联的记录在用例详情显示「按时间窗口关联」和日志转写。

日志未提供 `trace` 时，用设备时间和语料长度核对唯一的 `INTENT START`。文字模式在 ADB 下发前后采样的区间内查找，并用接口返回时间计算后续观察窗口。语音模式在本句播放和观察区间内查找。快路径核对本地意图和执行计划，慢路径核对同一云会话的截图上传、任务下发与回传。云端解析的准备截图从目标动作中排除。时延按实际时间戳相减，任务时间、用例详情和导出以北京时间（UTC+08:00）展示。

有 `turn_` 或 `plan_is_` 目标动作的端侧直达标为快路径，有 `cloud_` 目标动作的语料标为慢路径。日志读取失败、无法唯一关联或未见目标动作时，保留相应状态。若动作早于采到的起点，保留原始差值并标记为「动作早于起点」。SecPerf 的用例汇总平均值只使用成功测量的样本。

开启时延后，语音和文字模式每句至少等待 `latency.window_sec`（默认 8 秒）。关闭时延后仍读取日志识别实测路径。GUI 判分继续使用录屏。

日志出现云端处理证据时，用例详情和探索式评测详情会逐句显示截图上传、业务报文、云侧回包和云控执行，批量结果导出也包含这四项。同一 `clientSessionId` 用于关联上传、`TaskAssignment` 和业务回包。报文的 `fileUUID` 与上传记录一致时标为带图发出，显式的 `fileUUID=-` 标为无图发出。云控状态使用可关联的 `cloud_*` 执行计划及其 `CONTROL END` 结果。

在「查看日志证据」中打开「查看原始日志」，可以核对这句语料关联的设备日志。历史记录仍可查看已保存的结构化证据。

任务列表和详情按 S50 实测执行路径汇总平均时延及样本句数。路径统计使用起点和终点均有效的样本，保留动作早于起点的负值。当前 S50 日志区分快路径和慢路径，中路径无样本时显示「—」。

旧任务按记录当时的口径展示，包含以 ADB 广播返回时刻为起点或以目标动作开始时间为终点的历史数据。证据保存在 `timeline.steps[].latency`、`latency_summary.json` 和 `report.md` 中。

## P3 TTS MOS

**背景**：系统 `adb screenrecord` **不录**音频。当前推荐 `capture.backend: scrcpy` 内录，MOS 从 `capture.mp4` 按 `play_end_offset_sec` 抽 wav；无音轨或 `mos.source: host_mic` 时仍可用主机麦。

| 项 | 默认 |
|----|------|
| 音源 | `mos.source: video`（只从 `capture.mp4` 抽；无音轨该句 N/A/error，不补录主机麦） |
| 窗口 | 说完后 5s |
| 非语音 | `ignore_non_speech: true` 时忽略疑似歌曲/视频床底，只评类语音段 |
| 无有效语音 | **N/A**（不记失败） |
| 评分 | 启发式流畅度 **1–5**（静音比、切分、削波等；非听感大模型） |

scrcpy（华为 Android 12 穿刺通过）：

```yaml
capture:
  backend: scrcpy
  scrcpy_audio_codec: aac
  scrcpy_audio_encoder: OMX.google.aac.encoder
mos:
  source: video
  ignore_non_speech: true
```

无声排查（ICPM 已放行后；**页面播歌 mp4 仍无声 = 内录未接到设备播放**）：

目标机为 **Android 12**：scrcpy 默认 `output` 即可，**不要**配置 / 传 `--audio-source=playback`（该源需 Android 13+，本环境不支持）。

1. `ffprobe -select_streams a -show_entries stream=codec_name -of csv=p=0 capture.mp4`  
   - 无输出 → 无音轨；有 `aac` 但播放仍静 → **静音轨**（OEM 音频路由 / 设备音量或静音被改，常见）  
2. 本机穿刺前先确认设备媒体音量非 0、未静音；设备上先播歌，再录 15s：

```bash
scrcpy --serial 192.168.43.244:5555 --no-window --no-playback --time-limit=15 \
  --record=D:/tmp/song.mp4 --audio-codec=aac --audio-encoder=OMX.google.aac.encoder \
  --require-audio
```

3. 临时 MOS：`mos.source: host_mic`（录主机麦听到的外放，不依赖内录）  
4. `where ffprobe`；确认 timeline `capture_backend=scrcpy`

Windows 主机麦（旧路径 / 降级）：

```yaml
mos:
  source: host_mic
  input_format: dshow
  input_device: audio=你的麦克风名称
```

产物：`mos_audio/step_XX.wav`、`mos/step_XX.json`、`mos_summary.json`。

录制/抽音失败时该句 MOS 记 N/A/error，不阻断整例 GUI 评判。

内录可能混入 App 内歌曲/视频声：`ignore_non_speech: true`（默认）用能量调制 + 过零率启发式标记 `media` 帧并排除出流畅度计算；过滤后有效语音过短则 N/A。这不是语义 ASR，极端混叠仍可能误判。
