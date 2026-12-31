# 用本机识别器转写回复录音

当设备没有提供可归属的完整回复字幕时，可用本机识别器转写已独立切出的整段回复。结果单列，保留原有 ASR、回答字幕、播完和问答判定。转写只能说明识别器从录音中识别到的内容，无法证明说话人身份或设备理解了问句。

默认关闭。Agent 包未附带语音识别模型。使用已安装、可信且能断网工作的识别器。程序和模型只从启动进程的环境变量读取，不接受任务、用例或上传文件提供的路径。不要把录音或模型放进公共分发包。

## 快速开始 · Windows 简体中文

在新版 Agent 目录双击 `START-WITH-LOCAL-ASR.cmd` 可为本次进程启用 Windows 简体中文转写。该入口关闭独立内容送评，沿用原任务的常规评分设置。**正常任务的转写文字会随报告回传到测试平台**，请先确认现场资料权限。只需在本机验证转写时，使用 `SCORE-AUDIO.cmd 输入目录 全新报告目录 --transcribe`，无需启动 Agent。不会把录音发给在线识别服务。

在新便携机的 Agent 解压目录打开 **Windows PowerShell**。先列出本机的桌面识别器。

~~~powershell
Add-Type -AssemblyName System.Speech
[System.Speech.Recognition.SpeechRecognitionEngine]::InstalledRecognizers() | Select-Object Name, Culture
~~~

如果列表中有 `zh-CN`，在同一窗口运行以下命令。把示例路径换成实际输入和全新输出目录。输入格式见[成对 WAV 清单](DIALOGUE_AUDIO_BATCH.md)。

~~~powershell
$env:ECHO_EVAL_REPLY_WHISPER_MODEL = $null
$env:ECHO_EVAL_REPLY_RECOGNIZER = 'windows-zh'
$env:PYTHONPATH = (Resolve-Path .\src).Path
& .\runtime\python.exe -B -m echo_eval.judge.dialogue_audio_batch D:\captures\run1 D:\captures\report1 --transcribe
~~~

打开输出目录的 `turns.csv`，查看“本机转写状态”“独立转写正文”和“独立转写说明”。如果要让后续现场任务也使用该识别器，从同一个窗口启动 `.\START.cmd`。已运行的 Agent 不会自动读取新变量。

- 该模式使用系统自带的 Windows PowerShell 和 [System.Speech 的 WAV 流输入](https://learn.microsoft.com/en-us/dotnet/api/system.speech.recognition.speechrecognitionengine.setinputtowavestream?view=net-10.0-pp)。只向本机进程提供整段回复的 WAV 字节，不打开麦克风，不发送网络请求。已在简体中文桌面引擎上验证 16、24、48 kHz 的单声道 PCM16 合成样本。
- 如未列出 `zh-CN`，请先确认已安装简体中文桌面语音识别组件，或选用下方另一种本地识别器。引擎缺失时仅独立转写提示配置异常，其他指标继续评测。
- 识别出的字词和数字格式可能与实际播报不同。单独复核人声干扰、多语种和短句。此模式不替代设备识别率。

## 选用本地 whisper.cpp

在 PowerShell 中设置两个变量，路径改为本机已有的可执行程序和模型文件。

~~~powershell
$env:ECHO_EVAL_REPLY_RECOGNIZER = 'D:\asr\whisper-cli.exe'
$env:ECHO_EVAL_REPLY_WHISPER_MODEL = 'D:\asr\ggml-base.bin'
~~~

该模式调用本地程序的 `-m <模型文件> -l auto -f reply.wav -otxt -of result` 参数。识别器需要能读取录音的采样率并生成 UTF-8 的 `result.txt`。回复切片和识别结果放在单次调用的临时目录内，退出时清理。不会自动下载程序或模型。

## 选用自己的本机插件

也可以只设置程序路径，清除 whisper.cpp 模型变量。

~~~powershell
$env:ECHO_EVAL_REPLY_RECOGNIZER = 'D:\asr\local-reply.exe'
Remove-Item Env:ECHO_EVAL_REPLY_WHISPER_MODEL -ErrorAction SilentlyContinue
$env:ECHO_EVAL_REPLY_RECOGNIZER_REVISION = 'model-2026-12'
~~~

插件同步读取标准输入中的整段单声道 PCM16 WAV，向标准输出写一个 UTF-8 JSON 对象，例如 `{"text":"回复转写内容"}`。只能包含 `text` 字符串，未识别到正文时返回空串。正常退出码为 0。不要向标准输出写日志。

Windows 支持本机普通 EXE 文件和 Python 脚本的绝对路径。Python 插件由当前解释器使用隔离模式运行。插件只会继承少量系统变量，不会收到 Agent 令牌、评分凭证、参考问句或历史对话。请使用能独立加载依赖的本机程序并确保它不会联网或另存录音。Agent 不会对外部程序做网络隔离。

## 运行

在设置变量的同一 PowerShell 窗口里，进入 Agent 解压目录。先用[成对 WAV 清单](DIALOGUE_AUDIO_BATCH.md)试一轮。纯录音导入仅加 `--transcribe` 时只调用本机转写程序。若已授权向文本评审服务提交文字，需再明确指定 `--score-content`，现场 Agent 的内容评分环境变量对此入口不生效。

~~~powershell
$env:PYTHONPATH = (Resolve-Path .\src).Path
& .\runtime\python.exe -B -m echo_eval.judge.dialogue_audio_batch D:\captures\run1 D:\captures\report1 --transcribe
~~~

正常现场评测可在同一窗口运行 `.\START.cmd` 让 Agent 继承变量。手动 `--resume` 也可以使用本机转写。历史云端复算不启用此功能。

**单独评估转写内容需另行开启。** 只有获准将文字发送到已配置的文本评审模型并接受潜在模型费用时，才在启动 Agent 或手动补算前设置 `$env:ECHO_EVAL_SCORE_LOCAL_REPLY = '1'`。这会在缺少可归属字幕、参考问句存在且整段转写成功时提交转写正文、问句和可用的参考答案，独立打分。该文本评分请求不传录音，不改变原音质评分的发送规则。

## 验证与排查

- 仅处理已完整播放问句、整段录音可归属且缺少完整字幕的轮次。打断、跨轮、重置、仅有局部片段、边界不清或无法核对混噪证据时不转写。没有参考问句文字也可以尝试转写。
- 单次子进程最长等待 30 秒。输出最多 32 KiB，正文最多 4096 个字符。提示配置异常时，先核对本机路径、权限和模型。转写失败不会清空已有指标，不在报告中输出子进程原始错误或本机路径。
- 复算时仅复用相同回复 WAV、程序及模型指纹下的成功结果。如果插件使用独立的模型或词表，更新后请同步修改 `ECHO_EVAL_REPLY_RECOGNIZER_REVISION` 并重启 Agent。whisper.cpp 调用会核对程序和模型文件的摘要。
- 输出可能包含现场声音的文字内容。请按现场资料权限保存报告。转写和后续内容评分分别控制，不需要转写时清除上述环境变量并在新进程中运行。
