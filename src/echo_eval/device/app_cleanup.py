"""Remember the apps a case launches so both the runner and Web stop can close them."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from echo_eval.config import load_config
from echo_eval.device.adb import SEC_CONTROL_TEST_RECEIVER, AdbClient, AdbError
from echo_eval.device.launch_ads import foreground_package

_PROTECTED_PACKAGES = {"android", "com.android.systemui", SEC_CONTROL_TEST_RECEIVER.split("/", 1)[0]}


class CaseAppCleanup:
    def __init__(self, path: Path | None = None) -> None:
        env_path = os.environ.get("ECHO_EVAL_APP_CLEANUP_FILE")
        self.path = path or (Path(env_path) if env_path else None)
        self.packages: dict[str, None] = {}
        self.foreground_before_launch = ""
        if self.path is not None:
            try:
                saved = json.loads(self.path.read_text(encoding="utf-8"))
                if not isinstance(saved, dict) or not isinstance(saved.get("packages"), list):
                    raise ValueError("缺少待清理的包名列表")
                self.packages = dict.fromkeys(
                    p for p in saved["packages"] if isinstance(p, str) and p and p not in _PROTECTED_PACKAGES
                )
                before = saved.get("foreground_before_launch")
                self.foreground_before_launch = before if isinstance(before, str) else ""
            except FileNotFoundError:
                pass
            except (OSError, ValueError, TypeError) as exc:
                print(f"[echo-eval][warn] 读取 App 清理记录失败: {exc}", flush=True)

    def _save(self) -> None:
        if self.path is None:
            return
        try:
            if not self.packages and not self.foreground_before_launch:
                self.path.unlink(missing_ok=True)
                return
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({
                "packages": list(self.packages),
                "foreground_before_launch": self.foreground_before_launch,
            }), encoding="utf-8")
            tmp.replace(self.path)
        except OSError as exc:
            print(f"[echo-eval][warn] 保存 App 清理记录失败: {exc}", flush=True)

    def remember(self, package: str) -> None:
        if package and package not in _PROTECTED_PACKAGES and package not in self.packages:
            self.packages[package] = None
            self._save()

    def begin_foreground_check(self, adb: AdbClient) -> None:
        self.foreground_before_launch = _read_foreground_app(adb)
        if self.foreground_before_launch:
            self._save()

    def finish_foreground_check(self, adb: AdbClient) -> str:
        previous = self.foreground_before_launch
        if not previous:
            return ""
        self.foreground_before_launch = ""
        package = self._new_app(adb, previous)
        if package and package not in self.packages:
            self.packages[package] = None
        self._save()
        return package

    @staticmethod
    def _new_app(adb: AdbClient, previous: str) -> str:
        current = _read_foreground_app(adb)
        if current and current != previous and current not in _PROTECTED_PACKAGES:
            try:
                result = adb.shell(
                    "cmd package resolve-activity --brief -a android.intent.action.MAIN -c android.intent.category.HOME",
                    timeout=2,
                )
            except (AdbError, OSError) as exc:
                print(f"[echo-eval][warn] 无法识别桌面应用: {exc}", flush=True)
                return ""
            home = (result.stdout or "").strip().splitlines()
            if home and "/" in home[-1] and current != home[-1].strip().split("/", 1)[0]:
                return current
        return ""

    def stop(self, adb: AdbClient, *, case_id: str = "") -> list[dict[str, Any]]:
        self.finish_foreground_check(adb)
        results = []
        for package in reversed(tuple(self.packages)):
            try:
                adb.force_stop(package, timeout=3)
                del self.packages[package]
                results.append({"package": package, "ok": True})
                print(f"[echo-eval] force-stop package={package} case={case_id or '-'}", flush=True)
            except (AdbError, OSError) as exc:
                results.append({"package": package, "ok": False, "error": str(exc)})
                print(f"[echo-eval][warn] force-stop failed package={package} case={case_id or '-'}: {exc}", flush=True)
        if results:
            self._save()
        return results


def _read_foreground_app(adb: AdbClient) -> str:
    try:
        return foreground_package(adb, timeout=2)
    except (AdbError, OSError) as exc:
        print(f"[echo-eval][warn] 无法读取前台应用: {exc}", flush=True)
        return ""


def cleanup_interrupted_job(config_path: str, cleanup_path: str) -> None:
    cleanup = CaseAppCleanup(Path(cleanup_path))
    if cleanup.packages or cleanup.foreground_before_launch:
        cfg = load_config(config_path)
        cleanup.stop(AdbClient(serial=cfg.adb.resolved_serial, adb_path=cfg.adb.adb_path))
