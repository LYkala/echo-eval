"""Beijing time for serialized timestamps and user-visible logs."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone


BEIJING = timezone(timedelta(hours=8))


def beijing_iso(value: datetime | None = None, *, timespec: str = "auto") -> str:
    """Format an instant at UTC+08:00 without changing its precision."""
    if value is not None and value.utcoffset() is None:
        raise ValueError("时间值缺少时区，无法转换到北京时间")
    timestamp = value.astimezone(BEIJING) if value is not None else datetime.now(BEIJING)
    return timestamp.isoformat(timespec=timespec)
