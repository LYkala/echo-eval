#!/bin/sh
set -eu

cd "$(dirname "$0")"
if ! docker compose version >/dev/null 2>&1; then
    printf '%s\n' 'Docker Engine and the Compose plugin are required.' >&2
    exit 1
fi

if [ ! -f .env ]; then
    umask 077
    web_port=${ECHO_EVAL_WEB_PORT:-8780}
    origin=${ECHO_EVAL_PUBLIC_ORIGIN:-http://127.0.0.1:$web_port}
    password=$(od -An -N24 -tx1 /dev/urandom | tr -d '[:space:]')
    if [ "${#password}" -ne 48 ]; then
        printf '%s\n' 'Could not generate the initial administrator password.' >&2
        exit 1
    fi
    if (
        set -C
        printf '%s\n' \
            'ECHO_EVAL_WEB_USER=admin' \
            "ECHO_EVAL_WEB_PASSWORD=$password" \
            "ECHO_EVAL_WEB_PORT=$web_port" \
            "ECHO_EVAL_PUBLIC_ORIGIN=$origin" > .env
    ); then
        printf 'Initial administrator: admin\nInitial password: %s\nConsole URL: %s\n' "$password" "$origin"
        printf '%s\n' 'After signing in, open System settings > Site Agent to generate the Agent token.'
    elif [ ! -f .env ]; then
        exit 1
    fi
fi

docker compose -p echo-eval config --quiet
docker compose -p echo-eval up -d --build
