# Echo Eval Web 控制台（PC1 一体机）

首期全部跑在 **PC1**（与设备同网）：浏览器 + Next.js + 本机调用 `echo-eval`。

## 功能

- 上传 Excel/CSV 数据集；列表显示上传时间，支持下载与删除（内置样例不可删）
- 内置样例含 `sample_weather.csv` 与 `sample_v012_system_iqiyi_10.csv`（预置校准）
- 环境检查（adb / 设备 / ffmpeg / TTS / VL 配置）
- **预置校准**：查看覆盖情况 / 开始校准 / 强制重试 failed；与开测互斥；日志流 + 步骤汇总
- 开始 / 停止测试（TTS 外放 + 录屏；评判默认后台并行，不挡下一条；每条结束后按 Home 回桌面）；预置未就绪仅提示不硬拦
- 任务进度区分「设备」与「评判」两条线；用例详情含截帧、步骤音频、评判结果

## 本机启动（Windows）

首次装机（Python / Node / ADB / FFmpeg / pip 包）见 [`SETUP_WINDOWS.md`](./SETUP_WINDOWS.md)。

双击项目根目录的 [`start.cmd`](../start.cmd)，或在终端运行 `\.\start.cmd`。脚本优先使用项目的 `.venv`，首次缺少前端依赖时执行 `npm ci`。同一项目已占用 59371 时，脚本会停止旧服务再启动；端口被其他程序占用时会显示冲突。保持窗口打开即可运行控制台，按 `Ctrl+C` 停止。

也可以在 Git Bash 手动启动。

```bash
cd /d/code/voiceass/echo-eval
git checkout main
git pull

# 可选：VL 评判（默认用 configs/model.yaml；也可覆盖路径）
# export VL_EVAL_CONFIG="D:/code/voiceass/TestAppGUI-master/testApp/configs/model.yaml"
export PYTHONPATH=src

cd web
npm install
npm run dev
```

启动完成后，在本机浏览器打开 `http://127.0.0.1:59371`。

自检是否本机：

```bash
curl -s http://127.0.0.1:59371/api/ping
# 期望 platform=win32，hostRole=local_pc，repoRoot 在 D:/… 之类
# 若 platform=linux 且 repoRoot 含 /agent/repos → 打到了云端
```

## 界面结构

左侧栏（秒控测试平台）：

1. **环境检查** `/env`
2. **数据集管理** → 数据集 `/datasets` · 预合成语音 `/datasets/tts` · 预置校准 `/datasets/calibrate`
3. **开始测试** `/run`
4. **任务管理** `/runs`（可「清理媒体」瘦身：删 mp4/截帧/wav，保留结果；不删 precondition_cache）
5. **唤醒语音管理** `/wake-audio` · 上传、试听和管理用于 S50 唤醒的录音
6. **系统配置** `/system-config` · 编辑模型配置，`vl_eval` 用于评测
7. **使用指南** `/guide` · 从启动和联机到开测、回看结果和常见问题

## 使用顺序

1. **环境检查** → 重新检查（分步进度；设备短超时）  
2. **数据集** → 选用内置 `sample_v012_…` 或上传（用例编号默认留空=全部）  
3. 启用用例前唤醒时，先在「唤醒语音管理」上传录音。运行器每次唤醒随机选一条，并将选中的录音写入用例证据。预合成语音只生成正式语料。
   - 用例详情视频可拖拽进度条（`/api/artifacts` 支持 HTTP Range）  
   - 轮间距用表「等待时间」/ `step_wait_sec`，无单独 `round_gap`  

4. **预置校准** → 查看覆盖情况。音量、亮度、静音、回桌面等系统预置可直接由 ADB 执行。老数据集的点击类预置仍可走校准缓存。
5. **开始测试** → 参数与评判项 → 开测（校准进行中会禁用；有缺口黄条提示仍可开测并 skip）  
6. 扬声器朝向设备麦克风；语音由本机进程播放，切换页面不中断任务  
7. **任务管理** / 任务详情回看截帧与结果  

GUI 评判一次提交录屏抽帧、预置步骤、逐轮文本语料、预期结果和 ADB 采集的音量、亮度读数。模型先用截图判断每项预期，截图不足以判断音量、亮度或静音时，使用相应轮次的执行前后读数。读取失败的字段记为 `null`。实际送评的上下文保存在用例的 `evaluation.json` 中。

在「开始测试」的当前任务区或「任务管理」的任务详情中可暂停、继续或停止测试。暂停在当前设备用例收尾后生效；已提交的后台评判继续完成。停止会结束运行进程，保留已完成用例的结果。

在「系统配置 → 设备与评测」可以编辑 S50 连接、录屏、调试音频、TTS、用例执行、ASR、时延、MOS 和预置条件。网页将修改过的字段保存在 `artifacts/web/device-config.json`，加载默认设置时覆盖 `configs/device.yaml` 中的同名字段。新任务使用保存后的默认值，命令行传入 `--config` 时使用指定文件。

在「开始测试」勾选「使用 S50 文字接口（ADB）」可直接下发每条文本语料，适用于暂时无法用设备麦克风测试的场景。文字模式跳过唤醒录音、TTS 合成、外放和 ASR，仍可运行录屏、GUI 判分、时延和设备回复音质评估。常用模式可以在「系统配置 → 设备与评测 → 用例执行与唤醒」保存为默认值。

Web 控制台默认监听 `127.0.0.1:59371`。S50 的无线 ADB 连接地址由「S50 设备连接」中的 IP 和端口决定。

「开始测试」可选开屏广告跳过。功能仅在已知的 App 启动后短时检查前台窗口，在右上和右下区域合计只匹配到一个可点击「跳过」控件时尝试点击。匹配结果保存在时间线，默认关闭。

环境未就绪时可用 **打开演示任务** 预览界面（不连真机）。演示含两个现场样例：`SYS2-009`（取消静音 PASS）与 `IQ-SCR-026`（热播榜 FAIL）；真实录屏/截帧/评判，ASR 与时延为仿真，MOS 跳过。素材在 `web/fixtures/demo_sys2_009/`、`web/fixtures/demo_iq_scr_026/`。  
若检查一直失败，可在仓库根目录手动跑：`python scripts/env_doctor.py --quick`

### 环境检查无反应时

1. 确认浏览器地址是 `http://127.0.0.1:59371`（不要用 `file://`）  
2. 看页面里的「调试日志」黑框是否出现 `hydration OK` / `用户点击`  
3. 看运行 `npm run dev` 的 Git Bash 窗口，搜索 `[echo-eval]`：  
   - 有 `[ping]` / `[env/step]` → API 通了  
   - 完全没有 → 浏览器没打到这个 dev server（端口/旧进程）  
4. 手动测 API：

```bash
curl http://127.0.0.1:59371/api/ping
curl "http://127.0.0.1:59371/api/env/step?step=config"
```

## 目录

```
artifacts/web/datasets/   # 上传的数据集
artifacts/web/jobs/       # 任务元数据与日志
artifacts/<run>/          # echo-eval 原有用例产物
```
