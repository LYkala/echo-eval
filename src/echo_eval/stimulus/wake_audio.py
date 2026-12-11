"""Real wake-word recordings shared by the Web console and the runner."""
from __future__ import annotations

import json
import random
import os
import re
import shutil
import subprocess
from pathlib import Path

from echo_eval.capture.frames import resolve_ffmpeg
from echo_eval.config import REPO_ROOT
from echo_eval.stimulus.tts import TtsError, wav_duration_sec


WAKE_AUDIO_DIR = Path(os.environ.get("ECHO_EVAL_WAKE_DIR") or REPO_ROOT / "artifacts" / "web" / "wake-audio")


class WakeRecordingUnavailable(TtsError):
    """No uploaded wake audio is available to copy."""


def available_wake_audio(root: Path | None = None) -> list[Path]:
    root = root if root is not None else WAKE_AUDIO_DIR
    return [
        p for p in root.glob("*/recording.wav")
        if re.fullmatch(r"[a-f0-9-]{36}", p.parent.name) and p.is_file()
    ]


def require_wake_audio() -> None:
    if not available_wake_audio():
        raise TtsError("尚无唤醒录音，请在「唤醒语音管理」上传录音，或关闭用例前唤醒")


def select_wake_audio(out: Path, *, root: Path | None = None) -> dict:
    candidates = available_wake_audio(root)
    random.shuffle(candidates)
    for recording in candidates:
        try:
            shutil.copyfile(recording, out)
        except FileNotFoundError:
            continue  # The operator removed this recording before playback.
        duration = wav_duration_sec(out)
        try:
            name = json.loads(recording.with_name("meta.json").read_text(encoding="utf-8"))["name"]
        except (OSError, ValueError, TypeError, KeyError):
            name = recording.parent.name
        return {"id": recording.parent.name, "name": name, "path": str(out), "duration_sec": duration}
    raise WakeRecordingUnavailable("尚无可用的已上传唤醒录音")


def prepare_wake_audio(source: Path, out: Path, *, ffmpeg_path: str = "") -> float:
    process = subprocess.run(
        [
            resolve_ffmpeg(ffmpeg_path), "-y", "-nostdin", "-loglevel", "error",
            "-i", str(source), "-map", "0:a:0", "-t", "61", "-ac", "1", "-ar",
            "16000", "-c:a", "pcm_s16le", str(out),
        ],
        capture_output=True, text=True, timeout=30, check=False,
    )
    if process.returncode:
        raise TtsError("无法解码唤醒录音: " + process.stderr.strip()[-300:])
    duration = wav_duration_sec(out)
    if not 0 < duration <= 60:
        raise TtsError("录音时长须在 0–60 秒之间")
    return round(duration, 3)
