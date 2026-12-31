# 无设备日志时，用成对 WAV 离线评测

先用一轮干净问句确认新设备能否测到首音，再加混噪轮。默认只读取本机清单和录音，不连接设备、云端或模型。设备端能否自动唤醒、连续提问、注册声纹，仍需在实际设备上验证。

## 1. 采集

可使用 [Windows 声卡采集](DIALOGUE_ADAPTER.md)生成清单和 WAV 文件，也可按下面的格式准备已有录音。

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
| `capture_status` | 可选，录音窗口完成、截断、失败、未知分别填 `complete`、`truncated`、`failed`、`unknown`。完成只说明采集按计划结束。 |
| `reply_end` | 可选，仅支持 `unknown`、`interrupted`。纯录音不能代填设备播完确认。 |
| `pre_roll_ms` | 可选，按实际预录时长填 350 或 850，默认 350。影响底噪取样窗口。 |
| `review_only` | 可选布尔值，默认关闭。已排除打断、重置和超时，仅缺设备播完确认时，可将新采集的候选限制为仅供回听，不自动转写或评分。旧清单已有的打断标记继续生效。 |
| `mixed`、`mixed_sha256` | 混噪填 `true`，须提供播放时记录的实际 WAV 文件摘要。干净问句填 `false` 并省略摘要。 |
| `speech_onset_ms`、`speech_offset_ms` | 相对问句文件起点的人声起止毫秒，整数，含前置静音的时间偏移。混噪时必填，避免把尾部噪声当问句结束。干净问句可成对省略，由录音估算。 |
| `expected_text`、`expected_answer` | 可选的参考问句、参考答案。每项为 1–4096 字符的非空文本，填写答案须同时填写问句。没有问句仍可分析首音、音质和独立转写。 |

每轮必填 `played`、`mixed` 和 `interrupted`，布尔字段使用 JSON 的 `true` 或 `false`。文件摘要可在播放时用 PowerShell 的 `(Get-FileHash -Algorithm SHA256 -LiteralPath .\question.wav).Hash` 记录。事后单独计算归档文件摘要无法证明它就是当时的播放文件。

## 3. 运行和看结果

在新版 Windows Agent 解压目录或 Echo Eval 源码根目录用 PowerShell 运行。输出父目录应已存在，报告路径须在输入目录外且尚不存在。源码环境使用项目的 Python。

```powershell
$env:PYTHONPATH = (Resolve-Path .\src).Path
$python = if (Test-Path .\runtime\python.exe) { ".\runtime\python.exe" } else { "python" }
& $python -B -m echo_eval.judge.dialogue_audio_batch D:\captures\run1 D:\captures\report1
```

Windows 安装包提供快捷入口。只加 `--transcribe` 时仅转写能独立切出的整段回复。未指定其他识别器时，快捷入口使用 Windows 简体中文桌面识别器。通过 Python 直接运行时，需先按[本机转写说明](DIALOGUE_TRANSCRIPTION.md)设置识别器。

~~~powershell
.\SCORE-AUDIO.cmd D:\captures\run1 D:\captures\report2 --transcribe
~~~

打开 `report1\turns.html` 查看逐轮指标，也可读 `turns.csv`。首音是从问句人声结束到录音中首段可分离语音的估算延迟，无法仅凭录音确认说话人和回复内容。起音渐强的语音可能只能切出局部片段，此时仍保留空白首音。建议抽听原录音，特别是现场有人声或背景音时。

- `summary.json` 中 `recording.measured / recording.played` 表示首音覆盖，`recording.isolated` 表示整段音质候选数，`segment_mos.eligible` 单列可切出的局部片段数。
- 在报告的“平台健康”部分查看音频完整性、单轮指标覆盖和排查建议。采集异常、声学风险等提示可能重叠，不能直接相加作为失败轮数。
- 缺文件、坏音频、混噪摘要缺失或不符、标注无效会列在 `audio_import_issues`，同批其余轮继续。清单格式、目录边界或总量有误时停止导入。每批最多 5000 轮，清单不超过 2 MiB。
- `<用例序号>\turn-<轮次>\metrics.json` 保存逐轮证据和候选切片起止毫秒。用例序号按第一次出现在清单里的顺序从 1 编号。报告不另存录音副本。
- `completed` 表示本次报告生成完毕。不会据此推断设备 ASR、首字、回复终稿或交互成败。首个短语音能可靠定位、后续声音归属不明时只计首音，保留不确定提示。候选片段不等同于已评分，缺项不计零分。
- `reply_audio` 分开保存录音状态、设备播完证据和声学边界。可查看整段、局部片段、待复核、仅首音、观察窗安静、不确定或不可用等状态。待复核区间可能只有时间范围，切片通过独立校验后才有摘要。
- `environment` 提供[环境读数与异常时间段](DIALOGUE_ENVIRONMENT.md)。`metric_progress` 按指标统计可评、已送评、实得、有效零分及缺项原因。独立转写不写入设备 ASR。

## 4. 可选的单项送评

下列选项会向已配置的评分服务发送数据，可能产生费用。仅在获得现场资料使用和模型调用授权时启用。两个选项独立控制，都不会上传整场录音。程序、评分模型和开关不接受清单指定。

| 选项 | 送评数据和限制 |
| --- | --- |
| `--transcribe --score-content` | 仅提交本机整段转写、参考问句和可选参考答案。无参考问句、转写失败或无法切出整段时不提交。结果单列“独立内容分”，不计入设备字幕评分。 |
| `--score-mos` | 每轮仅使用可评整段回复或独立片段。打断、切片不可靠或混噪摘要有误时跳过。整段与片段分开统计。 |

两者可组合。使用 `--model-config`、`--text-profile`、`--audio-profile` 选择已有配置。默认沿用评测程序的配置和配置名。评分失败时仍保存其他有效指标。查看 `summary.json` 的 `recording_options` 核对启用项，`supplementary` 查看转写和独立评分统计。未产生补充证据时可以没有该字段。

## 5. 中断后继续原报告

确认原进程已退出。保留原始输入目录、清单、两份 WAV、报告目录和全部启用项。首次运行若使用上面的 `report2` 转写示例，恢复命令为

~~~powershell
.\SCORE-AUDIO.cmd D:\captures\run1 D:\captures\report2 --transcribe --resume
~~~

首次启用评分时用过的模型配置路径、配置名和开关也要保持一致。成功项按输入和版本复用，同名配置对应的实际模型变更可能触发重新送评。修改输入、启用其他指标或使用缺少 `audio-source.json` 的旧报告时，请另建报告目录。

评分请求已发送但未收到回执时，默认暂停该项重发，其余可用结果继续保存。先核对服务端记录，确认可以重发且接受重复计费风险后，才在原命令中同时使用 `--resume --retry-uncertain-requests`。
