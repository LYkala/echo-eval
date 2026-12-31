"""ADB navigation shared by module discovery and case replay."""
from __future__ import annotations

import re
import struct
import subprocess
import time
import unicodedata
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Callable

from echo_eval.capture.frames import resolve_ffmpeg
from echo_eval.config import AppConfig, load_object_packages, load_packages_map
from echo_eval.device.adb import AdbClient, AdbError
from echo_eval.device.launch_ads import foreground_package, skip_launch_ad


MAX_FRAMES = 40
MAX_SWIPES = 40
PACKAGE = re.compile(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z0-9_]+)+")
BOUNDS = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")


class ModuleScanError(RuntimeError):
    pass


def normalized(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).split()).casefold()


def package_for(cfg: AppConfig, app: str, override: str = "") -> str:
    config = cfg.precondition.resolved_packages_path()
    apps = {**load_object_packages(config), **load_packages_map(config)}
    package = override or next((value for name, value in apps.items() if normalized(name) == normalized(app)), "")
    if not PACKAGE.fullmatch(package):
        raise ModuleScanError(f"找不到「{app}」的 Android 包名，请在模块测试中填写包名。")
    return package


def _box(node):
    match = BOUNDS.fullmatch(node.get("bounds", ""))
    return tuple(map(int, match.groups())) if match else (0, 0, 0, 0)


def _labels(node):
    text = node.get("text", "").strip()
    descriptions = (part.strip() for part in node.get("content-desc", "").split("#"))
    return list(dict.fromkeys(filter(None, [text, *descriptions])))


def read_tree(adb: AdbClient, package: str, *, compressed: bool = True) -> ET.Element:
    filename = f"/data/local/tmp/echo-module-{uuid.uuid4().hex}.xml"
    option = "--compressed " if compressed else ""
    command = f"trap 'rm -f {filename}' EXIT; uiautomator dump {option}{filename} >/dev/null && cat {filename}"
    data = adb.run(["-s", adb.serial, "exec-out", command], text=False, timeout=16).stdout
    try:
        xml = ET.fromstring(data)
    except ET.ParseError as error:
        raise ModuleScanError("无法读取 S50 当前界面树，请检查页面是否存在遮挡或持续动画。") from error
    if not any(node.get("package") == package for node in xml.iter("node")):
        raise ModuleScanError("当前页面不属于目标 App，已停止页面操作。")
    return xml


def _png(adb: AdbClient) -> bytes:
    data = adb.run(["-s", adb.serial, "exec-out", "screencap", "-p"], text=False, timeout=18).stdout
    if len(data) < 32 or not data.startswith(b"\x89PNG\r\n\x1a\n") or data[-8:-4] != b"IEND":
        raise ModuleScanError("ADB 未返回完整的 S50 截图。")
    return data


def screen_thumbnail(image: bytes, ffmpeg: str) -> bytes:
    sample = subprocess.run([
        ffmpeg, "-hide_banner", "-loglevel", "error", "-i", "pipe:0", "-vf", "scale=64:40,format=gray",
        "-frames:v", "1", "-threads", "1", "-f", "rawvideo", "pipe:1",
    ], input=image, capture_output=True, timeout=12, check=True).stdout
    if len(sample) != 64 * 40:
        raise ModuleScanError("无法从 S50 截图生成用于检测滚动的图像。")
    return sample


def _sample(adb: AdbClient, ffmpeg: str) -> tuple[bytes, bytes]:
    image = _png(adb)
    return image, screen_thumbnail(image, ffmpeg)


def same_screen(before: bytes, after: bytes, row: int = 0) -> bool:
    # Use the median of tile changes so moving banners and floating controls don't extend the walk.
    start, end = (max(0, row // 25 - 2), min(40, row // 25 + 3)) if row else (6, 39)
    changes = [sum(abs(before[y * 64 + x] - after[y * 64 + x])
                   for y in range(top, min(top + 4, end)) for x in range(left, left + 8))
               / (min(4, end - top) * 8)
               for top in range(start, end, 4) for left in range(0, 64, 8)]
    return sorted(changes)[len(changes) // 2] < 4.0


def _send_input(adb: AdbClient, command: str, action: str) -> None:
    result = adb.shell(command, check=False, timeout=10)
    detail = "\n".join(filter(None, (result.stderr, result.stdout))).strip()
    if "SecurityException" in detail or "INJECT_EVENTS" in detail:
        raise ModuleScanError(f"S50 拒绝了 ADB {action}，请检查设备的远程输入授权。")
    if result.returncode != 0:
        raise ModuleScanError(f"ADB {action}失败（退出码 {result.returncode}）：{detail[:300]}")


def module_back(adb: AdbClient) -> None:
    _send_input(adb, "input keyevent KEYCODE_BACK", "返回")


def module_swipe(adb: AdbClient, width: int, height: int, direction: str, row: int = 0) -> None:
    x, y = width // 2, height * row // 1000
    points = {
        "up": (x, height * 84 // 100, x, height * 49 // 100),
        "down": (x, height * 34 // 100, x, height * 69 // 100),
        "left": (width * 79 // 100, y, width * 30 // 100, y),
        "right": (width * 30 // 100, y, width * 79 // 100, y),
    }[direction]
    _send_input(adb, f"input swipe {' '.join(map(str, points))} 760", "滑动")
    time.sleep(0.75)


def _open_tab(adb: AdbClient, package: str, tab: str, *, use_display_size: bool = False) -> tuple[int, int]:
    adb.force_stop(package)
    adb.launch_package(package, prefer_settings_intent=package == "com.android.speaker.settings")
    time.sleep(1.3)
    skip_launch_ad(adb, package)
    if use_display_size:
        sizes = re.findall(r"(?:Physical|Override) size:\s*(\d+)x(\d+)", adb.wm_size())
        if not sizes:
            raise ModuleScanError("无法通过 ADB 获取 S50 的显示尺寸。")
        width, height = map(int, sizes[-1])
    else:
        width, height = struct.unpack_from(">II", _png(adb), 16)
    header_swipes = 0
    for _ in range(7):
        try:
            tree = read_tree(adb, package)
        except ModuleScanError:
            time.sleep(0.8)
            continue
        if use_display_size and tree.get("rotation") in {"1", "3", "90", "270"}:
            viewport_width, viewport_height = height, width
        else:
            viewport_width, viewport_height = width, height
        matching = [node for node in tree.iter("node") if node.get("package") == package and
                    normalized(tab) in map(normalized, _labels(node)) and node.get("enabled") != "false"]
        if matching:
            # Tabs generally share the top bar with other navigation labels.
            node = min(matching, key=lambda item: (_box(item)[1], _box(item)[0]))
            left, top, right, bottom = _box(node)
            if right > left and bottom > top:
                if node.get("selected") != "true" and node.get("checked") != "true":
                    adb.tap((left + right) // 2, (top + bottom) // 2)
                    time.sleep(1)
                if foreground_package(adb, 5) != package:
                    raise ModuleScanError("打开指定页签后，前台应用发生变化。")
                return viewport_width, viewport_height
        # Only drag a declared horizontal navigation container near the top.
        rows = [row for row in _horizontal_rows(tree, viewport_width, viewport_height) if row < 230]
        if rows:
            module_swipe(adb, viewport_width, viewport_height, "left" if header_swipes < 3 else "right", rows[0])
            header_swipes += 1
        else:
            # A cold launch can expose a splash or an empty header before the tabs are loaded.
            time.sleep(0.8)
    raise ModuleScanError(f"找不到界面树中的同名页签「{tab}」。请检查页签名称和 App 版本。")


def _horizontal_rows(tree, width, height) -> list[int]:
    rows = set()
    for node in tree.iter("node"):
        left, top, right, bottom = _box(node)
        if node.get("scrollable") != "true" or right - left < width * 0.55 or not 0 < bottom - top < height * 0.5:
            continue
        children = [_box(child) for child in node.findall("node")]
        horizontal = "Horizontal" in node.get("class", "") or any(
            abs(a[1] - b[1]) < 35 and abs(a[0] - b[0]) > width * 0.15
            for a, b in zip(children, children[1:])
        )
        if horizontal:
            rows.add(round((top + bottom) * 500 / height))
    return sorted(rows)


def _nodes(tree, package: str) -> list[dict]:
    nodes = []
    for node in tree.iter("node"):
        if node.get("package") != package or node.get("enabled") == "false":
            continue
        box = _box(node)
        if box[2] <= box[0] or box[3] <= box[1]:
            continue
        labels = _labels(node)
        clickable = node.get("clickable") == "true" and not any(
            child.get("clickable") == "true" for child in node.findall(".//node"))
        if labels or clickable:
            nodes.append(dict(labels=[label[:180] for label in labels[:8]], box=box, clickable=clickable,
                              resource=node.get("resource-id", "").split("/")[-1][:100]))
    return nodes[:250]


def visible_clicks(tree, package: str, height: int, row: int = 0) -> frozenset:
    start, end = ((row - 120) / 1000, (row + 120) / 1000) if row else (0.16, 1.0)
    return frozenset(
        (tuple(normalized(label) for label in node["labels"]), node["box"][0] // 32, node["box"][1] // 32)
        for node in _nodes(tree, package)
        if node["clickable"] and node["labels"] and start <= (node["box"][1] + node["box"][3]) / (2 * height) <= end
    )


def video_title_key(text: str) -> str:
    return "".join(character for character in normalized(text) if unicodedata.category(character)[0] in "LMN")


def visible_module_labels(tree: ET.Element, package: str, width: int, height: int) -> frozenset[tuple[str, int, int]]:
    """Collect live App labels with their approximate positions, including text inside cards."""
    labels = set()
    for node in tree.iter("node"):
        if node.get("package") != package or node.get("visible-to-user") == "false" or node.get("enabled") == "false":
            continue
        left, top, right, bottom = _box(node)
        x, y = (left + right) // 2, (top + bottom) // 2
        if not (left < right and top < bottom and 0 <= x < width and 0 <= y < height):
            continue
        for label in _labels(node):
            labels.add((label, x // 24, y // 24))
    return frozenset(labels)


def video_label_key(label: str) -> str:
    # Some cards append an accessibility action or playback status to the title.
    title = re.split(r"\s*[，,；;|｜]\s*(?=点击播放|立即播放|播放视频|更新至)", label, maxsplit=1)[0]
    return video_title_key(title)


def scan_module(adb: AdbClient, cfg: AppConfig, app: str, tab: str, override: str, max_frames: int,
                emit: Callable[[bytes, dict], None], guard: Callable[[], None] = lambda: None) -> tuple[str, bool]:
    if type(max_frames) is not int or not 1 <= max_frames <= MAX_FRAMES:
        raise ModuleScanError("模块截屏上限不合法。")
    package = package_for(cfg, app, override)
    ffmpeg = resolve_ffmpeg(cfg.capture.ffmpeg_path)
    width, height = _open_tab(adb, package, tab)
    count = 0
    complete = True

    def emit_frame(image, tree, vertical, row=0, horizontal=0):
        nonlocal count
        emit(image, {"index": count, "width": width, "height": height, "vertical": vertical,
                     "row": row, "horizontal": horizontal, "nodes": _nodes(tree, package)})
        count += 1

    base, signature = _sample(adb, ffmpeg)
    for vertical in range(MAX_SWIPES):
        guard()
        tree = read_tree(adb, package)
        emit_frame(base, tree, vertical)
        if count >= max_frames:
            return package, False
        for row in (item for item in _horizontal_rows(tree, width, height) if 235 <= item <= 900):
            previous = signature
            clicks = visible_clicks(tree, package, height, row)
            moved = 0
            for horizontal in range(1, 9):
                guard()
                module_swipe(adb, width, height, "left", row)
                image, current = _sample(adb, ffmpeg)
                next_tree = read_tree(adb, package)
                visible = visible_clicks(next_tree, package, height, row)
                if same_screen(previous, current, row) and clicks == visible:
                    break
                moved = horizontal
                emit_frame(image, next_tree, vertical, row, horizontal)
                if count >= max_frames:
                    return package, False
                previous = current
                clicks = visible
            else:
                complete = False
            for _ in range(moved):
                module_swipe(adb, width, height, "right", row)
        _, signature = _sample(adb, ffmpeg)
        clicks = visible_clicks(tree, package, height)
        for _ in range(2):
            guard()
            module_swipe(adb, width, height, "up")
            base, current = _sample(adb, ffmpeg)
            if not same_screen(signature, current) or clicks != visible_clicks(read_tree(adb, package), package, height):
                signature = current
                break
        else:
            return package, complete
    return package, False


def restore_module(adb: AdbClient, location: dict, *, use_display_size: bool = False) -> tuple[int, int]:
    package, tab = location.get("package", ""), location.get("tab", "")
    vertical, row, horizontal = (location.get(key, 0) for key in ("vertical", "row", "horizontal"))
    if not isinstance(package, str) or not PACKAGE.fullmatch(package) or not isinstance(tab, str) or not 0 < len(tab) <= 80:
        raise ModuleScanError("模块定位中的应用或页签不正确。")
    if not all(type(value) is int and 0 <= value <= cap for value, cap in [(vertical, MAX_SWIPES), (row, 900), (horizontal, 8)]) or (horizontal and row < 235):
        raise ModuleScanError("模块定位中的滑动序号不正确。")
    width, height = _open_tab(adb, package, tab, use_display_size=use_display_size)
    for _ in range(vertical):
        module_swipe(adb, width, height, "up")
    for _ in range(horizontal):
        module_swipe(adb, width, height, "left", row)
    tree = read_tree(adb, package)
    anchor = location.get("anchor")
    if isinstance(anchor, str) and anchor and not any(normalized(anchor) in map(normalized, _labels(node))
                                                      for node in tree.iter("node") if node.get("package") == package):
        raise ModuleScanError(f"当前屏找不到采集时的元素「{anchor}」，内容可能已经刷新。")
    return width, height
