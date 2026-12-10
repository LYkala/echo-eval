"""Resolve the Android package and entry utterance for an evaluation scope."""

from __future__ import annotations

import re
from dataclasses import dataclass

from echo_eval.config import load_packages_map
from echo_eval.device.adb import AdbClient


_DEFAULT_SETTINGS_PACKAGE = "com.android.speaker.settings"
_SUPPORTED_APPS = ("芒果TV", "网易云音乐")
_HOME_QUERY = "cmd package resolve-activity --brief -a android.intent.action.MAIN -c android.intent.category.HOME"
_COMPONENT = re.compile(r"([A-Za-z_][A-Za-z0-9_.]*)/([A-Za-z0-9_.$]+)")


class AgentScopeError(ValueError):
    """The selected evaluation scope cannot be established."""


@dataclass(frozen=True)
class AgentScope:
    name: str
    entry_utterance: str
    package: str


def _app_packages(packages: dict[str, str]) -> dict[str, str]:
    settings_packages = {
        _DEFAULT_SETTINGS_PACKAGE,
        packages.get("设置"),
        packages.get("系统设置"),
    }
    return {
        name: package
        for name in _SUPPORTED_APPS
        if (package := packages.get(name)) and package not in settings_packages
    }


def configured_agent_apps() -> list[str]:
    return list(_app_packages(load_packages_map()))


def _home_package(adb: AdbClient) -> str:
    output = adb.shell(_HOME_QUERY, timeout=5).stdout or ""
    lines = output.strip().splitlines()
    match = _COMPONENT.fullmatch(lines[-1].strip()) if lines else None
    if match:
        package, activity = match.groups()
        if package != "android" and not activity.endswith(("ResolverActivity", "ChooserActivity")):
            return package
    raise AgentScopeError("无法确认 S50 的默认桌面应用，请检查设备的默认桌面设置。")


def resolve_agent_scope(adb: AdbClient, payload: dict[str, object]) -> AgentScope:
    scope = payload.get("scope")
    if scope == "home":
        return AgentScope("S50 首页", "回到桌面", _home_package(adb))
    if scope == "settings":
        packages = load_packages_map()
        package = packages.get("设置") or packages.get("系统设置") or _DEFAULT_SETTINGS_PACKAGE
        return AgentScope("S50 设置", "打开设置", package)
    if scope == "app":
        name = payload.get("app")
        apps = _app_packages(load_packages_map())
        if isinstance(name, str) and name in apps:
            return AgentScope(name, f"打开{name}", apps[name])
        raise AgentScopeError("请选择应用列表中的 App。")
    raise AgentScopeError("请选择指定 App、S50 首页或 S50 设置作为评测范围。")
