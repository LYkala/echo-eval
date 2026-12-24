# S50 三语任务与版本库

## Windows Agent

[GitHub 稳定版下载](https://github.com/LYkala/echo-eval/releases/latest) · [更新和本机配置迁移](S50_WINDOWS_RELEASE.md)

GitHub 包提供运行环境。服务端在已授权的三语任务中向持有当前领取凭据的 Agent 发送所需的四份 APK。客户端按固定摘要核验并缓存。服务端内置文件路径为 .runtime/s50-publisher/builtin/加上对应文件的 SHA-256 和 .apk 后缀。旧版离线完整包可沿用原来的本机缓存。

## 使用

1. 124 原站点的「设备管理」页面提供 Windows Agent 下载。核对经可信渠道取得的 SHA-256，完整解压至新目录，先运行 CHECK.cmd。等待旧任务与上传结束，退出旧 Agent 和本地小站的执行端，再用 START.cmd 连接原设备 ID。保留原目录和本地声纹库，令牌只保存在现场。使用受信网络，现有 HTTP 和 WS 不加密。
2. 在「开测」选择在线新版设备和单个主对话语音集，使用 ADB 唤醒，关闭声纹注册和背景流。将「三语环境与 APK」从默认关闭改为内置版本，或者选择已入库的指定版本。三种语言各提交一个任务。混合集、缺少 language 和错站版本会在换包前停止。
3. 中文使用 CN-B 和 zh-CN，英语使用 EG 和 en-US，埃及阿语使用 EG 和 ar-EG。任务开始前核对实装摘要、测试入口、设备空闲状态、权限和回装文件，按需成对覆盖，回读语言，针对已核验的首次协议自动确认并试唤醒。仅用于已授权测试机。协议内容变化、未知弹窗和系统授权会阻止继续。试唤醒不计入任务，正式播放、打断、断点恢复和评分沿用现有主对话流程。
4. 任务结束或中止后尝试恢复原 APK 组合和有序语言列表。已经同意的协议和应用数据不会回滚。若断电或恢复失败，保留原目录、缓存和 artifacts/s50-local/state，连回原机并重启同一目录的 Agent。未能确认恢复时暂停接单。不要删除恢复记录或切换到另一台机器继续。正常返回后可退出新版并启动旧版。
5. 验收时先跑一条普通对话，再用三份小样依次检查目标环境、试唤醒、逐轮评分、报告上传和环境回读，再决定是否扩到长批次。旧 Agent 可继续接普通任务。不要同时使用别的工具对同一台设备换包。

## 版本管理

设备管理内展开「APK 版本库与上传」，选择站点，上传主包和配套 androidTest。上传不会立刻操作设备。当前允许同签名且可按原版本号双向回装的版本。主包 versionCode 为 84，测试包未声明版本号。其余可解析的签名或版本隔离保存，不执行卸载、清数据或强降级。错站、错误入口、无效签名直接拒绝。更换时仍须由 Agent 再次校验。

管理接口沿用原站点登录和来源校验。GET /api/s50-releases 列出版本及 Windows 包信息，附加 ?download=agent 下载当前 Agent。POST /api/s50-releases?site=CN-B 或 ?site=EG 使用 multipart/form-data，字段 app 和 test 各一份 APK，每份最大 64 MiB。任务参数 dialogue_environment 可省略，builtin 表示内置组合，64 位小写十六进制摘要锁定上传版本。只允许持有对应任务的 Agent 读取该任务绑定的清单和两份安装包。重跑保留所选版本。

## 运维和 OpenCode 维护说明

- 保持自动切换可选，旧心跳默认无此能力。不能删除领取时和重跑时的能力复检。保持原有普通任务、声纹、评分和恢复分支，勿通过修改 CSV 行顺序插入换包指令。
- 版本保存在 artifacts/web/s50-releases，按清单摘要去重。当前最多 80 组。不要替换已发布内容或删除历史任务引用。版本库和发布密钥需要分开备份。
- 服务端 .runtime/s50-publisher 需要 Java 11、apksig.jar、编译的 CheckPair.class 和仅服务账户可读的 Ed25519 私钥 publisher.pem。编译源为 tools/s50-cloud/CheckPair.java。agent/current.json 包含 name 与 sha256，同目录存放对应 ZIP。禁止把私钥带入 Agent。Agent 随包 src/echo_eval/s50_local/site-public.pem 仅含公钥，使用 cryptography 验证签名。更换密钥需要同时考虑历史清单和全部现场 Agent。
- locale.dex 的源码和构建脚本在 tools/s50-local，摘要在 catalog.py。调整受信组合或首次弹窗前，重新验证双向安装、权限、测试入口、语言恢复、混合语种、拒绝未知弹窗、断电和人工停止。单元测试见 tests/test_s50_local.py、tests/test_s50_environment_cloud.py 和 web/tests/agent-dispatch.test.mjs。
