"""Validate the WAV references of a main-dialogue voice dataset."""
from __future__ import annotations

import wave
from pathlib import Path, PureWindowsPath


def audio_file(row, root: Path) -> Path:
    name = row.metadata.get("audio_path")
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"第 {row.source_row} 行缺少 audio_path")
    name = name.strip()
    # The 020 format selects WAV files by filename in a single folder.
    path = PureWindowsPath(name)
    if path.name != name or ":" in name or path.suffix.lower() != ".wav":
        raise ValueError(f"第 {row.source_row} 行 audio_path 应为 WAV 文件名：{name}")
    return root / name


def validate_assets(cases, root: Path) -> set:
    files = set()
    for case in cases:
        for row in case.rounds:
            path = audio_file(row, root)
            if path in files:
                continue
            try:
                with wave.open(str(path), "rb") as wav:
                    frames = wav.getnframes()
                    if frames < 1 or len(wav.readframes(frames)) != frames * wav.getsampwidth() * wav.getnchannels():
                        raise ValueError("音频为空或不完整")
            except (OSError, EOFError, ValueError, wave.Error) as exc:
                raise ValueError(f"{case.case_id} 第 {row.source_row} 行 {path.name}：无法读取完整 PCM WAV ({exc})") from exc
            files.add(path)
    return files
