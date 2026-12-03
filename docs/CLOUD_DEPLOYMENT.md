# Echo Eval 上云部署指南

当前代码支持单台 Linux 云主机、单个 Windows 现场 Agent 和一台 S50。公网部署使用 HTTPS，浏览器也可通过本指南的 HTTP 模式临时调试。Agent 主动领取任务，在现场通过局域网 ADB 控制 S50，负责语音外放、录屏、抽帧和读取 SecPerf。云端保存任务和证据，并代理视觉模型请求。

## 1. 公网部署前检查

| 优先级 | 检查结果 | 处理方式 |
| --- | --- | --- |
| 构建 | Next.js 已锁定到 `15.5.29`，涵盖 App Router 中间件鉴权修复。 | 启动日志确认版本已更新。门户访问可限制在团队公网地址范围内。 |
| 上传 | Agent 路由在 Bearer 校验后直接读取请求流。控制台上传由中间件限制为 25 MiB。 | HTTPS 代理允许 256 MiB 证据上传，模型请求按应用端 24 MiB 上限处理。 |
| 首轮联调前 | 云端保存的部分运行默认值只更新网页。实测修改步骤等待和唤醒开关，两项都未进入未手动改过参数的任务。Agent 会使用现场 YAML 补齐缺项。 | 试运行以现场 YAML 为准，开测时显式调整本次参数。长期修复是在创建任务时把云端有效运行参数整体快照下发，ADB 地址、工具路径和音频设备继续由现场配置。 |
| 运行限制 | Agent 在同一循环里上传证据和轮询任务。大录屏或慢链路会延迟暂停、停止回执，并可能暂时显示离线。当前只有一个活动任务，异常退出后它会占住队列。 | 试运行时先测有代表性的长视频，记录上传用时。异常退出按第 6 节恢复。正式长期运行宜把控制轮询与证据上传解耦。 |

依据：[Next.js 官方安全公告](https://github.com/vercel/next.js/security/advisories/GHSA-267c-6grr-h53f)、[v15.5.29 发布说明](https://github.com/vercel/next.js/releases/tag/v15.5.29)、[Next.js 15 请求体限制](https://nextjs.org/docs/15/pages/api-reference/config/next-config-js/middlewareClientMaxBodySize)。

## 2. 准备发布物与云主机

- 云主机使用 Linux，准备 Python 3.9+ 和 pip。在 Huawei Cloud EulerOS 2.0 上运行 `dnf install -y python3-pip`。脚本优先使用系统的 Node.js 22+ 和 npm，否则在 x86_64 或 aarch64 上将校验过的 Node.js 官方发行包安装到项目的 `.runtime`。首次构建需要访问 Node.js 下载站、npm 和 PyPI。 [HCE 2.0 软件仓库](https://repo.huaweicloud.com/hce/2.0/os/x86_64/Packages/) · [Node.js v22.23.5 发行包](https://nodejs.org/download/release/v22.23.5/)
- 调试可走 SSH 隧道，使用 HTTPS 域名时可安装 Caddy。服务器需能访问视觉模型网关。上传唤醒录音或在云端预合成语音时，服务器需安装 FFmpeg，预合成还需验证 Edge TTS 出网。 [Caddy 安装](https://caddyserver.com/docs/install)
- 公网地址可使用固定公网 IPv4 或指向云主机的域名。应用端口默认监听本机回环，反向代理提供 HTTPS 入口。S50 的无线 ADB 端口留在现场局域网。 [Caddy 自动 HTTPS](https://caddyserver.com/docs/automatic-https)
- 云主机与现场笔记本从 `feat/cloud-deployment` 分支取代码。将部署用的 `.env`、配置与评测产物保存在各自的机器。评测集和真实唤醒录音通过云端页面上传。
- 云端只运行一个 Web 实例。云端磁盘与现场工作目录都需容纳录屏，按一次代表性批跑的实际产物大小估算容量及保留期。

## 3. 启动云端

在云主机的项目根目录运行启动脚本。

```bash
sh ./start-cloud.sh
```

首次运行会生成 `.env`、安装项目依赖并构建前端。默认地址为 `http://127.0.0.1:8780`，登录账号和密码为 `admin / 123456`。已有 `.env` 的部署使用文件里的账号。切换到默认值时，把 `ECHO_EVAL_WEB_USER` 和 `ECHO_EVAL_WEB_PASSWORD` 分别设为 `admin` 和 `123456`，再重启服务。自定义密码至少 16 个字符。

调试时在笔记本运行 `ssh -N -L 8780:127.0.0.1:8780 用户名@云服务器IP`，再访问 `http://127.0.0.1:8780`。如需自定义端口或使用 HTTPS 域名，在首次启动时传入 `ECHO_EVAL_WEB_PORT` 或 `ECHO_EVAL_PUBLIC_ORIGIN`，已有部署可更新 `.env` 后重跑脚本。访问地址末尾省略 `/`。更改云主机端口时，同步更新反向代理目标或 SSH 隧道。

登录后进入「系统配置 → 现场 Agent」，填写 Agent 标识（默认 `s50-site`），点击「生成令牌」。令牌只在生成时显示，复制给现场笔记本。任务空闲时可更换令牌，更新笔记本配置后重启 Agent。旧版 `.env` 中已配置的 Agent 令牌可继续使用，在网页生成新令牌后以网页配置为准。

默认以前台进程运行，保留该终端。另开终端检查监听状态和登录。

```bash
curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8780/api/ping
curl -fsS -u admin http://127.0.0.1:8780/api/ping
```

第一条 `curl` 预期返回 `401`。第二条会提示输入管理密码，预期返回 `ok: true` 和 `hostRole: cloud_control_plane`。停止可用 `Ctrl+C`。若调试时需要关闭 SSH 会话，可先停掉前台实例，再用下面的命令启动。

```bash
umask 077
mkdir -p artifacts
nohup sh ./start-cloud.sh > artifacts/cloud-console.log 2>&1 </dev/null &
```

### 通过公网 IP 临时使用 HTTP

先停止同端口的现有评测服务。在 ECS 安全组入方向为操作电脑的公网 IP 放行 TCP `8744`。在云服务器项目根目录的 `.env` 中设置以下两项，将 `ECS公网IP` 替换为云服务器的公网 IPv4。 [华为云安全组](https://support.huaweicloud.com/intl/zh-cn/urlredirects-ecs/ecs_mini_quick_guide_sec_group_link.html)

```dotenv
ECHO_EVAL_WEB_PORT=8744
ECHO_EVAL_PUBLIC_HTTP_IP=ECS公网IP
```

之后在项目根目录运行启动脚本。

```bash
./start-cloud.sh
```

脚本读取 `.env`，监听 `0.0.0.0:8744` 并自动将浏览器来源设为 `http://ECS公网IP:8744`。直接用浏览器访问该地址。清空 `ECHO_EVAL_PUBLIC_HTTP_IP` 后重启，恢复本机监听。一次性调试仍可用 `./start-cloud.sh --public-http ECS公网IP`，它会优先使用命令提供的 IP。HTTP 登录凭据在传输中没有加密，适合限制来源的临时界面调试。现场 Agent 通过公网连接时使用 HTTPS。

### 通过公网 IP 使用 HTTPS

使用 Caddy 给公网 IPv4 申请浏览器信任的证书。以应用端口 `8744` 为例，在 `.env` 中设置 `ECHO_EVAL_WEB_PORT=8744`，清空 `ECHO_EVAL_PUBLIC_HTTP_IP`，将 `ECHO_EVAL_PUBLIC_ORIGIN` 设为 `https://你的公网IP`，重启应用。确认 ECS 绑定的安全组允入 TCP `80` 和 `443`。`80` 用于证书验证及跳转，网页通过 `443` 访问。 [Let's Encrypt IP 证书](https://letsencrypt.org/2026/01/15/6day-and-ip-general-availability) · [华为云安全组](https://support.huaweicloud.com/intl/zh-cn/urlredirects-ecs/ecs_mini_quick_guide_sec_group_link.html)

Linux x86_64 可以从官方发行包安装 Caddy。已有近期的 Caddy 可直接使用。 [官方下载及校验值](https://github.com/caddyserver/caddy/releases/expanded_assets/v2.11.9)

```bash
caddy_download=$(mktemp -d)
(
    set -e
    cd "$caddy_download"
    caddy_version=2.11.9
    caddy_base="https://github.com/caddyserver/caddy/releases/download/v$caddy_version"
    caddy_file="caddy_${caddy_version}_linux_amd64.tar.gz"
    curl -fSLO "$caddy_base/$caddy_file"
    printf '%s  %s\n' '5b8cb7faf8726a2028ad96a66e54e6e81e8f361bc6175e5d22bbd997cc5177fb' "$caddy_file" | sha256sum -c -
    tar -xzf "$caddy_file" caddy
    install -m 0755 caddy /usr/local/bin/caddy
)
```

在项目目录运行下列命令，替换 `你的公网IP`。这份配置在 `80` 和 `443` 可用时可独立启动。如果机器已有代理占用这两个端口，在现有代理中添加站点，使用相同的应用上游和证书设置。 [Caddy ACME 配置](https://caddyserver.com/docs/caddyfile/directives/tls)

```bash
export ECHO_EVAL_PUBLIC_IP=你的公网IP ECHO_EVAL_WEB_PORT=8744
caddy validate --config configs/Caddyfile.public-ip --adapter caddyfile
caddy start --config configs/Caddyfile.public-ip --adapter caddyfile
```

证书签发完成后，在浏览器打开 `https://你的公网IP`。也可从外部运行 `curl -i https://你的公网IP/api/ping`，TLS 成功且返回 `401` 表示公网入口已经和 Echo Eval 连通。常驻运行可使用 Caddy 的 systemd 服务管理证书续期和进程。 [Caddy 服务管理](https://caddyserver.com/docs/running)

### 通过域名访问

在 `/etc/caddy/Caddyfile` 加入站点块，将域名和上游改成实际使用的值。现有代理也可使用，需透传 `Authorization`，允许 256 MiB 证据上传，并给模型请求留出至少 125 秒。 [Caddy 请求体配置](https://caddyserver.com/docs/caddyfile/directives/request_body) · [Caddy 反向代理配置](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy)

```caddyfile
echo-eval.example.com {
    request_body {
        max_size 270000000
    }
    reverse_proxy 127.0.0.1:8780 {
        transport http {
            response_header_timeout 150s
        }
    }
}
```

```bash
sudo caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
sudo systemctl reload caddy
curl -fsS -u admin https://echo-eval.example.com/api/ping
```

登录后在「系统配置 → 模型配置」填写 `vl_eval` 的模型 ID、模型网关基础地址和 API Key，再上传评测集。正式任务的模型 Key 保存在云端。语音外放任务需要在「唤醒语音管理」上传实际录音，并可在「预合成语音」使用 Edge TTS 生成素材。Agent 同步 `assets/tts_library`，请在云端预合成时使用该默认目录。

## 4. 启动 Windows 现场 Agent

在现场副本配置 `configs/device.yaml` 中的 S50 IP 或序列号，以及 ADB、FFmpeg、scrcpy 的路径。首次从模板生成，已有现场配置时保留其设备地址和路径。用同一 Windows 登录会话运行语音测试，以便使用扬声器或麦克风。

```powershell
Set-Location D:\project\echo-eval-cloud
if (-not (Test-Path .\configs\device.yaml)) {
    Copy-Item .\configs\device.yaml.example .\configs\device.yaml
}
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e '.[yaml]' openpyxl
Test-NetConnection echo-eval.example.com -Port 443
curl.exe -sS -o NUL -w '%{http_code}\n' https://echo-eval.example.com/api/ping

$env:ECHO_EVAL_CLOUD_URL = 'https://echo-eval.example.com'
$env:ECHO_EVAL_AGENT_ID = 's50-site'
$agentCredential = Get-Credential -UserName $env:ECHO_EVAL_AGENT_ID -Message '在密码栏输入云端 Agent 令牌'
$env:ECHO_EVAL_AGENT_TOKEN = $agentCredential.GetNetworkCredential().Password
try {
    .\.venv\Scripts\python.exe -m echo_eval.cloud_agent --config configs/device.yaml
} finally {
    Remove-Item Env:ECHO_EVAL_AGENT_TOKEN -ErrorAction SilentlyContinue
    Remove-Variable agentCredential
}
```

使用 SSH 隧道调试时，将 `ECHO_EVAL_CLOUD_URL` 设为 `http://127.0.0.1:8780`。Agent 标识和令牌使用控制台「现场 Agent」里设置的值。现场访问 `/api/ping` 预期返回 `401`，表示已连到需要认证的控制台。「环境检查」中的 S50 在线状态取自 Agent 上报，录屏、音频和 SecPerf 仍需通过实际任务验证。首次连接时在 S50 上允许这台笔记本进行无线调试。需要界面预置回放时，先把同一份评测集下载到现场，用现场 CLI 校准。若校准命令也启用模型，需为这条独立命令配置现场模型凭据。 [校准命令](PHASE4_RUN.md)

## 5. 依次做验收

1. **认证和网络。** 从现场打开 HTTPS 地址，确认浏览器可登录，没有证书提示。匿名访问 `/api/ping` 和 `/api/agent` 应返回 `401`，正常 Agent 启动后网页应显示设备已连接。
2. **单条文字用例。** 上传一份最小评测集，选择一个明确支持的动作，例如调大音量。勾选「使用 S50 文字接口（ADB）」，首轮关闭「开启模型评判秒控结果」，确认任务从待执行变为完成，并能播放录屏、打开截图、导出原 Excel 格式。此轮看采集与传输，功能结果还需目视核对。
3. **SecPerf 与时延。** 确认云端详情和导出出现实测路径、时延起点及终点。若动作已执行但没有时延，在现场查看 S50 固件是否支持从测试助手包读取 `files/secperf/secperf.log`，以及本轮是否产生了可匹配的目标动作。录屏正常不能替代 SecPerf 验证。
4. **较大证据与任务控制。** 选择多轮用例生成一条超过 10 MiB 的实际录屏，回看该文件，核对无截断或哈希失败。再测暂停、继续、停止和非成功用例重跑。运行中查看现场 `run.log` 与云端任务状态，记录较慢网络下停止的回执时间。
5. **启用模型与语音。** 用同一条用例打开模型评判，检查有逐轮判分理由。再关闭文字接口，测唤醒录音、实际外放、ASR 和 SecPerf。分别确认稳定后再跑整表。
6. **重启验证。** 在无任务时重启服务，确认之前上传的评测集、模型配置、唤醒录音和历史报告仍可查看。

## 6. 排障、恢复和备份

| 现象 | 检查 |
| --- | --- |
| 云端有任务，一直显示排队 | 检查现场 Agent 和 S50 连接、443、证书、Agent ID 与令牌。另一个活动任务也会让新任务继续排队。 |
| `401` 或浏览器提交返回 `403` | Agent 的 Bearer 和网页 Basic 凭据是两套。确认代理保留认证头，`ECHO_EVAL_PUBLIC_ORIGIN` 与浏览器地址一致。 |
| 大录屏上传 `409` 或 `413` | 对照 Next 日志是否有 `Request body exceeded`，确认实际运行版本、代理请求体限制和应用文件上限。大于 256 MiB 的单件证据保留在现场，详情会标记。 |
| 模型 `400`、`413`、`502` 或 `504` | 查请求体限制、Base URL、模型是否支持图片、密钥、云主机出网和代理超时。模型代理应用侧约 125 秒截止，并限制单次请求为 24 MiB。 |
| 界面显示的等待或唤醒设置未生效 | 检查当前用例在现场工作目录下的 `device.json` 与现场 `configs/device.yaml`。使用开测页显式覆盖需要验证的参数。 |
| Agent 退出后任务仍运行 | 确认旧 Agent 和评测子进程都已退出。正常结束后只差上传，按原命令重启即可续传。若进程在执行阶段异常退出，用相同工作目录重启并加 `--recover-interrupted`，回传已完成用例可恢复的证据，并将任务标记为已停止。 |

现场每次运行的工作目录默认为 `artifacts/agent/<任务ID>/<尝试次数>/`，其中 `run.log` 可用于排查。删除云端历史任务会清理云端证据，现场副本按现场的数据保留周期管理。

云端在项目目录的 `artifacts` 下保存评测集、任务、证据和网页配置，在 `assets/tts_library` 保存预合成语音。升级前等活动任务结束，停止现场 Agent 和云端服务，再备份数据、`.env` 和当前发布物。备份含启动及模型凭据，按项目密钥的访问级别保存。

```bash
umask 077
backup="echo-eval-data-$(date +%F-%H%M%S).tar.gz"
tar -czf "$backup" .env artifacts assets/tts_library
tar -tzf "$backup" >/dev/null
```

升级时在原项目目录拉取新代码并运行 `sh ./start-cloud.sh`。回滚时可切回上一版原生启动的发布物，继续使用同一项目路径下的数据。

## 本次验证范围

在 Windows 隔离环境用升级后的生产构建验证了 Basic 登录、任务领取和 Agent Bearer 鉴权。12 MiB 模拟模型请求、64 MiB 证据上传以及约 12.1 MiB 唤醒录音上传均成功，匿名控制台和 Agent API 返回 `401`。Agent、SecPerf、导出和应用清理相关的 15 个测试通过。

实际服务器上的 HTTPS 入站、真实模型网关和现场 S50 需按第 5 节验收。
