"""Android audio volume and screen brightness readback and setup."""
from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass
from typing import Any

from echo_eval.device.adb import AdbClient, AdbError

BRIGHTNESS_MAX = 255
_VOLUME_COMMANDS = ("cmd media_session volume", "media volume")
SYSTEM_STREAM = 1
MEDIA_STREAM = 3
_VOLUME_READOUT = re.compile(r"volume is\s+(\d+)\s+in range\s+\[(\d+)\s*\.\.\s*(\d+)\]", re.I)
_STREAM_HEADER = re.compile(r"(?m)^\s*-\s+(STREAM_[A-Z_]+)\s*:\s*$")


@dataclass(frozen=True)
class MediaVolume:
    index: int
    minimum: int
    maximum: int
    muted: bool | None = None
    other_streams: dict[str, str] | None = None


def percentage_index(percent: float, minimum: int, maximum: int) -> int:
    scaled = minimum + (maximum - minimum) * percent / 100
    return min(maximum, max(minimum, math.floor(scaled + 0.5)))


def _command_output(adb: AdbClient, command: str) -> str:
    proc = adb.shell(command, timeout=8)
    output = f"{proc.stdout or ''}\n{proc.stderr or ''}".strip()
    if re.search(r"(?im)^\s*(?:\[e\]|error:|exception|securityexception)", output):
        raise AdbError(f"{command}: {output[:250]}")
    return output


def _read_volume(adb: AdbClient, stream: int) -> MediaVolume:
    errors = []
    for prefix in _VOLUME_COMMANDS:
        command = f"{prefix} --stream {stream} --get"
        try:
            output = _command_output(adb, command)
            match = _VOLUME_READOUT.search(output)
            if not match:
                raise AdbError(f"无法解析音量档位: {output[:250]}")
            index, minimum, maximum = map(int, match.groups())
            if not (0 <= minimum <= maximum and 0 <= index <= maximum):
                raise AdbError("Android 返回的音量档位不合法")
            return MediaVolume(index, minimum, maximum)
        except AdbError as exc:
            errors.append(str(exc))
    raise AdbError(f"读取音频流 {stream} 音量失败: " + " / ".join(errors))


def _audio_stream_details(adb: AdbClient) -> dict[str, tuple[str, bool | None]]:
    try:
        audio = _command_output(adb, "dumpsys audio")
    except AdbError:
        return {}
    headers = list(_STREAM_HEADER.finditer(audio))
    details = {}
    for i, header in enumerate(headers):
        end = headers[i + 1].start() if i + 1 < len(headers) else len(audio)
        block = audio[header.end():end]
        flag = re.search(r"(?im)^\s*Muted\s*:\s*(true|false)", block)
        levels = re.search(r"(?im)^\s*Current\s*:\s*(.+)$", block)
        details[header[1]] = (levels[1].strip() if levels else "", flag[1].lower() == "true" if flag else None)
    return details


def read_media_volume(adb: AdbClient, *, include_streams: bool = False) -> MediaVolume:
    volume = _read_volume(adb, MEDIA_STREAM)
    if not include_streams:
        return volume
    details = _audio_stream_details(adb)
    other = {
        name: levels + (f" muted={str(muted).lower()}" if muted is not None else "")
        for name, (levels, muted) in details.items()
        if name != "STREAM_MUSIC" and levels
    }
    return MediaVolume(volume.index, volume.minimum, volume.maximum, details.get("STREAM_MUSIC", ("", None))[1], other or None)


def _set_volume(adb: AdbClient, stream: int, index: int, label: str) -> str:
    errors = []
    for prefix in _VOLUME_COMMANDS:
        command = f"{prefix} --stream {stream} --set {int(index)}"
        try:
            _command_output(adb, command)
            if _read_volume(adb, stream).index == index:
                return command
            errors.append("设置后实际档位与目标不同")
        except AdbError as exc:
            errors.append(str(exc))
    raise AdbError(f"设置{label}音量至 {index} 失败: " + " / ".join(errors))


def set_media_volume(adb: AdbClient, index: int) -> str:
    return _set_volume(adb, MEDIA_STREAM, index, "媒体")


def set_system_volume(adb: AdbClient, index: int) -> str:
    return _set_volume(adb, SYSTEM_STREAM, index, "系统")


def read_brightness(adb: AdbClient) -> int:
    raw = _command_output(adb, "settings --user current get system screen_brightness")
    if not re.fullmatch(r"[0-9]+", raw) or not 0 <= int(raw) <= BRIGHTNESS_MAX:
        raise AdbError(f"系统亮度读数不在 0–{BRIGHTNESS_MAX}: {raw[:60]!r}")
    return int(raw)


def read_system_snapshot(adb: AdbClient) -> dict[str, Any]:
    """Read device state as evidence. A failed read leaves only that field unknown."""
    snapshot: dict[str, Any] = {"system_volume": None, "media_volume": None, "screen_brightness": None}
    details = _audio_stream_details(adb)
    for key, stream, name in (
        ("system_volume", SYSTEM_STREAM, "STREAM_SYSTEM"),
        ("media_volume", MEDIA_STREAM, "STREAM_MUSIC"),
    ):
        try:
            volume = _read_volume(adb, stream)
        except AdbError:
            continue
        span = volume.maximum - volume.minimum
        percent = round(100 * max(0, volume.index - volume.minimum) / span, 1) if span else None
        snapshot[key] = {**asdict(volume), "muted": details.get(name, ("", None))[1], "percent": percent}
    snapshot["other_audio_streams"] = {
        name: {"levels": levels, "muted": muted}
        for name, (levels, muted) in details.items()
        if name not in ("STREAM_SYSTEM", "STREAM_MUSIC") and levels
    }

    try:
        brightness = read_brightness(adb)
    except AdbError:
        pass
    else:
        snapshot["screen_brightness"] = {
            "value": brightness,
            "minimum": 0,
            "maximum": BRIGHTNESS_MAX,
            "percent": round(100 * brightness / BRIGHTNESS_MAX, 1),
        }
    return snapshot


def set_brightness(adb: AdbClient, percent: float) -> list[str]:
    target = percentage_index(percent, 0, BRIGHTNESS_MAX)
    commands = [
        "settings --user current put system screen_brightness_mode 0",
        f"settings --user current put system screen_brightness {target}",
    ]
    for command in commands:
        _command_output(adb, command)
    if abs(read_brightness(adb) - target) > 2:
        raise AdbError(f"设置后亮度与目标 {target}/{BRIGHTNESS_MAX} 不符")
    return commands
