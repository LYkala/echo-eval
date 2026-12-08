"""Use the local PC2 audio kit when launching a voice job from its website."""
import hashlib
import json
import tempfile
from contextlib import contextmanager
from ipaddress import IPv4Address
from pathlib import Path


@contextmanager
def local_voice_device(root, args):
    import msvcrt
    root = Path(root).resolve()
    config = json.loads((root / "pc2.json").read_text(encoding="utf-8-sig"))
    if "s50_ip" in config:
        host, port = config["s50_ip"], config.get("s50_port", 5555)
    else:
        host, _, value = str(config.get("s50_serial", "")).partition(":")
        port = int(value) if value.isascii() and value.isdecimal() else None
    try:
        ip = IPv4Address(str(host).strip())
    except ValueError as exc:
        raise ValueError("请在 PC2 的 pc2.json 中填写 S50 的有效 IPv4 地址") from exc
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("pc2.json 的 s50_port 无效")
    args.serial = f"{ip}:{port}"
    args.adb = str(root / "adb" / "adb.exe")
    args.wake = root / "wake.wav"
    for attr, key in (("observe", "observe_seconds"), ("wake_timeout", "wake_timeout_seconds"),
                      ("ready_timeout", "ready_timeout_seconds"), ("playback_timeout", "playback_timeout_seconds")):
        value = config.get(key, getattr(args, attr))
        if type(value) is not int or value <= 0:
            raise ValueError(f"pc2.json 的 {key} 须为正整数")
        setattr(args, attr, value)
    args.recover_ready_timeout = config.get("recover_ready_timeout") is True
    for file in (args.wake, Path(args.adb)):
        if not file.is_file():
            raise ValueError(f"PC2 联调目录缺少 {file.name}")
    results = root / "results"
    results.mkdir(exist_ok=True)
    with (results / "device.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise RuntimeError("PC2 的 S50 正由另一个语音任务使用") from exc
        print(f"PC2 本地语音测试，S50 {args.serial}，轮间就绪等待上限 {args.ready_timeout} 秒", flush=True)
        yield


@contextmanager
def voice_serial_lock(serial):
    import msvcrt
    key = hashlib.sha256(serial.encode()).hexdigest()
    with (Path(tempfile.gettempdir()) / f"s50-voice-{key}.lock").open("a+b") as handle:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise OSError("同一设备已有命令行采集任务运行") from exc
        yield
