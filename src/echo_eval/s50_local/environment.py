"""Reversible environment changes outside the dialogue, voiceprint and recovery paths."""
from __future__ import annotations

import csv
import io
import json
import os
import zipfile
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import asdict

from . import privacy
from .catalog import site_of, TARGETS, Stop, assets, compatible, require, validate_locale
from .device import State


def dataset_language(path):
    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as z:
            matches = [item for item in z.infolist() if item.filename == "cases.csv"]
            require(len(matches) == 1 and matches[0].file_size <= 8_000_000, "需要唯一的根目录 cases.csv")
            raw = z.read(matches[0])
    else:
        require(path.suffix.lower() == ".csv" and path.stat().st_size <= 8_000_000,
                "请指定主对话 ZIP 或 cases.csv")
        raw = path.read_bytes()
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
    require((reader.fieldnames or []).count("language") == 1, "缺少唯一的 language 列")
    languages = {(row.get("language") or "").lower().strip().replace("_", "-") for row in reader}
    aliases = {"zh-cn": "zh", "ar-eg": "ar", "en-us": "en"}
    codes = {aliases.get(lang, lang) for lang in languages}
    require(len(codes) == 1 and codes <= TARGETS.keys(), "需要单一的中文、英语或埃及阿语数据集")
    return codes.pop()


def language_for(state):
    if site_of(state.pair) == "CN-B":
        return "zh"
    return "ar" if state.locales.split(",")[0].lower().split("-")[0] == "ar" else "en"


class Journal:
    """A new target may never replace the original pair and full ordered locale list."""
    def __init__(self, folder, identity):
        self.path = folder / (identity + ".json")
        self.identity = identity

    def load(self):
        if not self.path.exists():
            return None
        try:
            data = json.loads(self.path.read_bytes())
            require(data["device"] == self.identity and data["stage"] in ("switching", "active", "restoring"),
                    "恢复记录与设备不符或状态异常")
            for key in ("origin", "before", "target"):
                state = State(**data[key])
                compatible(state.pair, state.pair)
                validate_locale(state.locales)
                data[key] = state
            return data
        except (ValueError, TypeError, KeyError) as exc:
            raise Stop("无法读取恢复记录，已停止，原文件保留") from exc

    def save(self, origin, before, target, stage):
        data = dict(device=self.identity, stage=stage, origin=asdict(origin),
                    before=asdict(before), target=asdict(target))
        self.path.parent.mkdir(exist_ok=True, parents=True)
        temp = self.path.with_suffix(".tmp")
        with temp.open("w", encoding="utf8") as f:
            json.dump(data, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, self.path)

    def finish(self):
        os.replace(self.path, self.path.with_suffix(".restored"))


def trial(device, pair, language, pid, log):
    """Check a real unscored wake, including the dialog shown while instrumentation waits."""
    log("试唤醒开始，不播放测试音频，不计入批跑")
    for attempt in range(2):
        if attempt:
            pid = device.await_idle(pair)
        clicked = False
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(device.command, pair, pid, "wake")
            if not wait([pending], timeout=1.5).done and device.assistant_focused():
                try:
                    clicked = privacy.handle(device, language, log)
                except Stop:
                    # No automatic second tap if the screen changed mid-action.
                    if pending.result().get("outcome") == "OPENED":
                        device.command(pair, pid, "close")
                    raise
            result = pending.result()
        if result.get("outcome") == "OPENED" and result.get("connected") == "true":
            closed = device.command(pair, pid, "close")
            require((closed.get("outcome") == "CLOSED" and closed.get("stopSuccess") == "true"
                     and closed.get("remoteClosed") == "true") or
                    (closed.get("outcome") == "NO_ACTIVE_SESSION" and closed.get("activeMedia") == "false"),
                    "试唤醒收尾未确认，请等设备空闲再复查")
            device.await_idle(pair)
            log("试唤醒已打开并结束，后台恢复监听")
            return
        require(result.get("outcome") == "OPEN_PENDING" and not attempt,
                "未确认试唤醒成功，请核对助手连接、站点和权限")
        require(clicked or privacy.handle(device, language, log), "未识别到可处理的首次唤醒提示")
        log("等待先前的唤醒自然结束，再复核一次")
    raise Stop("试唤醒未完成")


def switch(device, folder, journal, code, log, *, selected=None):
    """Run inside the CLI's device lock. Recovery is explicit after a lost connection."""
    restoring = code == "restore"
    old = journal.load()
    require(not restoring or old, "这台设备没有待恢复的记录")
    current = device.state()
    origin = old["origin"] if old else current
    target = origin if restoring else State(*TARGETS[code])
    if selected:
        require(not restoring and site_of(selected) == target.pair, "所选 APK 与数据集语种不符")
        target = State(selected, target.locales)
    compatible(current.pair, target.pair)
    if old and not restoring:
        if old["stage"] == "active":
            require(current == old["target"], "实装状态已被外部修改，请先核实并恢复原环境")
        else:
            require(old["stage"] == "switching" and target == old["target"] and
                    current.pair in (old["before"].pair, target.pair) and
                    current.locales in (old["before"].locales, target.locales),
                    "上一次切换未完成，请恢复原环境或继续之前的目标")
    for pair in {origin.pair, target.pair, current.pair}:
        assets(folder, pair)
    log(f"当前 {current.pair} / {current.locales} → 目标 {target.pair} / {target.locales}")
    if current.pair != target.pair:
        require("install-multi-package" in device.bridge.run("help"), "本机 ADB 不支持原子多包安装")
    language = language_for(target)
    if current == target and device.pid() and device.assistant_focused():
        # A prior run may have stopped with the real prompt still visible.
        if privacy.handle(device, language, log):
            device.await_idle(target.pair)
    device.before_change(current.pair)
    require(device.state() == current, "准备期间设备状态改变，未执行切换")
    journal.save(origin, current, target, "restoring" if restoring else "switching")
    if current.pair != target.pair:
        log("正在成对覆盖主包和测试包，保留应用数据")
        device.install(assets(folder, target.pair))
        require(device.installed() == target.pair, "安装后文件或入口不一致，已停止")
    else:
        log("站点相同，跳过 APK 安装")
    if device.locale() != target.locales:
        log("切换系统语言并回读")
        device.set_locale(target.locales)
    require(device.state() == target, "启动前站点或语言不符")
    pid = device.start(target.pair)
    trial(device, target.pair, language, pid, log)
    require(device.state() == target, "试唤醒后环境改变，保留恢复记录")
    if restoring:
        journal.finish()
        log("已复核原包、原语言列表、测试入口和试唤醒")
    else:
        journal.save(origin, current, target, "active")
        log("环境准备完成，可开始本地验证。首个环境的恢复记录已保留")
