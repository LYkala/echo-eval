"""Small file-based control channel for a desktop-owned Agent process."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

RUNTIME_ROOT_ENV = "ECHO_EVAL_AGENT_RUNTIME_ROOT"
SESSION_ENV = "ECHO_EVAL_AGENT_DESKTOP_SESSION"


def stop_requested() -> bool:
    session = os.environ.get(SESSION_ENV)
    return bool(session and (Path(session) / "stop").is_file())


def check_stop() -> None:
    if stop_requested():
        raise KeyboardInterrupt


def publish_status(phase: str, message: str, *, cloud_connected: bool = False, device_ok: bool = False) -> None:
    session = os.environ.get(SESSION_ENV)
    if not session:
        return
    path = Path(session) / "status.json"
    temporary = path.with_suffix(".tmp")
    try:
        temporary.write_text(json.dumps({
            "phase": phase,
            "message": message,
            "cloud_connected": cloud_connected,
            "device_ok": device_ok,
        }, ensure_ascii=False), encoding="utf-8")
        temporary.replace(path)
    except OSError:
        # A status display must not interrupt an evaluation.
        pass


def wait_for_change(client, revision: int, timeout: float) -> None:
    if not os.environ.get(SESSION_ENV):
        client.wait_state(revision, timeout)
        return
    deadline = time.monotonic() + timeout
    while client.state()[0] == revision:
        check_stop()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        client.wait_state(revision, min(remaining, 0.25))
