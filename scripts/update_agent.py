"""Side-by-side Windows Agent update. Never terminate processes or replace the old tree."""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from contextlib import contextmanager, nullcontext
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO = "LYkala/echo-eval"
ASSET = "S50-Agent-Windows-x64.zip"
TAG = r"s50-agent-v(\d{4}\.\d{2}\.\d{2}\.\d{1,4})"


def check(ok, message):
    if not ok:
        raise ValueError(message)


@contextmanager
def idle(root):
    work = root / "artifacts/agent"
    lock = work / "agent.lock"
    with lock.open("r+b") if lock.exists() else nullcontext() as handle:
        if handle:
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise ValueError("请等任务、上传及环境恢复完成后退出旧 Agent。") from None
        check(not (work / "active.json").exists(), "仍有任务或上传，请先在原目录完成。")
        check(not any((root / "artifacts/s50-local/state").glob("*.json")), "请先用原目录恢复设备环境。")
        yield


def migrate(old, new, required=False):
    old, new = old.resolve(), new.resolve()
    check(old != new, "请选择旧版目录。")
    settings = ("desktop-settings.json", "agent-settings.xml")
    target = new / ".runtime"
    check(not target.is_symlink() and not any((target / n).exists() for n in settings), "新版已有配置，未覆盖。")
    for name in settings:
        src = old / ".runtime" / name
        if not src.is_file():
            continue
        check(not src.is_symlink() and src.stat().st_size <= 131072, "旧配置无效。")
        data = src.read_bytes()
        if name.endswith(".json"):
            obj = json.loads(data)
            check(isinstance(obj, dict) and obj.get("version") == 1 and obj.get("encrypted_token")
                  and "token" not in obj, "请先用旧版重新保存加密配置。")
        target.mkdir(exist_ok=True)
        with (target / name).open("xb") as dest:
            dest.write(data)
        print("已复制本机加密连接配置，请核对工具路径。")
        return
    check(not required, "此目录没有已保存的 Agent 配置。首次使用可直接运行 START.cmd。")


def get(url, limit):
    req = urllib.request.Request(url, headers={"User-Agent":"EchoEval-Windows-Agent-Updater"})
    with urllib.request.urlopen(req, timeout=90) as response:
        check(response.geturl().startswith("https://"), "下载通道异常。")
        data = response.read(limit + 1)
        check(0 < len(data) <= limit, "下载大小异常。")
        return data


def release():
    entries = json.loads(get(f"https://api.github.com/repos/{REPO}/releases?per_page=30", 4 << 20))
    for entry in entries:
        match = re.fullmatch(TAG, entry["tag_name"])
        if match and not entry["draft"] and not entry["prerelease"]:
            return match[1]
    raise ValueError("未找到稳定版，请检查 GitHub Releases。")


def download(version):
    base = f"https://github.com/{REPO}/releases/download/s50-agent-v{version}/"
    expected = get(base + "SHA256SUMS.txt", 1024).decode("ascii").split()
    check(len(expected) == 2 and expected[1] == ASSET, "版本校验清单异常。")
    data = get(base + ASSET, 128 << 20)
    check(hashlib.sha256(data).hexdigest() == expected[0], "下载校验失败，原目录保留。")
    return data


def unpack(archive, stage, name):
    with zipfile.ZipFile(archive) as bundle:
        entries = bundle.infolist()
        check(len(entries) < 15000 and sum(f.file_size for f in entries) < 600 << 20, "压缩包大小异常。")
        seen = set()
        for info in entries:
            parts = info.filename.split("/")
            check(parts[0] == name and len(parts) >= 2 and not info.is_dir()
                  and all(x and not x.endswith((" ", ".")) and ":" not in x and "\\" not in x
                          and x.lower() not in (".runtime", "artifacts", ".git") for x in parts)
                  and not stat.S_ISLNK(info.external_attr >> 16) and info.filename.casefold() not in seen,
                  "压缩包包含异常路径。")
            seen.add(info.filename.casefold())
        bundle.extractall(stage)
    folder = stage / name
    check((folder / "VERSION.txt").read_text().splitlines()[0] == name, "版本号不符。")
    return folder


def update(root):
    version = release()
    name = "S50-Agent-" + version
    stamp = root / "VERSION.txt"
    if stamp.is_file():
        match = re.fullmatch(r"S50-Agent-([0-9.]+)", stamp.read_text().splitlines()[0])
        if match and list(map(int, match[1].split("."))) >= list(map(int, version.split("."))):
            print("已是当前版本或更新版本。")
            return
    target = root.parent / name
    check(not target.exists(), f"目标已存在，未覆盖。请核对 {target}")
    with idle(root), tempfile.TemporaryDirectory(dir=root.parent, prefix="S50-") as work:
        stage = Path(work)
        print("正在下载并核对", name, flush=True)
        archive = stage / ASSET
        archive.write_bytes(download(version))
        folder = unpack(archive, stage, name)
        subprocess.run([os.environ.get("COMSPEC","cmd.exe"), "/d", "/c", "call CHECK.cmd --quiet"],
                       cwd=folder, check=True, timeout=120)
        migrate(root, folder)
        folder.rename(target)
    print(f"新版自检通过。请使用 {target} 下的 START.cmd。旧版仍保留。")
    if os.name == "nt":
        os.startfile(target)


def main():
    if sys.argv[1:2] == ["--import-settings"]:
        source = sys.argv[2] if len(sys.argv) > 2 else ""
        if not source:
            import tkinter as tk
            from tkinter.filedialog import askdirectory
            win = tk.Tk()
            win.withdraw()
            source = askdirectory(title="选择旧 Agent 根目录，配置只在本机复制", mustexist=True)
            win.destroy()
        if not source:
            return
        with idle(Path(source)), idle(ROOT):
            migrate(Path(source), ROOT, required=True)
    else:
        update(ROOT)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print("操作未完成，原目录保留。", error)
        sys.exit(1)
