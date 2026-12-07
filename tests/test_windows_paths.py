import sys
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

from echo_eval import windows_paths


def test_windows_agent_path_keeps_inherited_entries_and_appends_saved_paths(monkeypatch):
    local = r"C:\Users\Tester\AppData\Local"
    inherited = r"C:\Preferred Tool\bin;C:\Windows\System32"
    environ = {"PATH": inherited}
    monkeypatch.setattr(windows_paths, "os", SimpleNamespace(name="nt", environ=environ))

    registry = SimpleNamespace(HKEY_LOCAL_MACHINE="machine", HKEY_CURRENT_USER="user",
                               KEY_READ=3, REG_SZ=1, REG_EXPAND_SZ=2)
    registry.OpenKey = Mock(side_effect=lambda hive, path, _reserved, _access: nullcontext((hive, path)))
    registry.QueryValueEx = Mock(side_effect=[
        (r"%SystemRoot%\System32;C:\MachineTools\bin", registry.REG_EXPAND_SZ),
        (r'"%LOCALAPPDATA%\Microsoft\WinGet\Links";c:/machinetools/bin/;bin;\tools;C:bin;%UnknownRoot%\bin',
         registry.REG_EXPAND_SZ),
    ])
    registry.ExpandEnvironmentStrings = Mock(
        side_effect=lambda value: value.replace("%SystemRoot%", r"C:\Windows").replace("%LOCALAPPDATA%", local),
    )
    monkeypatch.setitem(sys.modules, "winreg", registry)

    windows_paths.extend_windows_tool_path()

    assert environ["PATH"] == inherited + r";C:\MachineTools\bin;" + local + r"\Microsoft\WinGet\Links"
    assert [call.args for call in registry.OpenKey.call_args_list] == [
        ("machine", r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment", 0, registry.KEY_READ),
        ("user", "Environment", 0, registry.KEY_READ),
    ]
    assert [call.args[1] for call in registry.QueryValueEx.call_args_list] == ["Path", "Path"]


def test_windows_agent_path_still_reads_user_path_when_machine_key_is_inaccessible(monkeypatch):
    environ = {}
    monkeypatch.setattr(windows_paths, "os", SimpleNamespace(name="nt", environ=environ))
    registry = SimpleNamespace(HKEY_LOCAL_MACHINE="machine", HKEY_CURRENT_USER="user",
                               KEY_READ=3, REG_SZ=1, REG_EXPAND_SZ=2,
                               OpenKey=Mock(side_effect=[PermissionError, nullcontext("user")]),
                               QueryValueEx=Mock(return_value=(r"D:\Tools\ffmpeg\bin", 1)),
                               ExpandEnvironmentStrings=str)
    monkeypatch.setitem(sys.modules, "winreg", registry)

    windows_paths.extend_windows_tool_path()

    assert environ["PATH"] == r"D:\Tools\ffmpeg\bin"
    registry.QueryValueEx.assert_called_once_with("user", "Path")


def test_windows_agent_path_preserves_environment_if_registry_is_unavailable(monkeypatch):
    environ = {"PATH": r"D:\Local"}
    monkeypatch.setattr(windows_paths, "os", SimpleNamespace(name="nt", environ=environ))
    monkeypatch.setitem(sys.modules, "winreg", None)

    windows_paths.extend_windows_tool_path()

    assert environ == {"PATH": r"D:\Local"}


def test_nonwindows_agent_never_reads_registry_or_changes_path(monkeypatch):
    environ = {"PATH": "/usr/bin:/bin"}
    monkeypatch.setattr(windows_paths, "os", SimpleNamespace(name="posix", environ=environ))
    read_registry = Mock()
    monkeypatch.setattr(windows_paths, "_saved_paths", read_registry)

    windows_paths.extend_windows_tool_path()

    assert environ["PATH"] == "/usr/bin:/bin"
    read_registry.assert_not_called()
