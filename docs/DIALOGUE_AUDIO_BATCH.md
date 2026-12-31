# 无设备日志时，用成对 WAV 离线评测

先用一轮干净问句确认新设备能否测到首音，再加混噪轮。默认只读取本机清单和录音，不连接设备、云端或模型。设备端能否自动唤醒、连续提问、注册声纹，仍需在实际设备上验证。

## 1. 采集

每轮保留两份原始 WAV。示例用例为 `demo`，第一轮使用干净问句，第二轮使用混噪问句。

```text
D:\captures\run1\
  manifest.json
  demo\turn-1\question.wav
  demo\turn-1\microphone.wav
  demo\turn-2\question.wav
  demo\turn-2\microphone.wav
```

- `question.wav` 保存实际送往扬声器的问句文件，最长 32 秒。混噪时保存混音后的播放文件。不要用干声代替或事后重新编码。
- `microphone.wav` 保存同一轮现场收音，最长 300 秒，同时受单文件大小限制。录音应早于问句开始，包含完整问句和设备回复，建议回复后多录至少 1 秒。没听到回复也保留录音，建议至少观察 3 秒。不要拼接下一轮。
- 两份文件均为单声道 PCM16，采样率可分别为 16、24 或 48 kHz。单文件最多 24 MiB，单批最多 512 MiB。用本地普通目录，不经过符号链接或目录联接。

## 2. 写清单

`manifest.json` 使用 UTF-8 数组。下面第二轮的占位值必须替换为播放端记录的文件 SHA-256，语音起止值也应来自该轮真实标注。

```json
[
  {"case_id":"demo","turn":1,"played":true,"mixed":false,"interrupted":false},
  {"case_id":"demo","turn":2,"played":true,"mixed":true,"interrupted":false,
   "mixed_sha256":"替换为播放时记录的64位十六进制摘要",
   "speech_onset_ms":120,"speech_offset_ms":1840}
]
```

| 字段 | 填写规则 |
| --- | --- |
| `case_id`、`turn` | 用例 ID 以英文字母或数字开头，可含英文字母、数字、下划线和短横线，最多 64 个字符，避开 Windows 保留名。轮次为 1 至 999999 的整数。同一用例内不可重复。 |
| `played` | 只有确认问句完整播完才填 `true`。未播、播放中断或未确认填 `false`，该轮无需音频，不计入已播轮数。 |
| `interrupted` | 回复被打断、录音遭截断或完整性无法确认时填 `true`。仍会尝试测首音，禁止整段和片段音质候选。 |
| `mixed`、`mixed_sha256` | 混噪填 `true`，须提供播放时记录的实际 WAV 文件摘要。干净问句填 `false` 并省略摘要。 |
| `speech_onset_ms`、`speech_offset_ms` | 相对问句文件起点的人声起止毫秒，整数，含前置静音的时间偏移。混噪时必填，避免把尾部噪声当问句结束。干净问句可成对省略，由录音估算。 |

三个布尔字段每轮都要写，使用 JSON 的 `true` 或 `false`。文件摘要可在播放时用 PowerShell 的 `(Get-FileHash -Algorithm SHA256 -LiteralPath .\question.wav).Hash` 记录。事后单独计算归档文件摘要无法证明它就是当时的播放文件。

## 3. 运行和看结果

在新版 Windows Agent 解压目录或 Echo Eval 源码根目录用 PowerShell 运行。输出父目录应已存在，报告路径须在输入目录外且尚不存在。源码环境使用项目的 Python。

```powershell
$env:PYTHONPATH = (Resolve-Path .\src).Path
$python = if (Test-Path .\runtime\python.exe) { ".\runtime\python.exe" } else { "python" }
& $python -B -m echo_eval.judge.dialogue_audio_batch D:\captures\run1 D:\captures\report1
```

如已按[本机转写说明](DIALOGUE_TRANSCRIPTION.md)配置识别器，可在上述命令后加 `--transcribe`，只转写能独立切出的整段回复。此入口不调用评分模型。

打开 `report1\turns.html` 查看逐轮指标，也可读 `turns.csv`。首音是从问句人声结束到录音中首段可分离语音的估算延迟，无法仅凭录音确认说话人和回复内容。起音渐强的语音可能只能切出局部片段，此时仍保留空白首音。建议抽听原录音，特别是现场有人声或背景音时。

- `summary.json` 中 `recording.measured / recording.played` 表示首音覆盖，`recording.isolated` 表示整段音质候选数，`segment_mos.eligible` 单列可切出的局部片段数。
- 在报告的“平台健康”部分查看音频完整性、单轮指标覆盖和排查建议。采集异常、声学风险等提示可能重叠，不能直接相加作为失败轮数。
- 缺文件、坏音频、混噪摘要缺失或不符、标注无效会列在 `audio_import_issues`，同批其余轮继续。清单格式、目录边界或总量有误时停止导入。每批最多 5000 轮，清单不超过 2 MiB。
- `<用例序号>\turn-<轮次>\metrics.json` 保存逐轮证据和候选切片起止毫秒。用例序号按第一次出现在清单里的顺序从 1 编号。报告不另存录音副本。
- `completed` 表示本次报告生成完毕。设备 ASR、首字、文本质量、音质分数和交互成败都不由此入口推断。缺项保留为空，不能记为零分或通过。
