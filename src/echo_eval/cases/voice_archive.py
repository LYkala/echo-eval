"""Import the distributed cases.csv and PCM WAVs into a new web dataset directory."""
import json
import re
import shutil
import sys
from pathlib import Path, PurePosixPath, PureWindowsPath
from zipfile import BadZipFile, ZipFile

MAX_BYTES = 512 * 1024 * 1024


def unpack(archive, directory):
    names = set()
    wav_dir = directory / "audio"
    wav_dir.mkdir()
    with ZipFile(archive) as file:
        entries = file.infolist()
        if len(entries) > 5000 or sum(e.file_size for e in entries) > MAX_BYTES:
            raise ValueError("ZIP 解压后超过 512 MiB 或 5000 项")
        for entry in entries:
            path = PurePosixPath(entry.filename)
            if path.is_absolute() or ".." in path.parts or "\\" in entry.filename:
                raise ValueError("ZIP 内有无效路径")
            if entry.is_dir():
                continue
            name = path.name
            key = name.casefold()
            if (PureWindowsPath(name).is_reserved() or re.search(r'[<>:"|?*\x00-\x1f]', name)
                    or key in names):
                raise ValueError("ZIP 内文件名无效或重复：" + name)
            if key == "cases.csv":
                dest = directory / "dataset.csv"
            elif key.endswith(".wav"):
                dest = wav_dir / name
            else:
                raise ValueError("语音包只接受 cases.csv 和 WAV，发现 " + name)
            with file.open(entry) as source, dest.open("xb") as target:
                shutil.copyfileobj(source, target)
            names.add(key)
    if "cases.csv" not in names or len(names) < 2:
        raise ValueError("ZIP 需要包含 cases.csv 及引用的 WAV 文件")
    return len(names) - 1


if __name__ == "__main__":
    try:
        print(json.dumps(unpack(Path(sys.argv[1]), Path.cwd())))
    except (BadZipFile, OSError, RuntimeError, ValueError, NotImplementedError) as exc:
        sys.exit(str(exc))
