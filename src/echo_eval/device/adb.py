"""Wireless ADB helpers. Guards against Git Bash/MSYS path mangling."""
from __future__ import annotations

import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from typing import Sequence


class AdbError(RuntimeError):
    pass


@dataclass
class DeviceState:
    serial: str
    state: str

    @property
    def ok(self) -> bool:
        return self.state == "device"


def _adb_env() -> dict[str, str]:
    """Prevent MSYS/Git Bash from rewriting /sdcard paths passed to adb.exe."""
    env = os.environ.copy()
    env.setdefault("MSYS_NO_PATHCONV", "1")
    env.setdefault("MSYS2_ARG_CONV_EXCL", "*")
    return env


class AdbClient:
    def __init__(self, serial: str, adb_path: str = "") -> None:
        self.serial = serial
        self.adb_bin = adb_path.strip() or shutil.which("adb") or ""
        if not self.adb_bin:
            raise AdbError(
                "未找到 adb。请安装 Android platform-tools 并加入 PATH，"
                "或用 --adb 指定 adb.exe。"
            )

    def run(
        self,
        args: Sequence[str],
        *,
        check: bool = True,
        timeout: float | None = None,
        text: bool = True,
    ) -> subprocess.CompletedProcess[str]:
        cmd = [self.adb_bin, *args]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=text,
                timeout=timeout,
                env=_adb_env(),
                check=False,
            )
        except subprocess.TimeoutExpired as e:
            raise AdbError(f"adb 超时: {' '.join(cmd)}") from e
        if check and proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()
            raise AdbError(f"adb 失败 ({proc.returncode}): {' '.join(cmd)}\n{err}")
        return proc

    def connect(self, timeout_sec: float = 15) -> DeviceState:
        hostport = self.serial
        self.run(["connect", hostport], check=False, timeout=timeout_sec)
        deadline = time.time() + timeout_sec
        last = self.device_state()
        while time.time() < deadline:
            last = self.device_state()
            if last and last.ok:
                return last
            time.sleep(0.4)
            self.run(["connect", hostport], check=False, timeout=5)
        detail = last.state if last else "missing"
        raise AdbError(
            f"无线连接未就绪: {hostport} 当前状态={detail}。"
            "请确认设备与电脑同网、已开启无线调试，并在设备上允许调试。"
        )

    def devices(self) -> list[DeviceState]:
        proc = self.run(["devices"], check=True)
        out: list[DeviceState] = []
        for line in (proc.stdout or "").splitlines()[1:]:
            line = line.strip()
            if not line or line.startswith("*"):
                continue
            parts = line.split()
            if len(parts) >= 2:
                out.append(DeviceState(serial=parts[0], state=parts[1]))
        return out

    def device_state(self) -> DeviceState | None:
        for d in self.devices():
            if d.serial == self.serial:
                return d
        return None

    def shell(
        self,
        remote_cmd: str,
        *,
        check: bool = True,
        timeout: float | None = None,
    ) -> subprocess.CompletedProcess[str]:
        # Pass as one remote string so local shells do not split/convert pieces.
        return self.run(
            ["-s", self.serial, "shell", remote_cmd],
            check=check,
            timeout=timeout,
        )
