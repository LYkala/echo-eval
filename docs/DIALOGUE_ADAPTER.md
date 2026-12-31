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

设备常驻监听或已手动唤醒时可省略 `--wake` 和 `--wake-delay`。提供唤醒音时，先播放唤醒音，再等待指定秒数（0–30 秒，默认 1 秒）。不会自动判断唤醒是否成功。然后开启录音，预留约 350 毫秒，播放问句，播完后继续录音 `--observe` 秒（3–180 秒，默认 12 秒）。预计回答较长时请加长观察时间。

回听 `D:\capture-01\demo\turn-1\microphone.wav`，确认有完整问句和足够长的回复观察窗口。打开 `D:\report-01\turns.html` 核对指标。即使没有听到回复，现场录音也会保留。默认评分命令只做离线分析；转写和模型评分另见[成对 WAV 评测](DIALOGUE_AUDIO_BATCH.md)。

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
- `played=true` 表示播放器已确认问句完整播放。它不能证明设备听到问句或已完成回复。录音结束靠固定时长控制。回听发现回复被截断时，将清单的 `interrupted` 改为 `true` 后再评分，或延长观察时间重新采集。
- 正常退出码为 0。发生采集错误返回 2，Ctrl+C 返回 130。已开始的采集会在关闭录音后写入中断状态；问句未确认播放完成时标为未播。强制结束进程或磁盘故障可能无法写完清单，请勿将残留文件当作完整采集。

## 接入另一套硬件

在可信的 Python 代码中实现 `echo_eval.runner.dialogue_adapter.DialogueAdapter`，调用 `dialogue_adapter.main(argv, adapter=设备实例)`。接口只需实现三项操作。

| 方法 | 约定 |
| --- | --- |
| `wake(wav)` | 用传入的 WAV 字节唤醒，或在没有唤醒音时用设备自己的方式准备就绪。失败抛出异常。 |
| `record(path)` | 返回上下文管理器。进入时开始录音，正常或异常退出时都关闭输入并尽量保存原始麦克风 WAV。 |
| `play(wav)` | 同步播放传入的原始 WAV 字节。播放确认完成才返回 `True`。未确认时返回 `False` 或抛出异常。 |

程序只从调用代码接收适配器实例，命令行和清单都不加载外部驱动或执行任意命令。该入口不负责设备声纹注册、自动连问、打断控制或设备侧 ASR 取证。
