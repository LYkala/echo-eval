from pathlib import Path

import pytest

from echo_eval.runner.agent_task import AgentTaskError, run_task


def run_scripted_task(run_dir, answer):
    events = []
    utterances = []
    captures = []

    def capture(path: Path) -> None:
        captures.append(path.name)
        path.write_text(path.name, encoding="utf-8")

    run_task(
        "在芒果TV打开历史记录", run_dir, capture=capture, send_text=utterances.append,
        ask=answer, emit=events.append, sleep=lambda _: None,
    )
    return events, utterances, captures


def test_four_unmet_checks_interrupt_without_resending(tmp_path):
    planning_images = []

    def answer(prompt, context, images):
        if prompt.startswith("[S50_TASK_PLAN]"):
            planning_images.append(images[0].name)
            return {"action": "act", "utterance": "点击历史记录", "expected": "历史记录列表显示"}
        assert context["task"] == "在芒果TV打开历史记录"
        assert context["expected"] == "历史记录列表显示"
        assert images[0].name == "initial.png"
        assert images[1].is_file()
        return {"achieved": False, "reason": "画面仍停留在我的页面"}

    events, utterances, captures = run_scripted_task(tmp_path, answer)
    assert utterances == ["点击历史记录"]
    assert planning_images == ["initial.png"]
    assert captures == ["initial.png"] + [f"step-01-attempt-0{i}.png" for i in range(1, 5)]
    checks = [event for event in events if event["type"] == "verification"]
    assert [event["attempt"] for event in checks] == [1, 2, 3, 4]
    assert {event["outcome"] for event in checks} == {"failed"}
    assert events[-1]["outcome"] == "interrupted"
    assert all(event["elapsedMs"] >= 0 for event in checks)


def test_success_on_fourth_image_allows_replanning_from_that_image(tmp_path):
    tasks = iter((
        {"action": "act", "utterance": "点击我的", "expected": "我的标签被选中"},
        {"action": "act", "utterance": "点击历史记录", "expected": "历史记录列表显示"},
        {"action": "finish", "reason": "已打开历史记录"},
    ))
    planning_images = []

    def answer(prompt, context, images):
        if prompt.startswith("[S50_TASK_PLAN]"):
            planning_images.append(images[0].name)
            return next(tasks)
        if prompt.startswith("[S50_TASK_VERIFY]"):
            assert len(context["completedSteps"]) == 2
            assert [path.name for path in images] == ["initial.png", "step-02-attempt-01.png"]
            return {"achieved": True, "reason": "芒果TV历史记录列表显示"}
        passed = context["utterance"] == "点击历史记录" or context["attempt"] == 4
        return {"achieved": passed, "reason": "对照最新截图验证步骤"}

    events, utterances, _ = run_scripted_task(tmp_path, answer)
    assert utterances == ["点击我的", "点击历史记录"]
    assert planning_images == ["initial.png", "step-01-attempt-04.png", "step-02-attempt-01.png"]
    assert events[-1]["outcome"] == "succeeded"


def test_invalid_verification_is_an_error_rather_than_a_failed_check(tmp_path):
    def answer(prompt, _context, _images):
        if prompt.startswith("[S50_TASK_PLAN]"):
            return {"action": "act", "utterance": "点击我的", "expected": "我的标签被选中"}
        return {"achieved": "false", "reason": "模型错误地返回了字符串"}

    with pytest.raises(AgentTaskError, match="achieved 必须为布尔值"):
        run_scripted_task(tmp_path, answer)


def test_final_goal_is_verified_independently(tmp_path):
    def answer(prompt, context, images):
        if prompt.startswith("[S50_TASK_PLAN]"):
            return {"action": "finish", "reason": "疑似已经到达"}
        assert prompt.startswith("[S50_TASK_VERIFY]")
        assert context["task"] == "在芒果TV打开历史记录"
        assert len(images) == 1
        return {"achieved": False, "reason": "停留在热播页"}

    events, utterances, _ = run_scripted_task(tmp_path, answer)
    assert utterances == []
    assert events[-1]["outcome"] == "interrupted"
    assert "最终目标" in events[-1]["reason"]


def test_manual_stop_during_planning_prevents_dispatch(tmp_path):
    def answer(_prompt, _context, _images):
        (tmp_path / "stop.requested").touch()
        return {"action": "act", "utterance": "点击我的", "expected": "我的标签被选中"}

    events, utterances, _ = run_scripted_task(tmp_path, answer)
    assert utterances == []
    assert events[-1]["outcome"] == "cancelled"
