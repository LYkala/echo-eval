"""Opt-in preparation owned by the parent Agent, including after worker termination."""
from __future__ import annotations

import json
import threading
from contextlib import ExitStack, contextmanager
from pathlib import Path

from .__main__ import exclusive
from .catalog import TARGETS, Stop, compatible, require
from .device import Bridge, State
from .environment import Journal, dataset_language, switch
from .releases import APKS, STATE, ensure_builtin, version
from echo_eval.desktop_session import check_stop


def pending():
    return STATE.is_dir() and any(STATE.glob("*.json"))


def select(adb):
    return Bridge(adb.adb_path or "adb").select(adb.resolved_serial)


@contextmanager
def heartbeat(ping, log):
    """Keep the claim alive through long installs, even when the worker is gone."""
    done = threading.Event()
    def beat():
        while not done.wait(10):
            try:
                ping()
            except Exception:
                log("切换阶段云端连接中断，开播前会重新确认任务")
    worker = threading.Thread(target=beat, daemon=True)
    worker.start()
    try:
        yield
    finally:
        done.set()
        worker.join()


def restore(device, journal, log):
    log("正在恢复本次任务之前的 APK 和系统语言")
    try:
        with exclusive(device.serial), device.locale_tool():
            switch(device, APKS, journal, "restore", log)
    except Exception as exc:
        raise Stop("原环境恢复未完成，暂停接单并保留恢复记录。" + str(exc)) from exc


def recover(adb, log):
    """After a crash, never restore onto a different physical device."""
    device = select(adb)
    journal = Journal(STATE, device.identity)
    with exclusive("s50-local-device-" + device.identity):
        require(journal.path.is_file(), "恢复记录属于另一台设备，请连接原设备")
        record = json.loads(journal.path.read_bytes())
        candidates = {record[field]["pair"] for field in ("origin","before","target")
                      if "@" in record[field]["pair"]}
        require(len(candidates) <= 1, "恢复记录冲突")
        site, _, digest = next(iter(candidates), "CN-B").partition("@")
        with version(digest or "builtin", site):
            journal.load()
            restore(device, journal, log)
    require(not pending(), "还有其他设备未恢复")


@contextmanager
def prepare(job, dataset: Path, adb, download, ping, log):
    params = job["params"]
    require(job.get("taskType") == "dialogue-voice" and params.get("dialogue_adb_wake") is True
            and not params.get("dialogue_voiceprint") and not job.get("background"),
            "仅支持不注册声纹的 ADB 主对话")
    code = dataset_language(dataset)
    site, locale = TARGETS[code]
    require(not pending(), "仍有上次的待恢复记录")
    device = select(adb)
    journal = Journal(STATE, device.identity)

    def confirmed():
        check_stop()
        try:
            command = ping()["command"]
        except Exception as exc:
            raise Stop("无法再次核对任务，已终止自动切换") from exc
        if command == "stop":
            raise InterruptedError("设备准备时收到停止指令")
        require(command in (None,"pause"), "未知任务状态")
        return command

    with exclusive("s50-local-device-" + device.identity):
        with heartbeat(ping,log):
            try:
                # Cache files before changing the device. Version validation and
                # restore must use the exact same signed manifest.
                ensure_builtin(download, log)
                releases = ExitStack()
                chosen = releases.enter_context(version(params["dialogue_environment"], site, download))
            except Exception as exc:
                raise Stop("版本预检失败，未更改设备。" + str(exc)) from exc
        with releases:
            require(not journal.load(), "设备已有恢复记录")
            try:
                with exclusive(device.serial), heartbeat(ping,log):
                    pair = device.inspect(log)
                    compatible(pair,chosen)
                    require(all(device.permissions()), "请在 S50 核对麦克风及悬浮窗权限")
                    log(f"数据集 {code}，使用 {chosen} / {locale}")
                    while confirmed() == "pause":
                        threading.Event().wait(2)
                    with device.locale_tool():
                        switch(device, APKS, journal, code, log, selected=chosen)
                        require(device.state() == State(chosen,locale), "开播前站点或语言改变")
                    device.guard()
                yield confirmed()
            finally:
                if journal.path.is_file():
                    with heartbeat(ping,log):
                        restore(device, journal, log)
