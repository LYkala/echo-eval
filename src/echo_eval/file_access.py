"""Bounded retries for file access shared between Windows processes."""
from __future__ import annotations

import time
from collections.abc import Callable
from typing import TypeVar

_FileResult = TypeVar("_FileResult")


def retry_windows_file_access(action: Callable[[], _FileResult]) -> _FileResult:
    # A transient Windows file handle can block reads or atomic replacement.
    for delay in (0.025, 0.05, 0.1, 0.2, 0.4, 0.8):
        try:
            return action()
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in (5, 32, 33):
                raise
            time.sleep(delay)
    return action()
