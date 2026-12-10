"""Read Windows system effects for the default WinMM recording input."""
from __future__ import annotations

import ctypes as ct
import re
import sys
from datetime import datetime, timezone


class AudioEnhancementsEnabled(RuntimeError):
    """The next voice case would be recorded with system effects enabled."""


class _WaveInCaps(ct.Structure):
    _fields_ = [
        ("mid", ct.c_ushort), ("pid", ct.c_ushort), ("version", ct.c_uint),
        ("name", ct.c_wchar * 32), ("formats", ct.c_uint),
        ("channels", ct.c_ushort), ("reserved", ct.c_ushort),
    ]


def _default_input(api):
    count = api.waveInGetNumDevs()
    if not count:
        raise OSError("未发现录音设备")
    if count == 1:
        return 0
    # waveInGetID can return WAVE_MAPPER instead of the hardware index. Ask
    # the mapper for its preferred input, never assume device zero is in use.
    index, flags = ct.c_uint(), ct.c_uint()
    code = api.waveInMessage(ct.c_void_p(-1), 0x2015, ct.byref(index), ct.byref(flags))
    if code or index.value >= count:
        raise OSError(f"无法确定默认麦克风（WinMM {code}，共 {count} 个输入）")
    return index.value


def _endpoint_guid(api, index):
    # DRV_QUERYFUNCTIONINSTANCEIDSIZE and DRV_QUERYFUNCTIONINSTANCEID.
    size = ct.c_uint()
    device = ct.c_void_p(index)
    code = api.waveInMessage(device, 0x812, ct.byref(size), 0)
    if code or not 2 <= size.value <= 4096:
        raise OSError(f"无法读取录音端点长度（WinMM {code}）")
    name = ct.create_unicode_buffer(size.value // 2 + 1)
    code = api.waveInMessage(device, 0x811, name, size.value)
    guid = name.value[-38:]
    if code or not re.fullmatch(r"\{[0-9A-Fa-f-]{36}\}", guid):
        raise OSError(f"无法识别录音端点（WinMM {code}）")
    return guid


def _disable_sysfx(guid):
    import winreg

    key = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Capture\{guid}\FxProperties"
    # PKEY_AudioEndpoint_Disable_SysFx is inverted: 1 means enhancements off.
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key, 0,
                        winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as props:
        value, kind = winreg.QueryValueEx(props, "{1da5d803-d492-4edd-8c23-e0c0ffee7f0e},5")
    if kind != winreg.REG_DWORD or value not in (0, 1):
        raise ValueError("音频增强标志格式未知")
    return value


def read_input_effects():
    info = {"state": "unknown"}
    if sys.platform != "win32":
        return dict(info, reason="仅 Windows 支持读取音频增强")
    try:
        api = ct.WinDLL("winmm")
        index = _default_input(api)
        info["wave_index"] = index
        caps = _WaveInCaps()
        if not api.waveInGetDevCapsW(index, ct.byref(caps), ct.sizeof(caps)):
            info["name"] = caps.name
        flag = _disable_sysfx(_endpoint_guid(api, index))
        info.update(disable_sysfx=flag, state="disabled" if flag else "enabled")
    except (OSError, ValueError) as exc:
        info["reason"] = str(exc)
    return info


def check_input_effects(checks, case_id=None):
    """Re-read at each boundary, retaining the result even when playback is blocked."""
    info = read_input_effects()
    checks.append(dict(info, time=datetime.now(timezone.utc).isoformat(),
                       phase="batch" if case_id is None else "case", case_id=case_id))
    when = "任务开始前" if case_id is None else f"用例 {case_id} 开始前"
    name = info.get("name") or "默认麦克风"
    if info["state"] == "enabled":
        raise AudioEnhancementsEnabled(
            f"{when}检测到 PC2 的「{name}」已开启音频增强。"
            "请在 Windows 设置 → 系统 → 声音 → 输入中选中该麦克风，关闭音频增强后重跑未执行用例。"
        )
    if info["state"] == "unknown":
        print(f"[警告] {when}无法确认「{name}」的音频增强状态，继续执行。{info['reason']}", flush=True)
    else:
        print(f"{when}「{name}」音频增强已关闭", flush=True)
