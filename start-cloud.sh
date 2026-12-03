#!/bin/sh
set -eu

cd "$(dirname "$0")"
project_root=$(pwd -P)
umask 077

public_ip=
if [ "$#" -gt 0 ]; then
    if [ "$#" -ne 2 ] || [ "$1" != "--public-http" ] || [ -z "$2" ]; then
        printf '%s\n' 'Usage: ./start-cloud.sh [--public-http PUBLIC_IPV4]' >&2
        exit 2
    fi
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
    const publicIp = process.argv[1] || process.env.ECHO_EVAL_PUBLIC_HTTP_IP || "";
    if (!/^\d+$/.test(port) || Number(port) < 1 || Number(port) > 65535) {
        console.error("ECHO_EVAL_WEB_PORT must be between 1 and 65535.");
        process.exit(1);
    }
    if (publicIp && !require("node:net").isIPv4(publicIp)) {
        console.error("Set an IPv4 address in ECHO_EVAL_PUBLIC_HTTP_IP or pass one to --public-http.");
        process.exit(2);
    }
    const user = process.env.ECHO_EVAL_WEB_USER || "";
    const password = process.env.ECHO_EVAL_WEB_PASSWORD || "";
    const defaultLogin = user === "admin" && password === "123456";
    if (!user || (!defaultLogin && password.length < 16)) {
        console.error("Set admin / 123456 or a custom account with a password of at least 16 characters in .env.");
        process.exit(1);
    }
    process.stdout.write(`${Number(port)}:${publicIp}`);
' -- "$public_ip")
port=${launch_config%%:*}
public_ip=${launch_config#*:}

bind_host=127.0.0.1
if [ -n "$public_ip" ]; then
    bind_host=0.0.0.0
    public_origin="http://$public_ip"
    if [ "$port" != 80 ]; then
        public_origin="$public_origin:$port"
    fi
    export ECHO_EVAL_PUBLIC_ORIGIN="$public_origin"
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

if [ -n "$public_ip" ]; then
    printf 'Public HTTP URL: %s\n' "$ECHO_EVAL_PUBLIC_ORIGIN"
    printf '%s\n' 'HTTP does not encrypt browser credentials. Limit access to trusted source addresses.' >&2
fi
export ECHO_EVAL_MODE=cloud ECHO_EVAL_ROOT="$project_root" PORT="$port" PYTHONDONTWRITEBYTECODE=1
exec node --env-file="$project_root/.env" node_modules/next/dist/bin/next start -H "$bind_host" -p "$port"
