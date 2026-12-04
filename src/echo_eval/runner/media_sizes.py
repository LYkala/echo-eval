"""Count retained media for the capture directories named by the Web task list."""
from __future__ import annotations

import json
import os
import stat
import sys

_MEDIA_EXTENSIONS = {".mp4", ".wav", ".jpg", ".jpeg", ".png", ".webp"}
_MISSING = (FileNotFoundError, NotADirectoryError)


def _is_link(entry: os.stat_result) -> bool:
    return stat.S_ISLNK(entry.st_mode) or bool(
        getattr(entry, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _capture_media_bytes(root: str) -> int:
    try:
        root_stat = os.lstat(root)
    except _MISSING:
        return 0
    if not stat.S_ISDIR(root_stat.st_mode) or _is_link(root_stat):
        return 0

    total = 0
    pending = [root]
    while pending:
        directory = pending.pop()
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if not _is_link(entry.stat(follow_symlinks=False)):
                                pending.append(entry.path)
                        elif os.path.splitext(entry.name)[1].lower() in _MEDIA_EXTENSIONS:
                            # Windows supplies the file size with the directory entry.
                            metadata = entry.stat(follow_symlinks=False)
                            if stat.S_ISREG(metadata.st_mode) and not _is_link(metadata):
                                total += metadata.st_size
                    except _MISSING:
                        continue
        except _MISSING:
            continue
    return total


def job_media_bytes(jobs: dict[str, list[str] | None]) -> dict[str, int | None]:
    sizes: dict[str, int | None] = {}
    results: dict[str, int | None] = {}
    for job_id, directories in jobs.items():
        if directories is None:
            results[job_id] = None
            continue
        total = 0
        for directory in dict.fromkeys(directories):
            if directory not in sizes:
                try:
                    sizes[directory] = _capture_media_bytes(directory)
                except OSError:
                    sizes[directory] = None
            size = sizes[directory]
            if size is None:
                results[job_id] = None
                break
            total += size
        else:
            results[job_id] = total
    return results


if __name__ == "__main__":
    print(json.dumps({"items": job_media_bytes(json.load(sys.stdin))}))
