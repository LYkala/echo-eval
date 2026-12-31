import csv
import json
from types import SimpleNamespace
from xml.etree.ElementTree import fromstring

import pytest

from echo_eval.cases.excel_cases import load_cases
from echo_eval.device import module_scan
from echo_eval.precondition import replay


def test_module_dataset_restores_viewport_before_test_stimulus(tmp_path, monkeypatch):
    location = {"package": "com.mgtv.auto", "tab": "热播", "vertical": 5, "row": 0, "horizontal": 0}
    dataset = tmp_path / "module.csv"
    with dataset.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["用例ID", "对象", "文本语料", "预期结果", "用例分类", "模块定位"])
        writer.writerow(["MOD-001", "芒果TV", "点击示例节目", "进入对应节目", "慢路径", json.dumps(location)])
    case, = load_cases(dataset)
    assert case.steps[0].text == "点击示例节目"
    assert case.path_labels == ["慢路径"]
    adb = object()
    calls = []
    monkeypatch.setattr(replay, "restore_module", lambda device, view: calls.append((device, view)))
    prepared = replay.prepare_case_precondition(case, SimpleNamespace(precondition=SimpleNamespace(enabled=False)), adb=adb)
    assert calls == [(adb, location)]
    assert prepared["opened_package"] == "com.mgtv.auto"


def test_scan_continues_when_near_identical_images_have_different_click_targets(monkeypatch):
    package = "com.example.video"
    view = 0
    frames = []

    def swipe(*_args):
        nonlocal view
        view = 1

    def read_tree(*_args):
        return fromstring(f'<hierarchy><node package="{package}" text="节目{view}" '
                          'clickable="true" bounds="[70,200][610,610]"/></hierarchy>')

    monkeypatch.setattr(module_scan, "_open_tab", lambda *_args: (1280, 800))
    monkeypatch.setattr(module_scan, "resolve_ffmpeg", lambda *_args: "ffmpeg")
    monkeypatch.setattr(module_scan, "read_tree", read_tree)
    monkeypatch.setattr(module_scan, "_sample", lambda *_args: (b"same visual thumbnail", bytes(64 * 40)))
    monkeypatch.setattr(module_scan, "module_swipe", swipe)
    cfg = SimpleNamespace(capture=SimpleNamespace(ffmpeg_path=""),
                          precondition=SimpleNamespace(resolved_packages_path=lambda: None))
    assert module_scan.scan_module(object(), cfg, "测试 App", "热播", package, 4, lambda _, frame: frames.append(frame)) == (package, True)
    assert [frame["nodes"][0]["labels"] for frame in frames] == [["节目0"], ["节目1"]]


def test_module_input_uses_adb_and_reports_permission_errors(monkeypatch):
    commands = []
    def shell(command, **kwargs):
        commands.append((command, kwargs))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(module_scan.time, "sleep", lambda _: None)
    adb = SimpleNamespace(shell=shell)
    module_scan.module_swipe(adb, 1280, 800, "up")
    module_scan.module_swipe(adb, 1280, 800, "down")
    module_scan.module_back(adb)
    assert [command for command, _ in commands] == [
        "input swipe 640 672 640 392 760", "input swipe 640 272 640 552 760", "input keyevent KEYCODE_BACK",
    ]
    adb.shell = lambda *_args, **_kwargs: SimpleNamespace(returncode=1, stdout="", stderr="SecurityException: INJECT_EVENTS")
    with pytest.raises(module_scan.ModuleScanError, match="拒绝了 ADB 返回"):
        module_scan.module_back(adb)


def test_execution_restores_tab_using_device_resolution_without_screencap(monkeypatch):
    package = "com.example.video"
    calls = []
    adb = SimpleNamespace(
        force_stop=lambda _package: None, launch_package=lambda *_args, **_kwargs: None,
        wm_size=lambda: "Physical size: 2560x1600\nOverride size: 1920x1200",
        tap=lambda *_args: pytest.fail("目标页签已经选中"),
    )
    tree = fromstring(f'<hierarchy rotation="1"><node package="{package}" text="热播" selected="true" bounds="[0,0][500,100]"/></hierarchy>')
    monkeypatch.setattr(module_scan.time, "sleep", lambda _: None)
    monkeypatch.setattr(module_scan, "skip_launch_ad", lambda *_args: None)
    monkeypatch.setattr(module_scan, "foreground_package", lambda *_args: package)
    monkeypatch.setattr(module_scan, "read_tree", lambda *_args: tree)
    monkeypatch.setattr(module_scan, "_png", lambda _: pytest.fail("用例执行期间不应调用 screencap"))
    monkeypatch.setattr(module_scan, "module_swipe", lambda _, *args: calls.append(args))
    assert module_scan.restore_module(adb, {"package": package, "tab": "热播", "vertical": 1},
                                      use_display_size=True) == (1200, 1920)
    assert calls == [(1200, 1920, "up")]
