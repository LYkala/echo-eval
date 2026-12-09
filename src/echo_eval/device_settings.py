"""Read and update the device defaults exposed by the web console."""
from __future__ import annotations

import json
import math
import sys
import tempfile
from pathlib import Path
from typing import Any

from echo_eval import config

_POSITIVE_FIELDS = {
    "adb.connect_timeout_sec", "capture.duration_sec", "capture.scrcpy_max_size",
    "run.judge_parallel", "precondition.max_retries", "asr.interval_sec",
    "asr.window_sec", "asr.early_stop_stable_frames", "latency.fps",
    "latency.window_sec", "mos.window_sec",
}
_CHOICES = {
    "capture.backend": {"scrcpy", "scrcpy_audio", "screenrecord"},
    "asr.capture_mode": {"offline", "live", "hybrid"},
    "mos.source": {"auto", "video", "host_mic"},
    "tts.backend": {"edge", "sapi", "file"},
    "stimulus.type": {"audio_file"},
    "stimulus.play_device": {"host"},
}


def public_device_settings() -> dict[str, Any]:
    cfg = config.load_config()
    return {
        "base_path": str(cfg.path),
        "override_path": str(config.DEVICE_OVERRIDES_PATH),
        "has_overrides": config.DEVICE_OVERRIDES_PATH.is_file(),
        "values": config.export_config_dict(cfg),
    }


def _finite_number(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def _validate_field(field: str, value: Any, current: Any) -> None:
    if field == "adb.serial" and value is None:
        return
    if isinstance(current, bool):
        if not isinstance(value, bool):
            raise ValueError(f"{field} 须为开关值")
    elif isinstance(current, (int, float)):
        if not _finite_number(value) or (type(current) is int and type(value) is not int):
            raise ValueError(f"{field} 须为{'整数' if type(current) is int else '数字'}")
        if field != "tts.rate" and value < 0:
            raise ValueError(f"{field} 须大于或等于 0")
        if field in _POSITIVE_FIELDS and value == 0:
            raise ValueError(f"{field} 须大于 0")
        if field == "adb.port" and not 1 <= value <= 65535:
            raise ValueError("adb.port 须在 1–65535 之间")
        if field == "capture.judge_frame_change_threshold_pct" and value > 100:
            raise ValueError(f"{field} 须在 0–100 之间")
        if field.endswith(".bottom_band_ratio") and not 0.05 <= value <= 0.5:
            raise ValueError(f"{field} 须在 0.05–0.5 之间")
        if field == "mos.sample_rate" and value < 8000:
            raise ValueError("mos.sample_rate 须至少为 8000 Hz")
    elif isinstance(current, list):
        if not isinstance(value, list) or any(not isinstance(item, str) or not item.strip() for item in value):
            raise ValueError(f"{field} 须为文本列表")
    elif isinstance(current, dict):
        if not isinstance(value, dict) or any(
            not isinstance(label, str) or not label.strip() or not _finite_number(seconds) or seconds < 0
            for label, seconds in value.items()
        ):
            raise ValueError(f"{field} 须为步骤名与非负等待秒数的对应关系")
    elif not isinstance(value, str):
        raise ValueError(f"{field} 须为文本")
    elif field in _CHOICES and value not in _CHOICES[field]:
        raise ValueError(f"{field} 可选值为 {', '.join(sorted(_CHOICES[field]))}")
    elif field in {"capture.remote_dir", "capture.remote_filename"} and any(
        char in value for char in ('"', '$', '`', '\\', '\r', '\n', '\0')
    ):
        raise ValueError(f"{field} 含有不支持的设备路径字符")


def save_device_settings(changes: Any) -> dict[str, Any]:
    if not isinstance(changes, dict) or not changes:
        raise ValueError("请选择要更新的设备配置")
    current = config.export_config_dict(config.load_config())
    for section, settings in changes.items():
        if section not in current or not isinstance(settings, dict) or not settings:
            raise ValueError(f"未知设备配置分组或内容为空: {section}")
        for key, value in settings.items():
            if key not in current[section]:
                raise ValueError(f"未知设备配置字段: {section}.{key}")
            _validate_field(f"{section}.{key}", value, current[section][key])

    adb = {**current["adb"], **changes.get("adb", {})}
    if not (adb["host"].strip() or (adb["serial"] or "").strip()):
        raise ValueError("请填写 S50 的 IP 或设备序列号")

    path = config.DEVICE_OVERRIDES_PATH
    merged = config.merge_device_settings(config.read_device_overrides(), changes)
    payload = json.dumps(merged, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
        output.write(payload)
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return public_device_settings()


if __name__ == "__main__":
    try:
        result = save_device_settings(json.load(sys.stdin)) if sys.argv[1:2] == ["save"] else public_device_settings()
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    except (OSError, TypeError, ValueError, OverflowError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        sys.exit(1)
