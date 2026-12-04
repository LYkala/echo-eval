# S50 主对话语音自动化

在 Windows 测试机（PC2）上运行 `python run.py`。PC2 的扬声器播放问句，麦克风录下问句和 S50 回复，程序通过 ADB 收集设备日志，按用例、轮次保存结果。正式集 `AISF_ZH_100.zip` 包含 **100 个用例、454 轮**。每个多轮用例唤醒一次，后续问句沿用同一会话。

## 开始测试

准备 Windows、Python 3.9+ 和 PATH 中可用的 `adb.exe`。PC2 的默认扬声器和麦克风要能分别播放问句、录到 S50 的回复。S50 需能访问语音助手服务，并装有支持 `adbVoice wake/close` 的配套测试 APK。仓库内已附实测使用的唤醒音频 `assets/wake.wav`。

以下命令在 PC2 的项目根目录用 PowerShell 执行。正式数据包由团队单独提供，解压后 `cases.csv` 与 454 个 PCM WAV 同级。

```powershell
$zip = Read-Host '输入 AISF_ZH_100.zip 完整路径'
Expand-Archive -LiteralPath $zip -DestinationPath .\data\AISF_ZH_100
$data = '.\data\AISF_ZH_100\cases.csv'
python run.py check --data $data
```

看到 `校验通过：100 个用例，454 轮` 后，连接设备。先跑用例 48（3 轮），回听录音，再运行整批。CSV 采集只依赖 Python 标准库和外部 ADB。

```powershell
$serial = Read-Host '输入 S50 的 IP:端口'
adb connect $serial
adb -s $serial get-state
python run.py run --data $data --serial $serial --case-id 48
# 全量测试
python run.py run --data $data --serial $serial
```

ADB 应返回 `device`。如需指定 ADB 工具或唤醒音频，使用 `--adb`、`--wake`；输出目录默认为 `results`，可用 `--output` 更改。运行期间保持 PC2 桌面登录，独占这台设备的测试时段。

## 查看结果与续跑

程序会打印本次 `results/voice-*` 目录。先看 `summary.json` 的通过数、`stop_reason` 和 `remaining_case_ids`，再看 `batch_results.csv`。全量批次另有 `turn_results.csv`，其中“正文已播放”用于区分已播和未播。只在已结束的用例中统计跳过轮，尚未开始的用例单列。

多轮证据在 `<批次>/<执行序号>/turn-<轮次>/`，单轮证据直接放在执行序号目录。听 `steps/microphone.wav`，对照 `steps/question.wav`、`timeline.json` 和 `voice.json`。用 `followup_basis` 查看追问判定依据。全量测试的 20 秒限制指连续无进展时间；正在播报的声音可以推进计时。明确拒识、空 ASR 和追问未确认分别记录。

需要中止时，在运行采集的终端按 Ctrl+C，等待批次汇总写完。设备恢复待唤醒后，用原 CSV 和原批次目录续跑。先用 `check` 查看将执行的用例数，再用 `run`。续跑从下一个尚未开始的完整用例起步。要重测已开始用例中的跳过轮，使用 `--case-id` 从该例首轮重建上下文。

```powershell
$batch = Read-Host '输入已停止的 voice-* 批次目录'
python run.py check --data $data --resume-from $batch
python run.py run --data $data --serial $serial --resume-from $batch
```

## 指标与开发

采集结果包括整句匹配、WER、可归属的 ASR/TTS 日志时延。端到端首音以同一条录音中问句尾字至回复首字的时间差为依据。需要 MOS 和回复质量时，传入团队的模型配置；JSON 配置可直接读取，YAML 配置另需 `python -m pip install PyYAML`。默认 profile 是 `models.vl_eval`，包含 `base_url`、`model_id` 和 `api_key`；MOS 需要能接收实际音频的模型。评分结果在批次的 `quality/turns.csv`，缺测原因保留在对应轮次。

```powershell
$modelConfig = Read-Host '输入团队模型配置文件的完整路径'
python run.py score $batch --model-config $modelConfig
```

改用例解析看 `src/echo_eval/cases/`；改唤醒、追问与结束判定看 `runner/dialogue_voice.py` 和 `runner/voice_followup.py`；改指标看 `judge/`。在根目录运行 `python -m pip install pytest` 和 `python -m pytest -q` 执行离线回归。
