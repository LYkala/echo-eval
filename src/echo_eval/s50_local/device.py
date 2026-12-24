"""ADB operations for one pinned connection. No implicit reconnects or user switching."""
from __future__ import annotations

import hashlib
import os
import re
import secrets
import shutil
import subprocess
import time
from contextlib import contextmanager
from dataclasses import dataclass

from echo_eval.device.logs import PACKAGE, receipt_fields
from .catalog import site_of, DEX, TEST, Stop, component, identify, require, sha, validate_locale

SERVICE = PACKAGE + "/.wake.BackgroundWakeService"
LAUNCHER = PACKAGE + "/.egypt.LauncherBootstrapActivity"


@dataclass(frozen=True)
class State:
    pair: str
    locales: str


class Bridge:
    def __init__(self, adb="adb"):
        self.exe = shutil.which(adb)
        require(self.exe, "未找到 adb。请将 platform-tools 放在便携目录，或配置 PATH")
        self.exe = os.path.abspath(self.exe)

    def run(self, *args, timeout=15, cwd=None, allow_empty=False):
        try:
            result = subprocess.run([self.exe, *args], cwd=cwd, capture_output=True,
                                    stdin=subprocess.DEVNULL, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            raise Stop("ADB 超时，结果未知。请先检查实装状态，勿连续重试") from exc
        out = result.stdout.decode("utf-8", "replace").strip()
        if result.returncode and not (allow_empty and result.returncode == 1 and not out and not result.stderr):
            # Screen contents and raw device identifiers do not belong in the log.
            reason = re.search(rb"INSTALL_[A-Z_]+", result.stderr + result.stdout)
            raise Stop("ADB 未完成操作，请检查连接、权限和设备状态" +
                       (" " + reason[0].decode() if reason else ""))
        return out

    def devices(self):
        entries = []
        for line in self.run("devices", "-l").splitlines():
            parts = line.split()
            if len(parts) < 2 or line.startswith(("List of", "*")):
                continue
            transport = re.search(r"\btransport_id:(\d+)\b", line)
            entries.append((parts[0], parts[1], transport[1] if transport else None))
        return entries

    def select(self, serial=None):
        matches = [entry for entry in self.devices() if serial is None or entry[0] == serial]
        require(len(matches) == 1, "需连接一台 S50，多台设备请用 --serial 指定")
        serial, state, transport = matches[0]
        require(state == "device" and transport, "请授权 ADB，检查设备在线并使用支持 transport_id 的 platform-tools")
        return Device(self, serial, transport)


class Device:
    def __init__(self, bridge, serial, transport):
        self.bridge, self.serial, self.transport = bridge, serial, transport
        self.identity = self.fingerprint()
        self.helper = None

    def adb(self, *args, **kw):
        return self.bridge.run("-t", self.transport, *args, **kw)

    def shell(self, command, **kw):
        return self.adb("shell", command, **kw)

    def fingerprint(self):
        serial = self.shell("getprop ro.serialno")
        require(serial and serial.lower() not in ("unknown", "null", "0123456789abcdef") and set(serial) != {"0"}
                and self.shell("am get-current-user") == "0", "设备标识未知或当前用户不是设备主用户")
        return hashlib.sha256(serial.encode()).hexdigest()

    def guard(self):
        require(self.fingerprint() == self.identity, "设备已切换，暂停操作")

    def apk_path(self, package):
        raw = self.shell("pm path " + package)
        require(re.fullmatch(r"package:/[a-zA-Z0-9._/+=~-]+\.apk", raw),
                package + " 缺失、路径异常或含拆分包")
        return raw[8:]

    def installed(self):
        self.guard()
        paths, digests = [], []
        for pkg in (PACKAGE, TEST):
            path = self.apk_path(pkg)
            result = self.shell("sha256sum " + path).split()
            require(len(result) == 2 and result[1] == path and re.fullmatch("[0-9a-f]{64}", result[0]),
                    "无法核对已安装 APK 的文件摘要")
            paths.append(path)
            digests.append(result[0])
        pair = identify(digests)
        runners = [r.strip() for r in self.shell("pm list instrumentation " + PACKAGE).splitlines()
                   if r.strip().startswith("instrumentation:" + TEST + "/")]
        require(runners == [f"instrumentation:{component(pair)} (target={PACKAGE})"],
                "测试入口缺失、重复或站点与主包不匹配")
        require(paths == [self.apk_path(PACKAGE), self.apk_path(TEST)], "核对期间安装包已变化")
        return pair

    def inspect(self, log):
        sdk = self.shell("getprop ro.build.version.sdk")
        abi = self.shell("getprop ro.product.cpu.abilist")
        require(sdk.isdigit() and int(sdk) >= 31 and "armeabi-v7a" in abi.split(","),
                "设备系统版本或 ABI 不支持本次安装包")
        pair = self.installed()
        log(f"已核对设备 {self.identity[:10]}，安装组合 {pair}，Android API {sdk}")
        setting = self.shell("settings get system system_locales")
        prop = self.shell("getprop persist.sys.locale")
        log(f"系统语言记录 {setting or '未知'}，持久属性 {prop or '未知'}")
        mic, overlay = self.permissions()
        log("麦克风授权 " + ("已检测到" if mic else "待核实") + "，悬浮窗 " +
            ("已允许" if overlay else "待核实"))
        return pair

    def permissions(self):
        info = self.shell("dumpsys package " + PACKAGE)
        user = re.search(r"(?ms)^\s*User 0:.*?(?=^\s*User \d+:|\Z)", info)
        mic = bool(user and re.search(r"android\.permission\.RECORD_AUDIO:\s+granted=true\b", user[0]))
        ops = self.shell("cmd appops get --user 0 " + PACKAGE + " SYSTEM_ALERT_WINDOW")
        overlay = bool(re.search(r"(?m)^\s*SYSTEM_ALERT_WINDOW:\s+allow\b", ops))
        return mic, overlay

    @contextmanager
    def locale_tool(self):
        self.guard()
        path = "/data/local/tmp/s50-locale-" + secrets.token_hex(12) + ".dex"
        try:
            self.adb("push", str(DEX), path)
            check = self.shell(f"chmod 400 {path} && sha256sum {path}").split()
            require(check == [sha(DEX), path], "设备语言工具校验失败")
            self.helper = path
            yield
        finally:
            self.helper = None
            self.shell("rm -f " + path)

    def locale(self, tags=None):
        require(self.helper, "语言工具未就绪")
        args = ""
        if tags is not None:
            self.guard()
            args = " " + validate_locale(tags)
        out = self.shell("CLASSPATH=" + self.helper + " app_process /system/bin local.s50.S50Locale" + args)
        values = re.findall(r"(?m)^S50_LOCALES=([^\r\n]+)", out)
        require(len(values) == 1, "未取得系统实际语言列表")
        return validate_locale(values[0])

    def set_locale(self, tags):
        self.locale(tags)
        for _ in range(10):
            time.sleep(0.5)
            if self.locale() == tags:
                return
        raise Stop("系统未切换到目标语言，请检查设备权限或厂商限制")

    def state(self):
        return State(self.installed(), self.locale())

    def install(self, files):
        self.guard()
        require(len(files) == 2 and files[0].parent == files[1].parent, "安装包必须成对存放")
        # Relative paths avoid drive-letter separators in adb's multi-package parser.
        out = self.adb("install-multi-package", "-r", "-t", *(p.name for p in files),
                       cwd=files[0].parent, timeout=180)
        require(not re.search(r"(?i)failure|error|exception|unknown command", out),
                "多包安装失败，禁止退回到分开安装。请检查 platform-tools 和设备支持情况")

    def pid(self):
        pid = self.shell("pidof " + PACKAGE, allow_empty=True)
        require(not pid or re.fullmatch("[1-9][0-9]*", pid), "助手进程不唯一")
        return pid

    def command(self, pair, pid, op):
        require(op in ("probe", "wake", "close") and re.fullmatch("[1-9][0-9]*", pid), "无效的试唤醒参数")
        self.guard()
        raw = self.shell(f"am instrument -w --no-restart -e adbVoice {op} -e expectedPid {pid} "
                         + component(pair), timeout=30 if op == "wake" else 16)
        data = receipt_fields(raw)
        require(re.search(r"(?m)^INSTRUMENTATION_CODE: -1\s*$", raw)
                and data.get("pid") == pid and data.get("command") == op and self.pid() == pid,
                "未取得同一助手进程的有效回执，请检查前台、权限及隐私弹窗")
        return data

    def idle(self, pair, pid, ready=False):
        data = self.command(pair, pid, "probe")
        safe = dict(outcome="PROBED", activeMedia="false", windowVisible="false")
        if ready:
            safe.update(backgroundEnabled="true", runtimeAvailable="true", listening="true")
        return all(data.get(k) == v for k, v in safe.items())

    def before_change(self, pair):
        pid = self.pid()
        if pid:
            require(self.idle(pair, pid), "存在活动会话或无法确认助手空闲，请等任务结束")
        self.guard()

    def start(self, pair):
        self.guard()
        if site_of(pair) == "EG":
            out = self.shell("am start -W --user 0 -n " + LAUNCHER, timeout=25)
            require("Error" not in out and "Exception" not in out, "埃及版启动失败，请检查权限")
        mic, overlay = self.permissions()
        require(mic and overlay, "请在 S50 检查麦克风及悬浮窗权限，授权后重新执行本步骤")
        out = self.shell("am start-foreground-service --user 0 -n " + SERVICE)
        require(not re.search(r"(?i)error|exception|permission denial", out), "后台唤醒服务未启动")
        if site_of(pair) == "EG":
            self.shell("am broadcast -a com.huawei.action.LANUCHER_SHOW -p " + PACKAGE)
        return self.await_idle(pair)

    def await_idle(self, pair):
        for _ in range(12):
            time.sleep(1)
            pid = self.pid()
            if pid and self.idle(pair, pid, ready=True):
                return pid
        raise Stop("未确认后台监听或当前会话未结束，请检查设备前台与连接")

    def ui(self):
        # Remove the temporary tree on the same transport, never save XML to the PC.
        path = "/data/local/tmp/s50-window-" + secrets.token_hex(12) + ".xml"
        raw = self.shell(f"trap 'rm -f {path}' EXIT; uiautomator dump {path} >/dev/null && cat {path}",
                         timeout=18)
        require(0 < len(raw) <= 2_000_000, "无法读取弹窗，请手动处理")
        return raw

    def assistant_focused(self):
        dump = self.shell("dumpsys window windows")
        focus = re.findall(r"(?m)^\s*mCurrentFocus=(.+)$", dump)
        if not focus:
            focus = re.findall(r"(?m)^\s*mCurrentFocus=(.+)$", self.shell("dumpsys window"))
        return len(focus) == 1 and bool(re.search(r"(?<![\w.])" + re.escape(PACKAGE) + r"(?![\w.])", focus[0]))

    def tap(self, x, y):
        self.guard()
        require(self.assistant_focused(), "无法确认助手窗口独占焦点，未点击")
        self.shell(f"input tap {int(x)} {int(y)}")

    def notice_event(self):
        # Read only this tag. Never clear the device log or record its contents.
        lines = self.shell("logcat -d -v epoch -t \"$(($(date +%s)-15)).000\" VoicePrivacy:I '*:S'").splitlines()
        for line in reversed(lines):
            if "FIRST_WAKE_DIALOG_SHOWN" in line:
                return hashlib.sha256(line.encode()).digest()
        return None
