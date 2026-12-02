"""Best-effort handling of exposed skip controls just after a known app launch."""
from __future__ import annotations

import re
import time
import unicodedata
import uuid
import xml.etree.ElementTree as ET

from echo_eval.device.adb import AdbClient, AdbError

LAUNCH_AD_WINDOW_SEC = 5.0
_SKIP_TEXT = re.compile(r"(?:跳过(?:广告)?(?:\(?\d+(?:s|秒)?\)?)?|\d+(?:s|秒)后?跳过)", re.I)
_RESUMED = re.compile(r"(?:topResumedActivity|mResumedActivity|ResumedActivity)[^\n]*?\bu\d+\s+([\w.]+)/")
_BOUNDS = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")


def launch_app_name(text: str) -> str:
    match = re.fullmatch(r"(?:请|帮我)?(?:打开|启动)\s*(.+?)[。！!]?\s*", text.strip())
    return match[1].strip().strip("【】[]") if match else ""


def launch_package_from_utterance(text: str, packages: dict[str, str]) -> str:
    return packages.get(launch_app_name(text), "")


def _bounds(node: ET.Element) -> tuple[int, ...]:
    match = _BOUNDS.fullmatch(node.get("bounds", ""))
    return tuple(map(int, match.groups())) if match else ()


def find_skip_button(xml: str, package: str) -> tuple[int, int] | None:
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return None
    parents = {child: parent for parent in root.iter("node") for child in parent}
    app_nodes = [node for node in root.iter("node") if node.get("package") == package]
    app_bounds = [bounds for node in app_nodes if (bounds := _bounds(node))]
    if not app_bounds:
        return None
    width = max(box[2] for box in app_bounds)
    height = max(box[3] for box in app_bounds)
    coordinates = set()
    for node in app_nodes:
        labels = (node.get("text", ""), node.get("content-desc", ""))
        if not any(_SKIP_TEXT.fullmatch(re.sub(r"\s+", "", unicodedata.normalize("NFKC", label))) for label in labels):
            continue
        target = node
        while target.get("clickable") != "true" and target in parents:
            target = parents[target]
        if target.get("package") != package or target.get("clickable") != "true" or target.get("enabled") == "false":
            continue
        box = _bounds(target)
        if not box:
            continue
        left, top, right, bottom = box
        x, y = (left + right) // 2, (top + bottom) // 2
        in_right_corner = x >= width * 0.6 and (y <= height * 0.35 or y >= height * 0.65)
        if right > left and bottom > top and in_right_corner:
            coordinates.add((x, y))
    return next(iter(coordinates)) if len(coordinates) == 1 else None


def foreground_package(adb: AdbClient, timeout: float) -> str:
    result = adb.shell("dumpsys activity activities", timeout=timeout)
    match = _RESUMED.search(result.stdout or "")
    return match[1] if match else ""


def skip_launch_ad(adb: AdbClient, package: str) -> dict:
    deadline = time.monotonic() + LAUNCH_AD_WINDOW_SEC
    remote_xml = f"/data/local/tmp/echo-eval-{uuid.uuid4().hex}.xml"
    dumped = False

    def budget(maximum: float) -> float:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise AdbError("开屏广告查找窗口已结束")
        return min(remaining, maximum)

    try:
        while time.monotonic() < deadline:
            if foreground_package(adb, budget(1.5)) != package:
                time.sleep(0.25)
                continue
            dumped = True
            adb.shell(f"uiautomator dump --compressed {remote_xml}", timeout=budget(2.5))
            xml = adb.shell(f"cat {remote_xml}", timeout=budget(1)).stdout or ""
            position = find_skip_button(xml, package)
            if position is None or foreground_package(adb, budget(1.5)) != package:
                return {"package": package, "status": "no_match"}
            adb.tap(*position, timeout=budget(2))
            return {"package": package, "status": "clicked", "position": position}
        return {"package": package, "status": "not_foreground"}
    except AdbError as exc:
        return {"package": package, "status": "unavailable", "reason": str(exc)}
    finally:
        if dumped:
            try:
                adb.shell(f"rm -f {remote_xml}", check=False, timeout=1)
            except AdbError:
                pass
