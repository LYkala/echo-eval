"""Select visual changes from a chronological sequence of GUI judge images."""
from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from echo_eval.capture.frames import FrameExtractError, resolve_ffmpeg


_WIDTH, _HEIGHT = 128, 80
_TILE_WIDTH, _TILE_HEIGHT = 16, 10
_ROW_BYTES = _WIDTH * 3
_TILE_ROW_BYTES = _TILE_WIDTH * 3
_FRAME_BYTES = _ROW_BYTES * _HEIGHT
_TILE_BYTES = _TILE_ROW_BYTES * _TILE_HEIGHT
_FRAME_NAME = re.compile(r"frame_(\d+)\.jpg")


@dataclass(frozen=True)
class FrameFilterOptions:
    threshold_pct: float
    protected_indices: tuple[int, ...] = ()
    ffmpeg_path: str = ""


def _decode_sequence(image_paths: list[str], ffmpeg_path: str) -> bytes | None:
    first = Path(image_paths[0])
    match = _FRAME_NAME.fullmatch(first.name)
    if not match:
        return None
    start = int(match[1])
    padding = len(match[1])
    for index, item in enumerate(image_paths, start):
        path = Path(item)
        if path.parent != first.parent or path.name != f"frame_{index:0{padding}d}.jpg":
            return None

    # FFmpeg reads the existing JPEG sequence once. The thumbnails stay in memory.
    directory = str(first.parent).replace("%", "%%")
    pattern = str(Path(directory) / f"frame_%0{padding}d.jpg")
    try:
        cmd = [
            resolve_ffmpeg(ffmpeg_path),
            "-hide_banner", "-loglevel", "error", "-xerror",
            "-f", "image2", "-start_number", str(start), "-start_number_range", "1", "-i", pattern,
            "-vf", f"scale={_WIDTH}:{_HEIGHT}:flags=area,format=rgb24",
            "-frames:v", str(len(image_paths)), "-threads", "1", "-f", "rawvideo", "-",
        ]
        proc = subprocess.run(cmd, capture_output=True, check=False, timeout=60)
    except (FrameExtractError, OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0 or len(proc.stdout) != len(image_paths) * _FRAME_BYTES:
        return None
    return proc.stdout


def _has_visual_change(before: memoryview, after: memoryview, threshold_pct: float) -> bool:
    if before == after:
        return False
    # A local change can be important even when most of the screen is unchanged.
    min_difference = threshold_pct * (_TILE_BYTES * 255 / 100)
    for top in range(0, _HEIGHT, _TILE_HEIGHT):
        for left in range(0, _ROW_BYTES, _TILE_ROW_BYTES):
            difference = 0
            for row in range(top, top + _TILE_HEIGHT):
                start = row * _ROW_BYTES + left
                end = start + _TILE_ROW_BYTES
                difference += sum(abs(a - b) for a, b in zip(before[start:end], after[start:end]))
            if difference >= min_difference:
                return True
    return False


def _spread(indices: list[int], slots: int) -> list[int]:
    if slots <= 0:
        return []
    if slots >= len(indices):
        return indices
    if slots == 1:
        return [indices[len(indices) // 2]]
    return [indices[round(i * (len(indices) - 1) / (slots - 1))] for i in range(slots)]


def select_changed_frames(
    image_paths: list[str], options: FrameFilterOptions, *, max_images: int = 16,
) -> tuple[list[str], int] | None:
    """Return the ordered submission and count before capping, or None for uniform sampling."""
    if not image_paths or not 0 < options.threshold_pct <= 100 or max_images < 1:
        return None
    decoded = _decode_sequence(image_paths, options.ffmpeg_path)
    if decoded is None:
        return None
    thumbnails = memoryview(decoded)
    anchors = {0, len(image_paths) - 1}
    anchors.update(i for i in options.protected_indices if 0 <= i < len(image_paths))

    before = thumbnails[:_FRAME_BYTES]
    candidates = [0]
    for index in range(1, len(image_paths)):
        start = index * _FRAME_BYTES
        after = thumbnails[start:start + _FRAME_BYTES]
        if index in anchors or _has_visual_change(before, after, options.threshold_pct):
            candidates.append(index)
            before = after

    if len(candidates) <= max_images:
        selected = candidates
    elif max_images == 1:
        selected = [0]
    else:
        changed = [index for index in candidates if index not in anchors]
        # Reserve part of an overfull budget for transitions between anchors.
        anchor_budget = max_images
        if len(anchors) >= max_images:
            anchor_budget -= min(len(changed), max_images - 2, max(1, max_images // 4))
        selected_anchors = _spread(sorted(anchors), anchor_budget)
        selected = sorted(selected_anchors + _spread(changed, max_images - len(selected_anchors)))
    return [image_paths[index] for index in selected], len(candidates)
