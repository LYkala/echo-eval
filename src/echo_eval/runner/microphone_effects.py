"""Guard the default WinMM recording input at dialogue voice boundaries."""
from __future__ import annotations

import ctypes as ct
import re
import sys
import time
from datetime import datetime, timezone
from uuid import UUID


_SYSFX = "{1da5d803-d492-4edd-8c23-e0c0ffee7f0e}"
_API_ERRORS = (OSError, ValueError, AttributeError, ImportError, ct.ArgumentError)


class AudioEnhancementsEnabled(RuntimeError):
    """The next voice case failed its required microphone effects check."""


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


def _endpoint_id(api, index):
    # DRV_QUERYFUNCTIONINSTANCEIDSIZE and DRV_QUERYFUNCTIONINSTANCEID.
    size = ct.c_uint()
    device = ct.c_void_p(index)
    code = api.waveInMessage(device, 0x812, ct.byref(size), 0)
    if code or not 2 <= size.value <= 4096:
        raise OSError(f"无法读取录音端点长度（WinMM {code}）")
    name = ct.create_unicode_buffer(size.value // 2 + 1)
    code = api.waveInMessage(device, 0x811, name, size.value)
    if code or not re.fullmatch(r"\{0\.0\.1\.[0-9A-Fa-f]{8}\}\.\{[0-9A-Fa-f-]{36}\}", name.value):
        raise OSError(f"无法识别录音端点（WinMM {code}）")
    return name.value


def _disable_sysfx(guid):
    import winreg

    key = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Capture\{guid}\FxProperties"
    # PKEY_AudioEndpoint_Disable_SysFx is inverted: 1 means enhancements off.
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key, 0,
                        winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as props:
        value, kind = winreg.QueryValueEx(props, _SYSFX + ",5")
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
        info["endpoint_id"] = _endpoint_id(api, index)
        flag = _disable_sysfx(info["endpoint_id"][-38:])
        info.update(disable_sysfx=flag, state="disabled" if flag else "enabled")
    except _API_ERRORS as exc:
        info["reason"] = str(exc)
    return info


def _turn_off_effects(endpoint_id):
    """Use the Windows audio policy FX store. Never edit registry permissions or restart audio."""
    if sys.platform != "win32" or not endpoint_id.startswith("{0.0.1."):
        raise ValueError("无法确认 Windows 录音端点")
    api = ct.WinDLL("winmm")
    if _endpoint_id(api, _default_input(api)) != endpoint_id:
        raise ValueError("默认录音设备已切换")
    # IPolicyConfig is not a public Windows SDK contract. Check the existing
    # FX property through this exact interface before invoking its setter.
    ole = ct.WinDLL("ole32")
    pointer = ct.c_void_p
    guid = ct.c_ubyte * 16
    clsid = guid.from_buffer_copy(UUID("870af99c-171d-4f9e-af0d-e63df40c2bc9").bytes_le)
    iid = guid.from_buffer_copy(UUID("f8679f50-850a-41cf-9c72-430f290290c8").bytes_le)

    class Key(ct.Structure):
        _fields_ = [("fmtid", guid), ("pid", ct.c_uint32)]

    class Variant(ct.Structure):
        # PROPVARIANT, VT_UI4 at offset 8. Reserve the whole native union.
        _fields_ = [("vt", ct.c_uint16), ("reserved", ct.c_uint16 * 3),
                    ("value", ct.c_uint32), ("padding", ct.c_uint32 * 3)]

    def checked(hr, action):
        if hr < 0:
            raise OSError(f"{action}失败 HRESULT=0x{hr & 0xffffffff:08X}")

    policy, value = pointer(), Variant()
    key = Key(guid.from_buffer_copy(UUID(_SYSFX).bytes_le), 5)
    initialized = ole.CoInitializeEx(None, 0)
    if (initialized & 0xFFFFFFFF) != 0x80010106:  # RPC_E_CHANGED_MODE: already in an STA.
        checked(initialized, "初始化 COM")
    try:
        checked(ole.CoCreateInstance(ct.byref(clsid), None, 1, ct.byref(iid), ct.byref(policy)),
                "打开音频策略")
        table = ct.cast(policy, ct.POINTER(ct.POINTER(pointer))).contents
        prop = ct.WINFUNCTYPE(ct.c_long, pointer, ct.c_wchar_p, ct.c_int,
                              ct.POINTER(Key), ct.POINTER(Variant))
        try:
            args = (policy, endpoint_id, 1, ct.byref(key), ct.byref(value))
            checked(prop(table[11])(*args), "读取音频策略")
            if value.vt != 19 or value.value not in (0, 1):  # VT_UI4
                raise ValueError("音频策略未提供有效的增强开关")
            if value.value == 0:
                value.value = 1
                checked(prop(table[12])(*args), "关闭麦克风增强")
        finally:
            ole.PropVariantClear(ct.byref(value))
            ct.WINFUNCTYPE(ct.c_ulong, pointer)(table[2])(policy)
    finally:
        if initialized >= 0:
            ole.CoUninitialize()


def _auto_disable(info):
    """One write at most. Require two consecutive reads of the original input."""
    endpoint = info.get("endpoint_id")
    if not endpoint:
        raise ValueError("缺少录音端点标识")
    _turn_off_effects(endpoint)
    stable = 0
    for _ in range(8):
        time.sleep(0.25)
        current = read_input_effects()
        if current.get("endpoint_id") != endpoint:
            info.update(state="unknown", disable_sysfx=None)
            raise ValueError("回读时无法确认是同一麦克风")
        info.pop("disable_sysfx", None)
        info.update(current)
        stable = stable + 1 if current["state"] == "disabled" else 0
        if stable == 2:
            info.pop("reason", None)
            return
    raise ValueError("2 秒内未能连续两次确认增强已关闭")


def check_input_effects(checks, case_id=None, *, auto_disable=False):
    """Re-read at each boundary, retaining the result even when playback is blocked."""
    info = read_input_effects()
    info = dict(info, time=datetime.now(timezone.utc).isoformat(),
                phase="batch" if case_id is None else "case", case_id=case_id)
    checks.append(info)
    when = "任务开始前" if case_id is None else f"用例 {case_id} 开始前"
    name = info.get("name") or "默认麦克风"
    if auto_disable and info["state"] == "enabled":
        info["initial_state"] = "enabled"
        start = time.monotonic()
        try:
            _auto_disable(info)
        except _API_ERRORS as exc:
            info.update(auto_disable="failed", error=str(exc))
            raise AudioEnhancementsEnabled(
                f"{when}「{name}」自动关闭音频增强未通过验证。{exc}。请手动检查后重跑未执行用例。"
            ) from exc
        finally:
            info["auto_disable_ms"] = round((time.monotonic() - start) * 1000)
        info["auto_disable"] = "verified"
        print(f"{when}「{name}」音频增强已自动关闭并回读确认", flush=True)
        return
    if auto_disable and info["state"] == "unknown":
        raise AudioEnhancementsEnabled(f"{when}无法确认「{name}」的音频增强状态，未更改设置。{info['reason']}")
    if info["state"] == "enabled":
        raise AudioEnhancementsEnabled(
            f"{when}检测到 PC2 的「{name}」已开启音频增强。"
            "请在 Windows 设置 → 系统 → 声音 → 输入中选中该麦克风，关闭音频增强后重跑未执行用例。"
        )
    if info["state"] == "unknown":
        print(f"[警告] {when}无法确认「{name}」的音频增强状态，继续执行。{info['reason']}", flush=True)
    else:
        print(f"{when}「{name}」音频增强已关闭", flush=True)
