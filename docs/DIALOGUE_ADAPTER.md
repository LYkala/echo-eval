# 用 Windows 声卡采集一轮主对话

换设备时，可先确认问句能播出、设备回复能录到、成对音频能生成报告。这个入口只使用便携机的默认扬声器和麦克风，不需要 ADB、设备日志或模型。原有 S50 批测命令保持不变。

## 首次试跑

1. 在 Windows 选择正确的默认播放和录音设备，确认麦克风权限。调整摆位，让麦克风既能录到问句也能录到被测设备的声音。避免与其他测试同时使用声卡。
2. 准备实际问句 `D:\audio\question.wav` 和可选唤醒音 `D:\audio\wake.wav`。两者都用单声道 PCM16 WAV，16、24 或 48 kHz，每份最长 32 秒。每次使用新的采集目录和报告目录，父目录应已存在。
3. 在带有两个命令文件的 Windows Agent 根目录打开 PowerShell。下例问句为“今天星期几”，文字须与播放内容相符。没有参考文字时可去掉 `--expected-text`。如需添加 `--expected-answer`，须同时提供参考问句。

```powershell
.\CAPTURE-AUDIO.cmd --question D:\audio\question.wav --wake D:\audio\wake.wav --wake-delay 1 --observe 12 --expected-text "今天星期几" --output D:\capture-01
if ($LASTEXITCODE -eq 0) {
    .\SCORE-AUDIO.cmd D:\capture-01 D:\report-01
}
```

设备常驻监听或已手动唤醒时可省略 `--wake` 和 `--wake-delay`。提供唤醒音时，先播放唤醒音，再等待指定秒数（0–30 秒，默认 1 秒）。不会自动判断唤醒是否成功。麦克风打开后先采样约 850 毫秒环境声，再播放问句。没有实时音量监测时预留约 350 毫秒。问句播完后继续录音 `--observe` 秒（3–180 秒，默认 12 秒）。

回听 `D:\capture-01\demo\turn-1\microphone.wav`，确认有完整问句和足够长的回复观察窗口。打开 `D:\report-01\turns.html` 核对指标。即使没有听到回复，现场录音也会保留。默认评分命令只做离线分析；转写和模型评分另见[成对 WAV 评测](DIALOGUE_AUDIO_BATCH.md)。

## 长回答与现场检查

初次测试可先用固定时长。若回答有时较长，可以启用动态延长。下面的命令至少观察 12 秒，最多观察 60 秒。这个时间从问句播放结束算起。

```powershell
.\CAPTURE-AUDIO.cmd --question D:\audio\question.wav --observe 12 --max-observe 60 --output D:\capture-long
```

- `--max-observe` 不能小于 `--observe`，最大为 180 秒。省略或设为与 `--observe` 相同的值则按固定时长录音。
- 实时输入按问句播放前的底噪设置声音活动阈值。观察窗口末端仍有声音活动，或最后一段声音后安静不足 2.5 秒时，录音会延长至安静够久或达到上限。停顿期间若再次检测到持续声音，重新等待安静。底噪不稳定或没有实时音量时回退到固定窗口，提前选好足够长的 `--observe`。
- 声音活动可能来自人声干扰或环境噪声。它只用于决定何时停录。停顿过长、回答较轻或在观察窗口后才开始，仍可能漏录。请核对原始音频。
- 录音旁的 `capture.json` 记录预采时长、原始底噪电平 `baseline_dbfs`、整轮峰值 `peak_pcm`、满幅样本占比 `clipped_fraction`、观察时长和停录原因。底噪为数字静音时电平写为 `null`。有满幅样本会提示检查输入增益，问句播出但整轮为数字静音时标记采集失败。高通滤波只用于活动监测，保存的 WAV 保留原始信号。

源码环境可在项目根目录直接运行同一入口。下例假设设备已唤醒。

```powershell
$env:PYTHONPATH = (Resolve-Path .\src).Path
python -B -m echo_eval.runner.dialogue_voice capture-audio --question D:\audio\question.wav --output D:\capture-02
if ($LASTEXITCODE -eq 0) {
    python -B -m echo_eval.judge.dialogue_audio_batch D:\capture-02 D:\report-02
}
```

## 证据与中断

- 每次命令采一轮。`--case-id` 和 `--turn` 默认是 `demo` 和 `1`。程序保存实际送播的 `question.wav`、同轮 `microphone.wav` 及根目录的 `manifest.json`，不会覆盖旧目录。多轮汇总时按[清单格式](DIALOGUE_AUDIO_BATCH.md)归档。
- 混噪请直接传入预先合成好的问句 WAV，并添加 `--mixed --speech-onset-ms 120 --speech-offset-ms 1840`。示例毫秒数请换成该文件的实际人声起止标注。采集器对送播字节计算摘要，不会另行混音。
- `played=true` 表示播放器已确认问句完整播放。`capture_status=complete` 表示录音按计划完成。声卡无法独立确认设备播完，因此回复结束状态始终保留 `reply_end=unknown`。
- 若到达上限仍未获得足够尾部静音，会写入 `capture_status=truncated` 和 `interrupted=true`，保留录音供复核。录音错误时写入 `capture_status=failed` 和中断保护。回听确认设备确实被打断时，可以在清单中设置 `interrupted=true` 和 `reply_end=interrupted`。若是观察时间太短，建议延长窗口重新采集。
- 正常退出码为 0。发生采集错误返回 2，Ctrl+C 返回 130。已开始的采集会在关闭录音后写入中断状态；问句未确认播放完成时标为未播。强制结束进程或磁盘故障可能无法写完清单，请勿将残留文件当作完整采集。

## 接入另一套硬件

在可信的 Python 代码中实现 `echo_eval.runner.dialogue_adapter.DialogueAdapter`，调用 `dialogue_adapter.main(argv, adapter=设备实例)`。接口只需实现三项操作。

| 方法 | 约定 |
| --- | --- |
| `wake(wav)` | 用传入的 WAV 字节唤醒，或在没有唤醒音时用设备自己的方式准备就绪。失败抛出异常。 |
| `record(path)` | 返回上下文管理器。进入时开始录音，可提供本轮独立的 `echo_eval.runner.pcm_microphone.ReplyLevels` 实例，每约 100 毫秒调用 `add(原始单声道PCM16字节, 采样率)`。不提供时使用固定窗口。正常或异常退出时都关闭输入并尽量保存原始麦克风 WAV。 |
| `play(wav)` | 同步播放传入的原始 WAV 字节。播放确认完成才返回 `True`。未确认时返回 `False` 或抛出异常。 |

程序只从调用代码接收适配器实例，命令行和清单都不加载外部驱动或执行任意命令。该入口不负责设备声纹注册、自动连问、打断控制或设备侧 ASR 取证。
