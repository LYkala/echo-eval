"""Non-disruptive environment checks using the running site Agent's config."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TypedDict

from echo_eval.capture.frames import FrameExtractError, resolve_ffmpeg
from echo_eval.capture.scrcpy_record import ScrcpyError, _resolve_ffprobe, resolve_scrcpy_bin
from echo_eval.config import TtsConfig, load_config
from echo_eval.device.adb import AdbClient, AdbError
from echo_eval.stimulus.audio import _resolve_ffplay

PROBE_TIMEOUT = 4


class CheckItem(TypedDict):
    key: str
    label: str
    ok: bool
    detail: str
    required: bool


@dataclass
class EnvironmentReport:
    items: list[CheckItem]
    ready_serial: str | None = None


def _public_detail(detail: str) -> str:
    agent_token = os.environ.get("ECHO_EVAL_AGENT_TOKEN")
    if agent_token:
        detail = detail.replace(agent_token, "[已隐藏]")
    return " ".join(detail.split())[:400]


def _probe_program(program: str | None, *args: str) -> tuple[bool, str]:
    if not program:
        return False, "未找到可执行文件"
    try:
        result = subprocess.run([program, *args], stdin=subprocess.DEVNULL, capture_output=True,
                                text=True, encoding="utf-8", errors="replace", timeout=PROBE_TIMEOUT,
                                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    except subprocess.TimeoutExpired:
        return False, f"{Path(program).name} 检查超时（{PROBE_TIMEOUT} 秒）"
    except OSError as error:
        return False, f"无法启动 {program}：{error}"
    output = (result.stdout if result.returncode == 0 else result.stderr or result.stdout).strip()
    first_line = output.splitlines()[0] if output else ""
    if result.returncode != 0:
        return False, first_line or f"{Path(program).name} 退出码 {result.returncode}"
    return True, first_line or str(program)


def _playback_capability(ffmpeg_path: str) -> tuple[bool, str]:
    ffplay = _resolve_ffplay(ffmpeg_path)
    if ffplay:
        return _probe_program(ffplay, "-version")
    if sys.platform == "win32":
        try:
            import winsound
        except ImportError:
            return False, "未找到 ffplay 或 Windows winsound"
        return callable(getattr(winsound, "PlaySound", None)), "Windows winsound（PCM WAV）"
    return False, "未找到 ffplay"


def _tts_capability(config: TtsConfig) -> tuple[bool, str]:
    if config.backend == "edge":
        try:
            import edge_tts
        except ImportError:
            return False, "未安装 edge-tts"
        version = getattr(edge_tts, "__version__", "")
        return True, f"edge-tts {version} 已安装，音色 {config.voice}；未发起在线合成"
    if config.backend == "sapi":
        if sys.platform != "win32":
            return False, "Windows SAPI 仅在 Windows 上可用"
        ok, detail = _probe_program(shutil.which("powershell"), "-NoProfile", "-NonInteractive", "-Command",
                                    "$ErrorActionPreference='Stop'; Add-Type -AssemblyName System.Speech; "
                                    "$voice=New-Object System.Speech.Synthesis.SpeechSynthesizer; $voice.Dispose()")
        return ok, "Windows SAPI 可初始化；未合成或播放语音" if ok else detail
    if config.backend == "file":
        path = Path(config.lookup_dir) if config.lookup_dir else None
        return bool(path and path.is_dir()), "已检查本地语音目录，未核对逐条用例的 WAV"
    return False, f"当前 Agent 无法使用 TTS 后端 {config.backend}"


def inspect_agent_environment(config_path: Path) -> EnvironmentReport:
    report = EnvironmentReport([])

    def add(key: str, label: str, ok: bool, detail: str, *, required: bool = True) -> None:
        report.items.append(CheckItem(key=key, label=label, ok=ok, detail=_public_detail(detail), required=required))

    add("python", "Agent Python 运行环境", True, f"Python {sys.version.split()[0]}")
    try:
        cfg = load_config(config_path)
    except Exception as error:
        add("config", "现场设备配置", False, f"无法读取 {config_path.name}（{type(error).__name__}）")
        return report
    add("config", "现场设备配置", True, f"已读取当前 Agent 的 {config_path.name} 配置")

    # Keep the executable check independent of serial parsing and device presence.
    adb = None
    try:
        adb = AdbClient("", adb_path=cfg.adb.adb_path)
        version = adb.run(["version"], timeout=PROBE_TIMEOUT).stdout.splitlines()
        add("adb", "ADB", bool(version), f"{adb.adb_bin} · {version[0]}" if version else "ADB 未返回版本")
    except (AdbError, OSError) as error:
        add("adb", "ADB", False, str(error))

    try:
        serial = cfg.adb.resolved_serial
        if adb is None:
            add("device", "S50 ADB 状态", False, "ADB 不可用，无法检查配置的 S50")
        else:
            result = adb.run(["-s", serial, "get-state"], check=False, timeout=PROBE_TIMEOUT)
            device_state = (result.stdout or result.stderr).strip()
            if result.returncode == 0 and device_state == "device":
                report.ready_serial = serial
            add("device", "S50 ADB 状态", report.ready_serial is not None,
                f"{serial} · {device_state or '未连接'}")
    except (AdbError, OSError, ValueError) as error:
        add("device", "S50 ADB 状态", False, str(error))

    ffmpeg_path = cfg.capture.ffmpeg_path
    try:
        ffmpeg = resolve_ffmpeg(ffmpeg_path)
        ffmpeg_ok, detail = _probe_program(ffmpeg, "-version")
    except FrameExtractError as error:
        ffmpeg_ok = False
        detail = ("未找到 FFmpeg。请在现场 Agent 的「显示工具路径」或配置 capture.ffmpeg_path 中填写 "
                  "ffmpeg.exe 的完整路径，重启 Agent 后重新检查。") if sys.platform == "win32" else str(error)
    add("ffmpeg", "FFmpeg", ffmpeg_ok, detail)
    ffprobe = _resolve_ffprobe(ffmpeg_path)
    ffprobe_ok, detail = _probe_program(ffprobe, "-version")
    if not ffprobe and sys.platform == "win32":
        detail = "未找到 ffprobe.exe。请确认它与 Agent 中配置的 ffmpeg.exe 在同一目录，或在 Windows PATH 中。"
    add("ffprobe", "FFprobe", ffprobe_ok, detail,
        required=cfg.capture.use_scrcpy and cfg.capture.scrcpy_require_audio)

    if cfg.capture.use_scrcpy:
        try:
            scrcpy = resolve_scrcpy_bin(cfg.capture.scrcpy_path)
            ok, detail = _probe_program(scrcpy, "--version")
        except ScrcpyError as error:
            ok, detail = False, str(error)
        add("scrcpy", "scrcpy 带声录屏", ok, f"{detail}；未启动设备录屏")
    elif adb is not None and report.ready_serial:
        try:
            result = adb.run(["-s", report.ready_serial, "shell", "command -v screenrecord || which screenrecord"],
                             check=False, timeout=PROBE_TIMEOUT)
            ok = result.returncode == 0 and "screenrecord" in result.stdout
            detail = "S50 提供 screenrecord（无声录屏）；未启动录屏" if ok else "S50 未提供 screenrecord"
        except (AdbError, OSError) as error:
            ok, detail = False, str(error)
        add("screenrecord", "ADB 录屏", ok, detail)
    else:
        add("screenrecord", "ADB 录屏", False, "S50 未就绪，无法检查 screenrecord")

    voice_mode = not cfg.run.use_text_interface
    ok, detail = _playback_capability(ffmpeg_path)
    add("audio", "笔记本音频播放", ok, f"{detail}；仅检查播放组件，未实际外放", required=voice_mode)
    ok, detail = _tts_capability(cfg.tts)
    add("tts", "语音合成", ok, detail, required=voice_mode)
    if not cfg.mos.enabled:
        ok, detail = True, "当前配置未启用 MOS"
    elif cfg.mos.source == "video" or (cfg.mos.source == "auto" and cfg.capture.use_scrcpy):
        ok = cfg.capture.use_scrcpy and ffprobe_ok
        detail = "检查从 scrcpy 录屏抽取音轨所需的 FFprobe"
    else:
        ok, detail = ffmpeg_ok, "检查主机拾音所需的 FFmpeg"
    add("mos", "MOS 拾音", ok, f"{detail}；未录制麦克风或设备音频", required=False)
    return report
