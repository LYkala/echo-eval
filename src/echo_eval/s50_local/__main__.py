"""Console entry point. Non-menu actions never read stdin."""
from __future__ import annotations

import argparse
import csv
import hashlib
import os
import sys
import tempfile
import zipfile
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from .privacy import watch
from .catalog import TARGETS, Stop, assets, compatible, require
from .device import Bridge
from .environment import Journal, dataset_language, switch

ROOT = Path(__file__).resolve().parents[3]
ACTIONS = ("watch", "check", "inspect", "en", "ar", "zh", "restore", "roundtrip", "dataset")


@contextmanager
def exclusive(key):
    if os.name == "nt":
        # Same lock as the existing Windows voice agent.
        from echo_eval.runner.pc2_local import voice_serial_lock
        with voice_serial_lock(key):
            yield
    else:
        import fcntl
        name = "s50-voice-" + hashlib.sha256(key.encode()).hexdigest() + ".lock"
        with (Path(tempfile.gettempdir()) / name).open("a+b") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield


def check(folder, log):
    compatible("CN-B", "EG")
    for pair in ("CN-B", "EG"):
        files = assets(folder, pair)
        for file in files:
            with zipfile.ZipFile(file) as z:
                require("AndroidManifest.xml" in z.namelist() and z.testzip() is None, "APK 文件损坏")
        log(pair + " 两个 APK 摘要和 ZIP 结构通过")
    log("离线校验通过。已核验四份 APK、测试入口清单和语言工具")


def run(args, log, bridge=None):
    action, folder = args.action, args.apks
    if action == "check":
        check(folder, log)
        return
    if action == "dataset":
        require(args.file, "请指定本地主对话 ZIP 或 CSV 路径")
        action = dataset_language(args.file)
        log("测试集语言 " + action)
    require(action in (*TARGETS, "restore", "roundtrip", "inspect", "watch"), "命令无效")
    bridge = bridge or Bridge(args.adb)
    device = bridge.select(args.serial)
    local_key = "s50-local-device-" + device.identity
    if action == "watch":
        with exclusive(local_key):
            pair = device.installed()
            compatible(pair, pair)
            watch(device, log)
        return
    with exclusive(device.serial), exclusive(local_key):
        journal = Journal(args.data / "state", device.identity)
        pair = device.inspect(log)
        old = journal.load()
        if old:
            log("已有恢复记录 " + old["stage"] + "，原始环境 " +
                old["origin"].pair + " / " + old["origin"].locales)
        if action == "inspect":
            if pair == "CN-A":
                log("当前中国包签名与埃及包不同，已禁止跨站覆盖")
            log("只读检查结束，未换包、切语言或试唤醒")
            return
        compatible(pair, pair)
        check(folder, log)
        require(action != "roundtrip" or not old, "已有恢复记录，请先用 restore 回到原环境")
        with device.locale_tool():
            if action == "roundtrip":
                try:
                    for code in ("en", "ar"):
                        switch(device, folder, journal, code, log)
                finally:
                    if journal.path.exists():
                        log("往返检查结束，尝试恢复首个环境")
                        switch(device, folder, journal, "restore", log)
            else:
                switch(device, folder, journal, action, log)


def execute(args):
    args.data.mkdir(parents=True, exist_ok=True)
    output = args.data / "s50-local.log"

    def log(message):
        line = datetime.now().isoformat(timespec="seconds") + "  " + message
        print(line, flush=True)
        with output.open("a", encoding="utf-8") as f:
            print(line, file=f)

    log("S50 本地环境检查  " + args.action)
    try:
        run(args, log)
        log("本次操作完成")
        return 0
    except KeyboardInterrupt:
        if args.action == "watch":
            log("已结束监看")
            return 0
        log("操作中断。请先执行 inspect，若已有恢复记录，可使用 restore")
        return 130
    except (Stop, OSError, ValueError, zipfile.BadZipFile, csv.Error) as exc:
        log("未通过  " + str(exc))
        if args.action not in ("check", "inspect", "watch"):
            log("暂停后续测试。请先 inspect，核对状态后继续相同目标或使用 restore")
        return 2


def menu(args):
    choices = {"1": "check", "2": "inspect", "3": "en", "4": "ar",
               "5": "zh", "6": "restore", "7": "roundtrip", "8": "dataset"}
    print("S50 本地环境工具    仅用于已授权的测试设备")
    print("操作 3–8 前请退出原 Agent，切换将试唤醒并自动同意已核验的测试提示。")
    print("助手可能向其语音服务发送设备信息和环境声音。请保持测试现场安静。")
    while True:
        print("\n1  离线校验            2  只读检查设备")
        print("3  切到英语            4  切到埃及阿语")
        print("5  切到中文            6  恢复最初的包和语言列表")
        print("7  英语 → 阿语 → 恢复  8  按本地数据集准备")
        print("9  选择 ADB 设备       0  退出（保留当前环境）")
        selection = input("输入序号 > ").strip()
        if selection == "0":
            return 0
        if selection == "9":
            try:
                devices = Bridge(args.adb).devices()
                for index, (serial, status, _) in enumerate(devices, 1):
                    print(index, serial, status)
                if devices:
                    number = input("选择序号 > ").strip()
                    if number.isdecimal() and 1 <= int(number) <= len(devices):
                        args.serial = devices[int(number)-1][0]
                else:
                    print("请先用 ADB 连接并授权 S50")
            except (OSError, Stop) as exc:
                print(exc)
            continue
        if selection not in choices:
            continue
        args.action = choices[selection]
        if args.action == "dataset":
            args.file = Path(input("输入或拖入 ZIP / CSV > ").strip().strip('"'))
        execute(args)


def main():
    parser = argparse.ArgumentParser(description="S50 本地测试工具。切换会自动确认已核验的测试提示并试唤醒。")
    parser.add_argument("action", nargs="?", choices=(*ACTIONS, "menu"), default="menu")
    parser.add_argument("file", type=Path, nargs="?")
    parser.add_argument("--serial", help="已连接的 ADB 序列号或 IP:端口")
    parser.add_argument("--adb", default=next((str(p) for p in [ROOT / "platform-tools/adb.exe",
                                                                ROOT / "adb/adb.exe"] if p.is_file()), "adb"))
    parser.add_argument("--apks", type=Path, default=ROOT / "apks")
    parser.add_argument("--data", type=Path, default=ROOT / "artifacts/s50-local")
    args = parser.parse_args()
    if args.file is not None and args.action != "dataset":
        parser.error("只有 dataset 命令接受文件路径")
    try:
        return menu(args) if args.action == "menu" else execute(args)
    except (EOFError, KeyboardInterrupt):
        return 130
    except OSError as exc:
        print("本地目录不可用，请解压到可写目录", exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
