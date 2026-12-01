"""Map common precondition steps to deterministic ADB (no UI tap)."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from echo_eval.device.adb import AdbClient, AdbError
from echo_eval.device.system_controls import percentage_index, read_media_volume, set_brightness, set_media_volume


@dataclass(frozen=True)
class SystemSetting:
    name: str
    value: float | bool

    def apply(self, adb: AdbClient) -> list[str]:
        if self.name == "brightness":
            return set_brightness(adb, float(self.value))
        if self.name == "brightness_auto":
            command = f"settings --user current put system screen_brightness_mode {int(self.value)}"
            adb.shell(command, timeout=8)
            return [command]
        volume = read_media_volume(adb, include_streams=self.name == "mute")
        if self.name == "volume":
            target = percentage_index(float(self.value), volume.minimum, volume.maximum)
        elif self.value:
            target = volume.minimum
        elif volume.index > volume.minimum and volume.muted is not True:
            return []
        else:
            target = min(volume.maximum, volume.minimum + 1)
            if target == 0:
                raise AdbError("设备没有可用的非零媒体音量档位")
        return [set_media_volume(adb, target)]


_SET_PERCENT = re.compile(
    r"(?:把)?(?P<name>媒体音量|音量|声音|屏幕亮度|亮度|屏幕)"
    r"(?:调到|调至|设为|设到|调成|设成|调为|改为)\s*"
    r"(?P<percent>\d+(?:\.\d+)?)\s*%?"
)


def match_system_setting(text: str) -> SystemSetting | None:
    normalized = unicodedata.normalize("NFKC", text).strip().rstrip("。")
    if re.fullmatch(r"(静音|开启静音|关闭声音|把声音关掉)", normalized):
        return SystemSetting("mute", True)
    if re.fullmatch(r"(取消静音|解除静音|恢复声音|打开声音)", normalized):
        return SystemSetting("mute", False)
    if re.fullmatch(r"(关闭|关掉|开启|打开)自动亮度", normalized):
        return SystemSetting("brightness_auto", normalized.startswith(("开启", "打开")))
    match = _SET_PERCENT.fullmatch(normalized)
    if not match:
        return None
    percent = float(match["percent"])
    if not 0 <= percent <= 100:
        return None
    name = "volume" if match["name"] in ("媒体音量", "音量", "声音") else "brightness"
    return SystemSetting(name, percent)


@dataclass
class DeterministicPlan:
    commands: list[str]
    kind: str  # home | launch | force_stop | volume | brightness | mute
    package: str = ""
    notes: str = ""
    # If True, stop after the first successful command (fallbacks).
    any_success: bool = False
    # For kind=launch: use AdbClient.launch_package instead of raw commands.
    prefer_settings_intent: bool = False
    setting: SystemSetting | None = None


def resolve_package(step_text: str, packages: dict[str, str]) -> str | None:
    """Match '打开网易云音乐' / '打开【测试应用】' against packages map."""
    s = (step_text or "").strip()
    m = re.match(r"^打开\s*(.+)$", s)
    if not m:
        return None
    name = m.group(1).strip()
    name = name.strip("【】[]")
    if name in packages:
        return packages[name]
    # fuzzy: package key contained in name or vice versa
    for k, pkg in packages.items():
        if k in name or name in k:
            return pkg
    return None


def plan_deterministic_step(
    step_text: str,
    *,
    packages: dict[str, str],
) -> DeterministicPlan | None:
    """Return ADB shell command plan if this step can be done without taps."""
    s = (step_text or "").strip()
    if not s:
        return None

    if s in ("回桌面", "返回桌面", "回到桌面"):
        return DeterministicPlan(
            commands=["input keyevent 3"],
            kind="home",
            notes="KEYCODE_HOME",
        )

    if setting := match_system_setting(s):
        kind = "brightness" if setting.name == "brightness_auto" else setting.name
        return DeterministicPlan(commands=[], kind=kind, notes="运行时读取设备档位并设置", setting=setting)

    pkg = resolve_package(s, packages)
    if pkg:
        app_name = ""
        m_open = re.match(r"^打开\s*(.+)$", s)
        if m_open:
            app_name = m_open.group(1).strip().strip("【】[]")
        prefer_settings = app_name in ("设置", "系统设置") or pkg == "com.android.settings"
        # Placeholder command list for cache / logging; runtime uses launch_package.
        return DeterministicPlan(
            commands=[
                f"am start -a android.intent.action.MAIN "
                f"-c android.intent.category.LAUNCHER -p {pkg}"
            ],
            kind="launch",
            package=pkg,
            notes=f"启动 {pkg}（am start / resolve-activity / monkey 兜底）",
            any_success=True,
            prefer_settings_intent=prefer_settings,
        )

    return None


def is_gui_step(step_text: str, *, packages: dict[str, str]) -> bool:
    return plan_deterministic_step(step_text, packages=packages) is None
