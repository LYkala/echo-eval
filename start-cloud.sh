#!/bin/sh
set -eu

cd "$(dirname "$0")"
project_root=$(pwd -P)
umask 077

public_mode=
public_ip=
if [ "$#" -gt 0 ]; then
    if [ "$#" -ne 2 ] || [ -z "$2" ]; then
        printf '%s\n' 'Usage: ./start-cloud.sh [--public-https PUBLIC_IPV4 | --public-http PUBLIC_IPV4]' >&2
        exit 2
    fi
    case "$1" in
        --public-https) public_mode=https ;;
        --public-http) public_mode=http ;;
        *) printf '%s\n' 'Unknown option. Use --public-https or --public-http.' >&2; exit 2 ;;
    esac
    public_ip=$2
fi

if ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' >/dev/null 2>&1; then
    printf '%s\n' 'Python 3.9 or newer is required. On Huawei Cloud EulerOS 2.0, install python3-pip.' >&2
    exit 1
fi

if ! node -e 'process.exit(Number(process.versions.node.split(".")[0]) < 22 ? 1 : 0)' >/dev/null 2>&1 ||
   ! command -v npm >/dev/null 2>&1; then
    node_version=v22.23.5
    case "$(uname -m)" in
        x86_64)
            node_arch=x64
            node_sha=c54118104acc524633b5abe106bbf44a53126ec8b4e5fa105cb92b5d7de8a1a1
            ;;
        aarch64)
            node_arch=arm64
            node_sha=8bd3dc69eee8f3f226315a80d7d1d4faccf217a4c8fae500168ac2e38f3bdba3
            ;;
        *)
            printf '%s\n' 'Install Node.js 22 or newer with npm for this architecture.' >&2
            exit 1
            ;;
    esac
    node_name="node-$node_version-linux-$node_arch"
    node_dir="$project_root/.runtime/$node_name"
    if [ ! -x "$node_dir/bin/node" ]; then
        mkdir -p "$project_root/.runtime"
        (
            download_dir=$(mktemp -d "$project_root/.runtime/.node-download.XXXXXX")
            trap 'rm -rf -- "$download_dir"' EXIT
            cd "$download_dir"
            archive="$node_name.tar.gz"
            curl -fsSL --retry 2 "https://nodejs.org/dist/$node_version/$archive" -o "$archive"
            printf '%s  %s\n' "$node_sha" "$archive" | sha256sum -c -
            tar -xzf "$archive"
            mv -T "$node_name" "$node_dir"
        )
    fi
    export PATH="$node_dir/bin:$PATH"
fi

if [ ! -f .env ]; then
    web_port=${ECHO_EVAL_WEB_PORT:-8780}
    origin=${ECHO_EVAL_PUBLIC_ORIGIN:-http://127.0.0.1:$web_port}
    if (
        set -C
        printf '%s\n' \
            'ECHO_EVAL_WEB_USER=admin' \
            'ECHO_EVAL_WEB_PASSWORD=123456' \
            "ECHO_EVAL_WEB_PORT=$web_port" \
            "ECHO_EVAL_PUBLIC_ORIGIN=$origin" > .env
    ); then
        printf '%s\n' 'Default administrator: admin / 123456'
        printf '%s\n' 'After signing in, open System settings > Site Agent to generate the Agent token.'
    elif [ ! -f .env ]; then
        exit 1
    fi
fi

launch_config=$(node --env-file=.env -e '
    const port = process.env.ECHO_EVAL_WEB_PORT || "8780";
    const httpsIp = process.env.ECHO_EVAL_PUBLIC_HTTPS_IP || "";
    const httpIp = process.env.ECHO_EVAL_PUBLIC_HTTP_IP || "";
    const mode = process.argv[1] || (httpsIp ? "https" : httpIp ? "http" : "");
    const publicIp = process.argv[2] || (mode === "https" ? httpsIp : httpIp);
    if (!/^\d+$/.test(port) || Number(port) < 1 || Number(port) > 65535) {
        console.error("ECHO_EVAL_WEB_PORT must be between 1 and 65535.");
        process.exit(1);
    }
    if (publicIp && !require("node:net").isIPv4(publicIp)) {
        console.error("Use an IPv4 address for public HTTP or HTTPS.");
        process.exit(2);
    }
    const user = process.env.ECHO_EVAL_WEB_USER || "";
    const password = process.env.ECHO_EVAL_WEB_PASSWORD || "";
    const defaultLogin = user === "admin" && password === "123456";
    if (!user || (!defaultLogin && password.length < 16)) {
        console.error("Set admin / 123456 or a custom account with a password of at least 16 characters in .env.");
        process.exit(1);
    }
    process.stdout.write(`${mode}:${Number(port)}:${publicIp}`);
' -- "$public_mode" "$public_ip")
public_mode=${launch_config%%:*}
launch_config=${launch_config#*:}
port=${launch_config%%:*}
public_ip=${launch_config#*:}

bind_host=127.0.0.1
if [ "$public_mode" = http ]; then
    bind_host=0.0.0.0
    public_origin="http://$public_ip"
    if [ "$port" != 80 ]; then
        public_origin="$public_origin:$port"
    fi
    export ECHO_EVAL_PUBLIC_ORIGIN="$public_origin"
elif [ "$public_mode" = https ]; then
    if [ "$port" = 80 ] || [ "$port" = 443 ]; then
        printf '%s\n' 'Set ECHO_EVAL_WEB_PORT to a port other than 80 or 443 for public HTTPS.' >&2
        exit 2
    fi
    export ECHO_EVAL_PUBLIC_ORIGIN="https://$public_ip"
    export ECHO_EVAL_PUBLIC_IP="$public_ip" ECHO_EVAL_WEB_PORT="$port" ECHO_EVAL_CADDY_ADMIN=off
fi

export ECHO_EVAL_PYTHON="$project_root/.venv/bin/python"
mkdir -p artifacts assets/tts_library
if [ ! -x "$ECHO_EVAL_PYTHON" ]; then
    python3 -m venv .venv
fi
if ! "$ECHO_EVAL_PYTHON" -c 'import edge_tts, openpyxl, yaml' >/dev/null 2>&1; then
    "$ECHO_EVAL_PYTHON" -m pip install 'edge-tts>=7.0.0' 'openpyxl>=3.1' 'PyYAML>=6.0'
fi

cd web
if [ ! -x node_modules/.bin/next ] || ! cmp -s package-lock.json node_modules/.echo-eval-lock.json; then
    npm ci --include=dev --no-fund --no-audit
    cp package-lock.json node_modules/.echo-eval-lock.json
fi
npm run build

if [ "$public_mode" = http ]; then
    printf 'Public HTTP URL: %s\n' "$ECHO_EVAL_PUBLIC_ORIGIN"
    printf '%s\n' 'Web and Agent use this URL. Limit access to trusted source addresses because HTTP is unencrypted.' >&2
fi
export ECHO_EVAL_MODE=cloud ECHO_EVAL_ROOT="$project_root" PORT="$port" PYTHONDONTWRITEBYTECODE=1
if [ "$public_mode" != https ]; then
    exec node --env-file="$project_root/.env" node_modules/next/dist/bin/next start -H "$bind_host" -p "$port"
fi

caddyfile="$project_root/configs/Caddyfile.public-ip"
if command -v caddy >/dev/null 2>&1 && caddy adapt --config "$caddyfile" --adapter caddyfile >/dev/null 2>&1; then
    caddy_bin=$(command -v caddy)
else
    caddy_version=2.11.9
    case "$(uname -m)" in
        x86_64)
            caddy_arch=amd64
            caddy_sha=5b8cb7faf8726a2028ad96a66e54e6e81e8f361bc6175e5d22bbd997cc5177fb
            ;;
        aarch64)
            caddy_arch=arm64
            caddy_sha=5e377cff994fc9362a6fcf695c53f226cfca3a3ef85bd3a3687cf252d6310165
            ;;
        *)
            printf '%s\n' 'Install a Caddy release with ACME profile support for this architecture.' >&2
            exit 1
            ;;
    esac
    caddy_dir="$project_root/.runtime/caddy-$caddy_version-$caddy_arch"
    caddy_bin="$caddy_dir/caddy"
    if [ ! -x "$caddy_bin" ]; then
        mkdir -p "$caddy_dir"
        (
            archive="caddy_${caddy_version}_linux_${caddy_arch}.tar.gz"
            download_dir=$(mktemp -d "$caddy_dir/.download.XXXXXX")
            trap 'rm -f -- "$download_dir/$archive" "$download_dir/caddy"; rmdir -- "$download_dir"' EXIT
            cd "$download_dir"
            curl -fsSL --retry 2 --connect-timeout 15 "https://github.com/caddyserver/caddy/releases/download/v$caddy_version/$archive" -o "$archive"
            printf '%s  %s\n' "$caddy_sha" "$archive" | sha256sum -c -
            tar -xzf "$archive" caddy
            chmod 0755 caddy
            mv -f -- caddy "$caddy_bin"
        )
    fi
fi

proxy_pid=
web_pid=
stop_services() {
    [ -z "$web_pid" ] || kill "$web_pid" 2>/dev/null || :
    [ -z "$proxy_pid" ] || kill "$proxy_pid" 2>/dev/null || :
    [ -z "$web_pid" ] || wait "$web_pid" 2>/dev/null || :
    [ -z "$proxy_pid" ] || wait "$proxy_pid" 2>/dev/null || :
}
trap stop_services EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP
printf 'Starting public HTTPS at %s. Allow TCP 80 for certificate validation and TCP 443 for clients.\n' "$ECHO_EVAL_PUBLIC_ORIGIN"
XDG_DATA_HOME="$project_root/.runtime/caddy-data" "$caddy_bin" run --config "$caddyfile" --adapter caddyfile &
proxy_pid=$!
node --env-file="$project_root/.env" node_modules/next/dist/bin/next start -H "$bind_host" -p "$port" &
web_pid=$!

while kill -0 "$web_pid" 2>/dev/null && kill -0 "$proxy_pid" 2>/dev/null; do
    sleep 1
done
if ! kill -0 "$proxy_pid" 2>/dev/null; then
    printf '%s\n' 'Caddy exited. Check the log above and confirm ports 80 and 443 are available.' >&2
    exit 1
fi
wait "$web_pid"
