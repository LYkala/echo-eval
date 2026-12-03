# Echo Eval 上云部署指南

当前代码支持单台 Linux 云主机、单个 Windows 现场 Agent 和一台 S50。浏览器和现场 Agent 通过 HTTPS 访问云端。Agent 主动领取任务，在现场通过局域网 ADB 控制 S50，负责语音外放、录屏、抽帧和读取 SecPerf。云端保存任务和证据，并代理视觉模型请求。

## 1. 上线前处理的问题

**当前副本可以在受限网络中做小文件联调。正式开放访问前，先处理下表中的访问控制和上传问题。**

| 优先级 | 检查结果 | 处理方式 |
| --- | --- | --- |
| 上线前 | 锁文件中的 Next.js 为 `15.5.12`。官方公告确认这个版本受 App Router 中间件鉴权绕过影响，控制台依赖中间件登录。 | 升级并锁定已修复版本。本文以验证过的 `15.5.29` 为例。门户访问限制在企业 VPN 或指定来源地址内。 |
| 上线前 | Next.js 默认缓存约 10 MiB 请求体。直连生产构建复现了 12 MiB 证据上传返回 `409`、12 MiB 模型请求返回 `400`，2 MiB 证据正常。HTTPS 代理放宽上限后，应用内仍可能截断。 | 从中间件匹配范围排除 `/api/agent` 及其子路径，保留这些路由自己的 Bearer 校验。控制台上传路径采用单独的请求体上限。 |
| 首轮联调前 | 云端保存的部分运行默认值只更新网页。实测修改步骤等待和唤醒开关，两项都未进入未手动改过参数的任务。Agent 会使用现场 YAML 补齐缺项。 | 试运行以现场 YAML 为准，开测时显式调整本次参数。长期修复是在创建任务时把云端有效运行参数整体快照下发，ADB 地址、工具路径和音频设备继续由现场配置。 |
| 运行限制 | Agent 在同一循环里上传证据和轮询任务。大录屏或慢链路会延迟暂停、停止回执，并可能暂时显示离线。当前只有一个活动任务，异常退出后它会占住队列。 | 试运行时先测有代表性的长视频，记录上传用时。异常退出按第 6 节恢复。正式长期运行宜把控制轮询与证据上传解耦。 |

依据：[Next.js 官方安全公告](https://github.com/vercel/next.js/security/advisories/GHSA-267c-6grr-h53f)、[v15.5.29 发布说明](https://github.com/vercel/next.js/releases/tag/v15.5.29)、[Next.js 15 请求体限制](https://nextjs.org/docs/15/pages/api-reference/config/next-config-js/middlewareClientMaxBodySize)。

### 上线候选代码的最小改动

在准备发布的上云源码中执行以下命令，随发布物一并保留更新后的 `web/package-lock.json`。

```bash
cd web
npm install --save-exact next@15.5.29
```

将 `web/src/middleware.ts` 的 matcher 改为下面的值。现有 Agent API 和模型代理的鉴权代码继续保留。

```ts
export const config = { matcher: ["/((?!api/agent(?:/|$)|_next/static|_next/image|favicon.ico).*)"] };
```

在 `web/next.config.ts` 的现有返回对象中增加 `experimental: { middlewareClientMaxBodySize: "25mb" }`，覆盖带表单封装的 20 MiB 唤醒录音。Agent 证据和模型请求分别仍由路由限制为 256 MiB 和 24 MiB。改完后在 `web` 目录执行 `npm run build`，再做第 5 节的上传和鉴权检查。

## 2. 准备发布物与云主机

- 云主机使用 Linux，例如 Ubuntu，安装 Docker Engine、Compose 插件与宿主机上的 Caddy。服务器需要能拉取镜像、安装构建依赖，并访问选用的视觉模型网关。启用云端预合成时，另外验证 Edge TTS 出网。 [Docker Engine 安装](https://docs.docker.com/engine/install/ubuntu/) · [Caddy 安装](https://caddyserver.com/docs/install)
- 建立一个站点域名，例如 `echo-eval.example.com`，设置 DNS 和证书。开放 HTTPS 给现场笔记本与平台操作者。`8780` 默认只监听云主机回环地址，S50 的无线 ADB 端口留在现场局域网。使用 Caddy 自动申请公网证书时，按所选挑战方式提供验证入口。 [Caddy 自动 HTTPS](https://caddyserver.com/docs/automatic-https)
- 发布代码使用 `D:\project\echo-eval-cloud`。保留 `web`、`src`、`scripts`、`cases`、基础 `assets`、`configs` 中的模板和包名映射，以及根目录的构建文件和 `.env.cloud.example`。跳过 `.env` 和 `web/.env*`、实际设备和模型配置、`artifacts`、`node_modules`、`.next*` 与本机预合成音频库。评测集和真实唤醒录音通过云端页面重新上传。
- 现场笔记本使用同一版本源码。云端只运行一个 Compose Web 副本。云端磁盘与现场工作目录都需容纳录屏，按一次代表性批跑的实际产物大小估算容量及保留期。

## 3. 启动云端

在云主机发布目录中创建 `.env`。用下列命令生成管理密码和 Agent 令牌，令牌需安全交付给现场。

```bash
umask 077
cp -n .env.cloud.example .env
openssl rand -hex 24
openssl rand -hex 32
chmod 600 .env
```

| `.env` 字段 | 配置 |
| --- | --- |
| `ECHO_EVAL_WEB_USER` | 控制台用户名，例如 `admin` |
| `ECHO_EVAL_WEB_PORT` | 云主机回环端口，可选，默认 `8780`。更改时同步更新反向代理上游或 SSH 隧道目标 |
| `ECHO_EVAL_WEB_PASSWORD` | 第一段随机值，至少 16 字符 |
| `ECHO_EVAL_AGENT_TOKEN` | 第二段随机值，至少 32 字符，现场使用同一个值 |
| `ECHO_EVAL_AGENT_ID` | 现场标识，默认 `s50-site`，与现场设置一致 |
| `ECHO_EVAL_PUBLIC_ORIGIN` | 浏览器访问地址，如 `https://echo-eval.example.com`，有自定义端口时包含端口，末尾不加 `/` |

在同一个 Compose 项目名下部署和升级，可持续使用原命名卷。`config --quiet` 校验配置而不输出解析后的密钥。 [Compose 配置命令](https://docs.docker.com/reference/cli/docker/compose/config)

```bash
docker compose -p echo-eval config --quiet
docker compose -p echo-eval up -d --build
docker compose -p echo-eval ps
docker compose -p echo-eval logs --tail=80 echo-eval
curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8780/api/ping
curl -fsS -u admin http://127.0.0.1:8780/api/ping
docker compose -p echo-eval exec -T echo-eval sh -c 'test -w /app/artifacts && test -w /app/assets/tts_library'
```

第一条 `curl` 预期返回 `401`。第二条会提示输入管理密码，预期返回 `ok: true` 和 `hostRole: cloud_control_plane`。云端 Web 默认把宿主机 `8780` 映射到容器 `59371`。

通过 SSH 隧道调试时，将 `.env` 的 `ECHO_EVAL_PUBLIC_ORIGIN` 设为 `http://127.0.0.1:8780`。在电脑上运行 `ssh -N -L 8780:127.0.0.1:8780 用户名@云服务器IP`，再访问 `http://127.0.0.1:8780`。

在 `/etc/caddy/Caddyfile` 加入站点块，将域名改成实际使用的值。示例以可支持 `request_body` 的 Caddy 为前提。现有代理也可使用，需透传 `Authorization`，允许 256 MiB 证据上传，并给模型请求留出至少 125 秒。 [Caddy 请求体配置](https://caddyserver.com/docs/caddyfile/directives/request_body) · [Caddy 反向代理配置](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy)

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

现场 HTTPS 探测预期返回 `401`，表示已连到需要认证的控制台。「环境检查」中的 S50 在线状态取自 Agent 上报，录屏、音频和 SecPerf 仍需通过实际任务验证。首次连接时在 S50 上允许这台笔记本进行无线调试。需要界面预置回放时，先把同一份评测集下载到现场，用现场 CLI 校准。若校准命令也启用模型，需为这条独立命令配置现场模型凭据。 [校准命令](PHASE4_RUN.md)

## 5. 依次做验收

1. **认证和网络。** 从现场打开 HTTPS 地址，确认浏览器可登录，没有证书提示。匿名访问 `/api/ping` 和 `/api/agent` 应返回 `401`，正常 Agent 启动后网页应显示设备已连接。
2. **单条文字用例。** 上传一份最小评测集，选择一个明确支持的动作，例如调大音量。勾选「使用 S50 文字接口（ADB）」，首轮关闭「开启模型评判秒控结果」，确认任务从待执行变为完成，并能播放录屏、打开截图、导出原 Excel 格式。此轮看采集与传输，功能结果还需目视核对。
3. **SecPerf 与时延。** 确认云端详情和导出出现实测路径、时延起点及终点。若动作已执行但没有时延，在现场查看 S50 固件是否支持从测试助手包读取 `files/secperf/secperf.log`，以及本轮是否产生了可匹配的目标动作。录屏正常不能替代 SecPerf 验证。
4. **较大证据与任务控制。** 选择多轮用例生成一条超过 10 MiB 的实际录屏，回看该文件，核对无截断或哈希失败。再测暂停、继续、停止和非成功用例重跑。运行中查看现场 `run.log` 与云端任务状态，记录较慢网络下停止的回执时间。
5. **启用模型与语音。** 用同一条用例打开模型评判，检查有逐轮判分理由。再关闭文字接口，测唤醒录音、实际外放、ASR 和 SecPerf。分别确认稳定后再跑整表。
6. **重启验证。** 在无任务时重建容器一次，确认之前上传的评测集、模型配置、唤醒录音和历史报告仍可查看。

## 6. 排障、恢复和备份

| 现象 | 检查 |
| --- | --- |
| 云端有任务，一直显示排队 | 检查现场 Agent 和 S50 连接、443、证书、Agent ID 与令牌。另一个活动任务也会让新任务继续排队。 |
| `401` 或浏览器提交返回 `403` | Agent 的 Bearer 和网页 Basic 凭据是两套。确认代理保留认证头，`ECHO_EVAL_PUBLIC_ORIGIN` 与浏览器地址一致。 |
| 大录屏上传 `409` 或 `413` | 对照 Next 日志是否有 `Request body exceeded`，检查实际运行版本是否包含第 1 节修复，确认代理和应用文件限制。大于 256 MiB 的单件证据保留在现场，详情会标记。 |
| 模型 `400`、`413`、`502` 或 `504` | 查请求体限制、Base URL、模型是否支持图片、密钥、云主机出网和代理超时。模型代理应用侧约 125 秒截止，并限制单次请求为 24 MiB。 |
| 界面显示的等待或唤醒设置未生效 | 检查当前用例在现场工作目录下的 `device.json` 与现场 `configs/device.yaml`。使用开测页显式覆盖需要验证的参数。 |
| Agent 退出后任务仍运行 | 确认旧 Agent 和评测子进程都已退出。正常结束后只差上传，按原命令重启即可续传。若进程在执行阶段异常退出，用相同工作目录重启并加 `--recover-interrupted`，回传已完成用例可恢复的证据，并将任务标记为已停止。 |

现场每次运行的工作目录默认为 `artifacts/agent/<任务ID>/<尝试次数>/`，其中 `run.log` 可用于排查。删除云端历史任务会清理云端证据，现场副本按现场的数据保留周期管理。

云端有两个命名卷，`artifacts` 存评测集、任务、录屏、唤醒录音和配置，`speech` 存预合成语音。升级前等活动任务结束，暂停现场 Agent 和网页写入，备份两卷、`.env` 和当前发布物。下列命令在云容器运行、任务空闲时备份两卷中的内容。备份中包含模型凭据，按项目密钥的访问级别保存。 [Docker 命名卷说明](https://docs.docker.com/engine/storage/volumes/)

```bash
umask 077
backup="echo-eval-data-$(date +%F-%H%M%S).tar.gz"
docker compose -p echo-eval exec -T echo-eval tar -C /app -czf - artifacts assets/tts_library > "$backup"
tar -tzf "$backup" >/dev/null
```

升级时用同一个 Compose 项目名和命名卷重新构建，云端与现场代码一起更新。回滚可用上一版发布物重建，同样挂载原卷。常规重启或升级不要执行 `docker compose down -v`，该参数会删除命名卷。

## 本次验证范围

在 Windows 隔离环境用当前生产构建验证了 Basic 登录、任务领取和默认值下发差异，并复现了请求体截断。另在临时副本应用第 1 节改动后，生产构建通过，12 MiB 模拟模型请求、64 MiB 证据上传以及约 12.1 MiB 唤醒录音上传均成功，匿名控制台和 Agent API 仍返回 `401`。Agent、SecPerf、导出和应用清理相关的 15 个测试通过。

本次仓库变更只涉及指南，发布前需把第 1 节改动应用到所部署的代码。实际 Linux Docker 镜像、HTTPS 入站、真实模型网关和现场 S50 需按第 5 节验收。
