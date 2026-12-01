# 端到端时延（P2）与 TTS MOS（P3）

与 GUI 成功率、ASR 准确率**并行**，互不影响。

## 现场 vs pull 后

| 阶段 | 做什么 |
|------|--------|
| **现场** | 唤醒/用例播报（默认 edge-tts）→ **短 ASR 采图** → **主机麦录 MOS** |
| **pull 后后台** | GUI VL、ASR VL、**离线时延**、MOS 打分 |

现场不再为时延做高频 screencap；时延从 `capture.mp4` 按 `play_end_offset_sec` 抽帧离线算。

ASR 默认 `capture_mode: offline`：录屏结束后按同样时间轴从 `capture.mp4` 抽帧，适合字幕一闪而过；`live`/`hybrid` 仍保留现场截屏路径。

## P2 端到端时延（离线）

**定义**：`play_end`（主机 TTS 播完）→ 画面**首变**（忽略底部识别条文字变化）。

笔记本播放函数返回后立即通过 `adb shell date +%s.%N` 读取 S50 系统时间。减去录制命令发出前以相同方式采集的参考时间，得到 `play_end_offset_sec`。录像定位仍以发起录制为参考，读数受 ADB 请求耗时和录像实际起始位置影响。

开启 S50 文字接口时，每条语料用 ADB 广播下发。广播返回后立即用 `adb shell date +%s.%N` 读取设备系统时间，作为 `latency_started_at`，换算为录屏偏移 `latency_start_offset_sec`。以广播前画面为基线，沿用录屏画面首变作为终点。如果起点后的第一帧已变化，结果记录为 0 秒。启用时延分析时，每条文字指令至少等待完整的观察窗口再下发下一条。

| 项 | 默认 |
|----|------|
| 输入 | `capture.mp4` + timeline `play_end_offset_sec` |
| 基线 | TTS 播放中段抽一帧（说完前 UI 尚未变） |
| 采帧 | 说完后约 10 fps，窗口 `latency.window_sec`（默认 8s） |
| 忽略区域 | 底部 `bottom_band_ratio`（默认 0.22） |
| 超时 | `status=no_action`（无操控） |
| 精度 | 报告到 **0.1s** |

产物：`latency_frames/`、`timeline.steps[].latency`、`latency_summary.json`、`report.md` 时延节。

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
