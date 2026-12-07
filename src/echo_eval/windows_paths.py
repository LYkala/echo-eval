"""Supplement a Windows Agent's inherited PATH with saved environment entries."""
from __future__ import annotations

import ntpath
import os
from collections.abc import Iterator
from pathlib import PureWindowsPath


def _saved_paths() -> Iterator[str]:
    try:
        import winreg
    except ImportError:
        return

    keys = (
        (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
        (winreg.HKEY_CURRENT_USER, r"Environment"),
    )
    for hive, key_path in keys:
        try:
            with winreg.OpenKey(hive, key_path, 0, winreg.KEY_READ) as key:
                value, kind = winreg.QueryValueEx(key, "Path")
            if isinstance(value, str) and kind in (winreg.REG_SZ, winreg.REG_EXPAND_SZ):
                yield from winreg.ExpandEnvironmentStrings(value).split(";")
        except OSError:
            continue


def extend_windows_tool_path() -> None:
    if os.name != "nt":
        return

    inherited = os.environ.get("PATH", "")
    inherited_entries = (entry.strip().strip('"') for entry in inherited.split(";"))
    seen = {ntpath.normcase(ntpath.normpath(entry)) for entry in inherited_entries if entry}
    additions = []
    for entry in _saved_paths():
        entry = entry.strip().strip('"')
        if not PureWindowsPath(entry).is_absolute():
            continue
        key = ntpath.normcase(ntpath.normpath(entry))
        if key not in seen:
            seen.add(key)
            additions.append(entry)

    if additions:
        try:
            os.environ["PATH"] = ";".join([inherited, *additions] if inherited else additions)
        except (OSError, ValueError):
            # Keep the inherited PATH if Windows rejects the combined value.
            pass
