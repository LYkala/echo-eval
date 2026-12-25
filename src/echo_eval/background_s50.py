"""Coordinates one signed, long-lived background instrumentation on the primary S50."""
from __future__ import annotations

from contextlib import contextmanager
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import threading
import time
from urllib.error import HTTPError
import uuid
from zipfile import BadZipFile, ZipFile
from zlib import error as ZipDataError

from echo_eval.device.adb import AdbClient


PACKAGE = "com.huawei.aisf.voiceassistant"
TEST_PACKAGE = "com.huawei.aisf.s50batch"
MODE = "echo_eval_background_v1"
FIXED_RATE_MODE = "echo_eval_background_fixed_rate_v2"
APK = "S50Background.apk"
FIXED_RATE_APK = "S50Background-fixed-rate-signed.apk"
OUTCOMES = {"output", "completed", "timeout", "rejected", "no_tx", "tool_error", "cancelled"}


def lost_claim(error: HTTPError) -> bool:
    body = getattr(error, "body", None)
    return error.code in (401, 403) or (
        error.code == 409 and (not isinstance(body, dict) or body.get("code") != "connection_stale")
    )


def tool_directory(root: Path) -> Path:
    return Path(os.environ.get("ECHO_EVAL_S50_BACKGROUND_DIR") or root / ".runtime" / "s50-background").expanduser()


def bundled_directory(root: Path) -> Path:
    return root / "tools" / "s50-background"


def sample_directory(root: Path, directory: Path) -> Path:
    if (os.environ.get("ECHO_EVAL_S50_BACKGROUND_DIR") or (directory / "manifest.json").exists()
            or (directory / "packets").exists()):
        return directory
    return bundled_directory(root)


def background_apk(root: Path, directory: Path, *, fixed_rate: bool = False) -> Path:
    local = directory / APK
    if fixed_rate:
        if _apk_supports_mode(local, FIXED_RATE_MODE):
            return local
        return bundled_directory(root) / FIXED_RATE_APK
    return local if local.is_file() else bundled_directory(root) / APK


def _apk_supports_mode(apk: Path, mode: str) -> bool:
    try:
        if not apk.is_file() or apk.stat().st_size > 8_000_000:
            return False
        with ZipFile(apk) as package:
            if package.getinfo("classes.dex").file_size > 8_000_000:
                return False
            code = package.read("classes.dex")
            v1 = any(re.fullmatch(r"META-INF/[^/]+\.(RSA|DSA|EC)", name) for name in package.namelist())
            v2 = package.start_dir >= 16 and package.fp is not None
            if v2:
                package.fp.seek(package.start_dir - 16)
                v2 = package.fp.read(16) == b"APK Sig Block 42"
            return mode.encode() in code and (v1 or v2)
    except (BadZipFile, ZipDataError, OSError, RuntimeError, ValueError, KeyError):
        return False


def available(root: Path, *, fixed_rate: bool = False) -> bool:
    directory = tool_directory(root)
    samples = sample_directory(root, directory)
    try:
        if not (samples / "manifest.json").is_file() or not (samples / "packets").is_dir():
            return False
    except OSError:
        return False
    mode = FIXED_RATE_MODE if fixed_rate else MODE
    return _apk_supports_mode(background_apk(root, directory, fixed_rate=fixed_rate), mode)


def prepare_payload(directory: Path, plan: dict) -> bytes:
    lanes = plan.get("lanes")
    timeout, interval = plan.get("timeout"), plan.get("interval")
    if (plan.get("engine") != "s50-batch" or not isinstance(lanes, list) or not 1 <= len(lanes) <= 10
            or type(timeout) is not int or not 3 <= timeout <= 90
            or type(interval) is not int or not 1 <= interval <= 60):
        raise ValueError("背景 S50 计划无效")
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8-sig"))
    by_id = {item["id"]: item for item in manifest}
    used = set()
    packets = []
    for lane in lanes:
        if not isinstance(lane, dict):
            raise ValueError("背景样本配置无效")
        slot, override = lane.get("slot"), lane.get("text", "")
        if type(slot) is not int or not 1 <= slot <= 10 or slot in used or not isinstance(override, str) or len(override) > 200:
            raise ValueError("背景样本配置无效")
        used.add(slot)
        sample_id = f"{slot:02d}"
        packet = json.loads((directory / "packets" / f"{sample_id}.json").read_text(encoding="utf-8-sig"))
        body = json.loads(packet["UserInputObject"])
        image, tree = body["data"]["content"]
        encoded = image["data"]
        if len(encoded) > 900_000:
            raise ValueError("背景样本图片超过大小限制")
        jpeg = base64.b64decode(encoded, validate=True)
        item = by_id[sample_id]
        if (packet["MessageType"] != "TaskAssignment" or packet["UserIntent"] != "33"
                or body["code"] != 200101 or body["data"]["appName"] != item["appName"]
                or image["type"] != "image" or tree["type"] != "uitree" or not tree["data"]
                or len(tree["data"]) != item["treeNodes"]
                or hashlib.sha256(jpeg).hexdigest() != item["jpegSha256"]):
            raise ValueError(f"背景样本 {sample_id} 与开发清单不一致")
        if override.strip():
            packet["UserInputText"] = override.strip()
        if not isinstance(packet["UserInputText"], str) or not packet["UserInputText"].strip():
            raise ValueError(f"背景样本 {sample_id} 缺少语料")
        packets.append(packet)
    return json.dumps({"timeout": timeout, "interval": interval, "packets": packets}, ensure_ascii=False).encode("utf-8")


class BackgroundRuntime:
    def __init__(self, adb: AdbClient, apk: Path, work: Path, plan: dict, post, log, *, plays_voice: bool):
        self.adb = adb
        self.work = work
        self.apk = apk
        self.plan = plan
        self.post = post
        self.log = log
        self.key = uuid.uuid4().hex[:24]
        self.prefix = f"cache/echo-bg-{self.key}"
        self.stop = threading.Event()
        self.process: subprocess.Popen | None = None
        self.thread: threading.Thread | None = None
        self.fixed_rate = plan.get("cadence") == "fixed-rate"
        self.acknowledged = 0
        self.installed = False
        self.plays_voice = plays_voice
        self.initial_services: set[str] = set()

    def command(self, *args, **kwargs):
        return self.adb.run(["-s", self.adb.serial, *args], **kwargs)

    def put(self, suffix: str, payload: bytes) -> None:
        target = self.prefix + suffix
        command = f"cat > {target}.tmp && mv {target}.tmp {target}"
        env = {**os.environ, "MSYS2_ARG_CONV_EXCL": "*", "MSYS_NO_PATHCONV": "1"}
        subprocess.run(
            [self.adb.adb_bin, "-s", self.adb.serial, "shell", "-T", "run-as", PACKAGE, "sh", "-c", shlex.quote(command)],
            input=payload, capture_output=True, env=env, check=True, timeout=8,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )

    def control(self, round_number: int) -> None:
        self.put(".ctl", json.dumps({"round": round_number}).encode("ascii"))

    def rate_control(self, active: bool, *, stop: bool = False) -> None:
        self.put(".ctl", json.dumps({
            "active": active, "acknowledged": self.acknowledged, "stop": stop,
        }).encode("ascii"))

    def services(self) -> set[str]:
        active = set()
        accessibility = self.command("shell", "dumpsys", "accessibility", timeout=5).stdout
        if ("AisAccessibilityService" in accessibility
                and not re.search(r"Crashed services:[^\r\n]*AisAccessibilityService", accessibility)):
            active.add("无障碍")
        if self.plays_voice:
            assistant = self.command("shell", "dumpsys", "activity", "services", PACKAGE, timeout=5).stdout
            if "BackgroundWakeService" in assistant and "isForeground=true" in assistant:
                active.add("语音唤醒")
        return active

    def status(self, *, allow_exit: bool = False) -> dict:
        result = self.command("shell", "run-as", PACKAGE, "cat", self.prefix + ".out", check=False, timeout=5)
        data = {} if result.returncode else json.loads(result.stdout)
        if data.get("state") == "error":
            phase = re.sub(r"[^a-z_]", "", str(data.get("phase", "")))[:40]
            detail = str(data.get("failure", ""))[:350]
            raise RuntimeError(f"S50 背景初始化或运行失败 {phase} {detail}".strip())
        if not allow_exit and self.process is not None and self.process.poll() is not None:
            raise RuntimeError("S50 背景测试进程已退出，请查看 background-instrument.log")
        return data

    def open(self, payload: bytes) -> None:
        packages = self.command("shell", "pm", "list", "packages", TEST_PACKAGE, timeout=8).stdout.splitlines()
        if "package:" + TEST_PACKAGE in packages:
            raise RuntimeError("S50 已安装同名测试 APK，请确认没有其他并发测试")
        if not self.command("shell", "run-as", PACKAGE, "pwd", timeout=8).stdout.strip().endswith("/" + PACKAGE):
            raise RuntimeError("S50 助手需要开发提供的调试构建")
        if not self.command("shell", "pidof", PACKAGE, check=False, timeout=5).stdout.strip():
            raise RuntimeError("请先启动 S50 助手，背景流需要接入已运行的助手进程")
        self.initial_services = self.services()
        install = self.command("install", "-t", str(self.apk), timeout=45)
        if "Success" not in install.stdout:
            raise RuntimeError("S50 背景测试 APK 安装失败")
        self.installed = True
        self.put(".in", payload)
        self.rate_control(False) if self.fixed_rate else self.control(0)
        args = [self.adb.adb_bin, "-s", self.adb.serial, "shell", "am", "instrument", "--no-restart", "-w", "-r",
                "-e", "run", self.key, "-e", "mode", FIXED_RATE_MODE if self.fixed_rate else MODE,
                TEST_PACKAGE + "/.S50Batch"]
        with (self.work / "background-instrument.log").open("wb") as output:
            self.process = subprocess.Popen(args, stdout=output, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        expires = time.monotonic() + 38
        while time.monotonic() < expires:
            if self.status().get("state") == "ready":
                missing = self.initial_services - (self.services() if self.initial_services else set())
                if not missing:
                    self.thread = threading.Thread(target=self.loop, daemon=True, name="s50-background")
                    self.thread.start()
                    return
                if expires - time.monotonic() <= 3:
                    raise RuntimeError("S50 启动背景流后未恢复" + "、".join(sorted(missing)) + "服务，主测尚未开始")
            self.rate_control(False) if self.fixed_rate else self.control(0)
            time.sleep(1)
        raise RuntimeError("S50 背景运行时初始化超时，主测尚未开始")

    def loop(self) -> None:
        try:
            if self.fixed_rate:
                self.tick_rate()
            else:
                self.tick_legacy()
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            self.log(f"S50 背景流停止（{type(error).__name__}），见现场背景日志。")
            (self.work / "background-error.log").write_text(str(error)[:1000], encoding="utf-8")
            try:
                self.post("background-error")
            except (OSError, TimeoutError):
                pass
        finally:
            if not self.stop.is_set():
                try:
                    self.rate_control(False, stop=True) if self.fixed_rate else self.control(0)
                except (OSError, subprocess.SubprocessError):
                    pass

    def report_rate(self, data: dict) -> dict:
        return self.post("background-tick", launched=data.get("launched", 0), batches=data.get("batches", []))

    def tick_rate(self) -> None:
        while not self.stop.is_set():
            data = self.status()
            try:
                permit = self.report_rate(data)
            except HTTPError as error:
                if lost_claim(error):
                    return
                if error.code == 400:
                    raise RuntimeError("云端拒绝了固定频率背景流的批次结果") from error
            except (OSError, TimeoutError):
                pass  # Let the last device lease expire if the cloud stays unreachable.
            else:
                if self.stop.is_set():
                    return
                reported, active = permit.get("reported"), permit.get("active")
                if type(reported) is not int or reported < self.acknowledged or type(active) is not bool:
                    raise RuntimeError("云端返回的固定频率背景流状态无效")
                self.acknowledged = reported
                self.rate_control(active)
            self.stop.wait(2)

    def tick_legacy(self) -> None:
        round_number = 0
        next_batch = 0.0
        while not self.stop.is_set():
            data = self.status()
            if self.stop.is_set():
                return
            if round_number and data.get("state") == "batch" and data.get("round") == round_number:
                outcomes = data.get("outcomes")
                if (not isinstance(outcomes, list) or len(outcomes) != len(self.plan["lanes"])
                        or any(not isinstance(value, str) or value not in OUTCOMES for value in outcomes)):
                    raise RuntimeError("背景 S50 回包统计格式无效")
                try:
                    response = self.post("background-result", round=round_number, outcomes=outcomes)
                except HTTPError as error:
                    if lost_claim(error):
                        return
                    if error.code == 400:
                        raise RuntimeError("云端拒绝了背景批次结果") from error
                    response = {}
                except (OSError, TimeoutError):
                    response = {}
                if response.get("ok"):
                    next_batch = time.monotonic() + self.plan["interval"]
                    round_number = 0
            if self.stop.is_set():
                return
            try:
                permit = self.post("background-begin",
                                   pollOnly=bool(round_number or time.monotonic() < next_batch))
            except HTTPError as error:
                if lost_claim(error):
                    return
                permit = {}
            except (OSError, TimeoutError):
                permit = {}
            if self.stop.is_set():
                return
            if not round_number and type(permit.get("round")) is int:
                round_number = permit["round"]
            self.control(round_number if permit.get("active") else 0)
            self.stop.wait(2)

    def close(self) -> None:
        self.stop.set()
        if self.thread:
            self.thread.join(25)
        if not self.installed:
            return
        try:
            self.rate_control(False, stop=True) if self.fixed_rate else self.control(-1)
        except (OSError, subprocess.SubprocessError):
            pass
        if self.process:
            try:
                self.process.wait(12)
            except subprocess.TimeoutExpired:
                try:
                    self.process.kill()
                    self.process.wait(4)
                except (OSError, subprocess.SubprocessError):
                    self.log("S50 背景测试进程未确认退出，请查看现场日志。")
            if self.fixed_rate:
                try:
                    self.report_rate(self.status(allow_exit=True))
                except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                    self.log("S50 背景流最后一批结果未确认上传。")
        try:
            self.command("shell", "run-as", PACKAGE, "rm", "-f",
                         *(self.prefix + suffix for suffix in (".in", ".out", ".ctl", ".ctl.tmp", ".out.tmp")),
                         check=False, timeout=8)
            result = self.command("uninstall", TEST_PACKAGE, timeout=20)
            if "Success" not in result.stdout:
                self.log("S50 背景测试 APK 卸载状态需要检查。")
        except (OSError, RuntimeError):
            self.log("S50 背景测试 APK 未确认清理，请检查设备连接。")
        if self.process and self.initial_services:
            try:
                for _ in range(4):
                    missing = self.initial_services - self.services()
                    if not missing:
                        return
                    time.sleep(1)
                self.log("助手服务未恢复：" + "、".join(sorted(missing)))
            except (OSError, RuntimeError):
                self.log("S50 助手服务未确认恢复，请检查设备连接。")


@contextmanager
def background_runtime(root: Path, adb: AdbClient, work: Path, plan: dict, post, log, *, plays_voice: bool):
    fixed_rate = plan.get("cadence") == "fixed-rate"
    if not available(root, fixed_rate=fixed_rate):
        raise RuntimeError("本机缺少已签名的固定频率版 S50 背景 APK 或配套样本" if fixed_rate
                           else "本机缺少可用的已签名 S50Background.apk 或配套样本")
    directory = tool_directory(root)
    apk = background_apk(root, directory, fixed_rate=fixed_rate)
    runtime = BackgroundRuntime(adb, apk, work, plan, post, log, plays_voice=plays_voice)
    payload = prepare_payload(sample_directory(root, directory), plan)
    try:
        runtime.open(payload)
        log("S50 常驻背景运行时已就绪，开始启动主测。")
        yield
    finally:
        runtime.close()
