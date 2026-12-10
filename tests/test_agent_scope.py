from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from echo_eval.runner import agent_scope


def test_apps_use_the_exact_configured_name_and_keep_settings_separate(monkeypatch):
    monkeypatch.setattr(agent_scope, "load_packages_map", lambda: {
        "网易云音乐": "com.netease.cloudmusic.iot",
        "芒果TV": "com.mgtv.auto",
        "设置": "com.android.speaker.settings",
        "设置别名": "com.android.speaker.settings",
        "爱奇艺": "com.qiyi.video.speaker",
    })
    adb = Mock()
    assert agent_scope.configured_agent_apps() == ["芒果TV", "网易云音乐"]
    assert agent_scope.resolve_agent_scope(adb, {"scope": "app", "app": "芒果TV"}) == agent_scope.AgentScope(
        "芒果TV", "打开芒果TV", "com.mgtv.auto"
    )
    assert agent_scope.resolve_agent_scope(adb, {"scope": "app", "app": "网易云音乐"}) == agent_scope.AgentScope(
        "网易云音乐", "打开网易云音乐", "com.netease.cloudmusic.iot"
    )
    for name in ("芒果", "设置", "爱奇艺", "设置别名", ["芒果TV"]):
        with pytest.raises(agent_scope.AgentScopeError, match="应用列表"):
            agent_scope.resolve_agent_scope(adb, {"scope": "app", "app": name})
    with pytest.raises(agent_scope.AgentScopeError, match="评测范围"):
        agent_scope.resolve_agent_scope(adb, {"scope": "all"})
    adb.shell.assert_not_called()


def test_resolve_settings_accepts_the_configured_package_and_default(monkeypatch):
    adb = Mock()
    monkeypatch.setattr(agent_scope, "load_packages_map", lambda: {"系统设置": "com.example.settings"})
    assert agent_scope.resolve_agent_scope(adb, {"scope": "settings"}) == agent_scope.AgentScope(
        "S50 设置", "打开设置", "com.example.settings"
    )
    monkeypatch.setattr(agent_scope, "load_packages_map", lambda: {})
    assert agent_scope.resolve_agent_scope(adb, {"scope": "settings"}).package == "com.android.speaker.settings"


def test_resolve_home_uses_the_default_launcher_reported_by_adb():
    adb = Mock()
    adb.shell.return_value = SimpleNamespace(
        stdout="priority=0 preferredOrder=0 match=0x108000\r\ncn.dlife.smartcloud.launcher/.Launcher\r\n",
    )
    assert agent_scope.resolve_agent_scope(adb, {"scope": "home"}) == agent_scope.AgentScope(
        "S50 首页", "回到桌面", "cn.dlife.smartcloud.launcher"
    )
    adb.shell.assert_called_once_with(
        "cmd package resolve-activity --brief -a android.intent.action.MAIN -c android.intent.category.HOME",
        timeout=5,
    )


@pytest.mark.parametrize("output", [
    "",
    "No activity found",
    "android/com.android.internal.app.ResolverActivity",
    "com.android.intentresolver/.ChooserActivity",
])
def test_unresolved_home_does_not_start_a_run(output):
    adb = Mock()
    adb.shell.return_value = SimpleNamespace(stdout=output)
    with pytest.raises(agent_scope.AgentScopeError, match="默认桌面"):
        agent_scope.resolve_agent_scope(adb, {"scope": "home"})
