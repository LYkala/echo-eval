from datetime import datetime, timedelta, timezone

import pytest

from echo_eval.runner import agent_coverage
from echo_eval.runner.agent_coverage import DISCOVER_PROMPT, READY_PROMPT, VERIFY_PROMPT, run_coverage


def candidate(target, utterance, expected, *, direction=None):
    result = {"target": target, "utterance": utterance, "expected": expected, "action": "click"}
    if direction:
        result.update(action="scroll", direction=direction)
    return result


def run_scripted(tmp_path, transitions, answer, *, follow_subpages=False, on_send=None, **callbacks):
    current = "outside"
    events = []
    commands = []

    def send(utterance):
        nonlocal current
        commands.append(utterance)
        if on_send:
            on_send(utterance)
        current = transitions.get((current, utterance), current)

    def capture(path):
        path.write_text(current, encoding="utf-8")

    def ask(prompt, context, images):
        frames = [image.read_text(encoding="utf-8") for image in images]
        if prompt == READY_PROMPT:
            assert current != "outside"
            return {"ready": frames[-1] != "ad" and len(set(frames)) == 1, "reason": "核对目标页面"}
        return answer(prompt, context, frames)

    run_coverage(
        "芒果TV", "打开芒果TV", tmp_path, capture=capture, send_text=send, ask=ask,
        emit=events.append, in_scope=lambda: current != "outside", follow_subpages=follow_subpages,
        sleep=lambda _seconds: None, **callbacks,
    )
    return events, commands


def test_restores_original_page_then_discovers_unique_scroll_targets(tmp_path):
    search = candidate("搜索", "点搜索", "打开搜索页")
    scroll = candidate("推荐列表", "上滑", "露出新推荐", direction="up")
    details = candidate("详情", "点详情", "显示详情窗口")
    new = candidate("继续观看", "点继续观看", "显示播放状态")

    def answer(prompt, _context, frames):
        if prompt == DISCOVER_PROMPT:
            return {
                "page": "推荐", "view": frames[-1],
                "candidates": {
                    "recommendations": [scroll, search, details],
                    "more": [search, new],
                    "playing": [new],
                }[frames[-1]],
            }
        assert prompt == VERIFY_PROMPT
        return {
            "outcome": "passed", "samePage": frames[-1] != "search",
            "reason": "截图出现了预期变化",
        }

    events, commands = run_scripted(tmp_path, {
        ("outside", "打开芒果TV"): "recommendations",
        ("recommendations", "点搜索"): "search",
        ("search", "返回"): "recommendations",
        ("recommendations", "上滑"): "more",
        ("more", "点继续观看"): "playing",
    }, answer)
    assert commands == ["打开芒果TV", "点搜索", "返回", "点详情", "上滑", "点继续观看"]
    assert events[-1]["outcome"] == "succeeded"
    assert events[-1]["coverage"] == {
        "discovered": 4, "executed": 4, "passed": 4, "failed": 0, "inconclusive": 0, "skipped": 0,
    }
    assert any(event.get("phase") == "restore" and event.get("outcome") == "passed" for event in events)


def test_recovers_scope_before_discovering_again_and_skips_sensitive_action(tmp_path):
    link = candidate("系统设置入口", "点设置", "打开系统设置")
    payment = candidate("立即支付", "点立即支付", "支付成功")
    signals = []

    def answer(prompt, _context, frames):
        if prompt == DISCOVER_PROMPT:
            assert frames == ["recommendations"]
            signals.append("discover")
            return {"page": "推荐", "view": "菜单", "candidates": [link, payment]}
        assert prompt == VERIFY_PROMPT
        assert frames == ["recommendations", "outside"]
        return {"outcome": "passed", "samePage": False, "reason": "出现系统设置页"}

    events, commands = run_scripted(tmp_path, {
        ("outside", "打开芒果TV"): "recommendations",
        ("recommendations", "点设置"): "outside",
    }, answer)
    assert signals == ["discover", "discover"]
    assert commands == ["打开芒果TV", "点设置", "打开芒果TV"]
    assert events[-1]["coverage"] == {
        "discovered": 2, "executed": 1, "passed": 1, "failed": 0, "inconclusive": 0, "skipped": 1,
    }


def test_explores_one_in_scope_subpage_before_resuming_parent_controls(tmp_path):
    search = candidate("搜索", "点搜索", "打开搜索页")
    detail = candidate("详情", "点详情", "显示详情窗口")
    history = candidate("历史", "点历史", "打开历史页")
    visited = []

    def answer(prompt, _context, frames):
        if prompt == DISCOVER_PROMPT:
            page = frames[-1]
            visited.append(page)
            return {
                "page": page, "view": page,
                "candidates": {"recommendations": [search, detail], "search": [history]}[page],
            }
        assert prompt == VERIFY_PROMPT
        return {"outcome": "passed", "samePage": frames[0] == frames[1], "reason": "可见目标变化"}

    events, commands = run_scripted(tmp_path, {
        ("outside", "打开芒果TV"): "recommendations",
        ("recommendations", "点搜索"): "search",
        ("search", "点历史"): "history",
        ("history", "返回"): "search",
        ("search", "返回"): "recommendations",
    }, answer, follow_subpages=True)
    assert commands == ["打开芒果TV", "点搜索", "点历史", "返回", "返回", "点详情"]
    assert visited == ["recommendations", "search", "search", "recommendations", "recommendations"]
    assert events[-1]["outcome"] == "succeeded"
    assert events[-1]["coverage"]["passed"] == 3


def test_failed_action_observes_four_times_but_does_not_resend_or_stop_next_target(tmp_path):
    search = candidate("搜索", "点搜索", "打开搜索页")
    recommendations = candidate("推荐", "点推荐", "出现推荐内容")

    def answer(prompt, context, _frames):
        if prompt == DISCOVER_PROMPT:
            return {"page": "首页", "view": "推荐", "candidates": [search, recommendations]}
        assert prompt == VERIFY_PROMPT
        outcome = "failed" if context["target"] == "搜索" else "inconclusive"
        return {"outcome": outcome, "samePage": True, "reason": "画面没有可辨认的变化"}

    events, commands = run_scripted(tmp_path, {("outside", "打开芒果TV"): "home"}, answer)
    assert commands == ["打开芒果TV", "点搜索", "点推荐"]
    assert [event["attempt"] for event in events if event["type"] == "verification"] == [1, 2, 3, 4] * 2
    assert events[-1]["coverage"]["failed"] == 1
    assert events[-1]["coverage"]["inconclusive"] == 1


def test_out_of_scope_start_does_not_send_images_for_discovery(tmp_path):
    def unexpected(*_args):
        raise AssertionError("设备未进入范围时不能调用模型")

    events, commands = run_scripted(tmp_path, {}, unexpected)
    assert commands == ["打开芒果TV"]
    assert events[-1]["outcome"] == "interrupted"
    assert events[-1]["coverage"]["executed"] == 0


def test_cancel_after_discovery_stops_before_any_candidate_is_dispatched(tmp_path):
    def answer(prompt, _context, _frames):
        assert prompt == DISCOVER_PROMPT
        (tmp_path / "stop.requested").touch()
        return {"page": "首页", "view": "推荐", "candidates": [candidate("搜索", "点搜索", "打开搜索页")]}

    events, commands = run_scripted(tmp_path, {("outside", "打开芒果TV"): "home"}, answer)
    assert commands == ["打开芒果TV"]
    assert events[-1]["outcome"] == "cancelled"


def test_refreshes_candidates_if_the_page_changed_before_dispatch(tmp_path):
    commands = []
    events = []
    discovery = []

    def capture(path):
        page = "首页" if path.name.startswith("initial") else "我的页面"
        path.write_text(page, encoding="utf-8")

    def ask(prompt, _context, images):
        frames = [image.read_text(encoding="utf-8") for image in images]
        if prompt == READY_PROMPT:
            return {"ready": len(set(frames)) == 1, "reason": "核对仍处于同一画面"}
        if prompt == DISCOVER_PROMPT:
            discovery.append(frames[-1])
            item = candidate("首页搜索", "点搜索", "打开搜索") if frames[-1] == "首页" else (
                candidate("历史记录", "点历史记录", "显示播放历史")
            )
            return {"page": frames[-1], "view": frames[-1], "candidates": [item]}
        return {"outcome": "passed", "samePage": True, "reason": "已出现历史记录"}

    run_coverage(
        "芒果TV", "打开芒果TV", tmp_path, capture=capture, send_text=commands.append, ask=ask,
        emit=events.append, in_scope=lambda: True, sleep=lambda _seconds: None,
    )
    assert commands == ["打开芒果TV", "点历史记录"]
    assert discovery == ["首页", "我的页面", "我的页面"]
    executed_step = next(event for event in events if event["type"] == "step")
    assert (tmp_path / executed_step["image"]).read_text(encoding="utf-8") == "我的页面"


def test_samples_device_clock_and_reports_secperf_after_verify_before_restoring(tmp_path, monkeypatch):
    start = datetime(2026, 12, 9, 10, 48, 43, tzinfo=timezone.utc)
    end = start + timedelta(milliseconds=100)
    timestamps = iter((start, end))
    timeline = []
    cloud = {"session_id": "example-session", "reply": "received"}

    def device_time():
        timeline.append("clock")
        return next(timestamps)

    def read_log():
        timeline.append("read")
        return "secperf fixture"

    def summarize(raw, steps, *, text_mode, enabled, window_sec):
        assert raw == "secperf fixture"
        assert steps == [{
            "index": 1, "text": "点搜索",
            "broadcast_started_at": "2026-12-09T18:48:43+08:00",
            "broadcast_returned_at": "2026-12-09T18:48:43.100000+08:00",
        }]
        assert text_mode and not enabled and window_sec >= 0
        return {"utterances": [{"cloud": cloud}]}

    def answer(prompt, _context, _frames):
        if prompt == DISCOVER_PROMPT:
            return {"page": "推荐", "view": "首页", "candidates": [candidate("搜索", "点搜索", "打开搜索页")]}
        timeline.append("verify")
        return {"outcome": "passed", "samePage": False, "reason": "已打开搜索页"}

    monkeypatch.setattr(agent_coverage, "summarize_secperf", summarize)
    events, _ = run_scripted(
        tmp_path, {
            ("outside", "打开芒果TV"): "home",
            ("home", "点搜索"): "search",
            ("search", "返回"): "home",
        }, answer, on_send=timeline.append, device_time=device_time, read_secperf_log=read_log,
    )
    assert timeline == ["打开芒果TV", "clock", "点搜索", "clock", "verify", "read", "返回"]
    annotation = next(event for event in events if event["type"] == "secperf")
    assert annotation["step"] == 1 and annotation["cloud"] == cloud
    assert events[-1]["coverage"]["passed"] == 1


@pytest.mark.parametrize("failure", ["clock", "log"])
def test_secperf_failure_keeps_visual_verdict_and_continues(tmp_path, failure):
    def device_time():
        if failure == "clock":
            raise OSError("clock unavailable")
        return datetime.now(timezone.utc)

    def read_log():
        assert failure == "log"
        raise OSError("log unavailable")

    def answer(prompt, _context, _frames):
        if prompt == DISCOVER_PROMPT:
            return {
                "page": "推荐", "view": "首页",
                "candidates": [candidate("搜索", "点搜索", "打开搜索页"), candidate("推荐", "点推荐", "出现推荐内容")],
            }
        return {"outcome": "passed", "samePage": True, "reason": "可见目标变化"}

    events, commands = run_scripted(
        tmp_path, {("outside", "打开芒果TV"): "home"}, answer,
        device_time=device_time, read_secperf_log=read_log,
    )
    assert commands == ["打开芒果TV", "点搜索", "点推荐"]
    assert events[-1]["coverage"]["passed"] == 2
    assert [(event["step"], failure + " unavailable" in event["error"])
            for event in events if event["type"] == "secperf"] == [(1, True), (2, True)]
