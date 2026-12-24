## Windows x64 安装与更新

请下载下方 Assets 中的 **S50-Agent-Windows-x64.zip**，文件校验值见 SHA256SUMS.txt。包内含 Python 3.13 和运行依赖。现场 ADB、FFmpeg 和 scrcpy 沿用原路径。

1. 解压到新的本地短目录，双击 `CHECK.cmd` 离线自检。
2. 等原任务、上传和环境恢复完成后退出旧 Agent。同一台电脑、同一 Windows 账户下，双击 `IMPORT-SETTINGS.cmd`，选择旧 Agent 根目录即可复制加密连接配置。首次使用跳过这一步。
3. 统一运行 `START.cmd`，确认站点、个人设备 ID、令牌、设备地址和工具路径。主对话任务自动临时开启评分日志，结束时尝试恢复原设置。原文会随评测证据上传，请仅在授权测试设备上使用测试语料。三语自动切换仍需在开测页选择。
4. 下次更新时，退出 Agent 后运行 `UPDATE-AGENT.cmd`。它会查询 GitHub 稳定版，校验 ZIP，在同级新目录执行自检并复制加密配置。旧目录保留，回退前先确认任务和设备恢复已结束。

使用源码的同事可在团队分支拉取更新后直接运行根目录的 `UPDATE-AGENT.cmd` 获取相同的便携版。继续使用源码版时，在当前 Agent 虚拟环境安装选项 `python -m pip install -e ".[yaml,s50-agent]" openpyxl`，再用原来的 `start-agent-gui.cmd`。

首次领取三语任务会从配套服务器自动获取已核验的中埃 APK，校验后缓存。首次协议自动处理限已核验的测试提示。声纹库和现场工具按本机规则保留，请勿分享使用后的配置和缓存。
