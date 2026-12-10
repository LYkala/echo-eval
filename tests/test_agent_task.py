import io
import json
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from echo_eval.runner import agent_task
from echo_eval.runner.agent_coverage import DISCOVER_PROMPT, READY_PROMPT


def worker_input(monkeypatch, args, payload=None):
    monkeypatch.setattr(sys, "argv", ["agent_task", *args])
    output = io.BytesIO()
    monkeypatch.setattr(agent_task, "sys", SimpleNamespace(
        stdin=SimpleNamespace(buffer=io.BytesIO(json.dumps(payload).encode("utf-8"))),
        stdout=SimpleNamespace(buffer=output),
    ))
    return output


def test_listing_apps_does_not_require_s50_or_model(monkeypatch):
    output = worker_input(monkeypatch, ["--list-apps"])
    monkeypatch.setattr(agent_task, "configured_agent_apps", lambda: ["爱奇艺", "芒果TV"])
    load_model = Mock()
    monkeypatch.setattr(agent_task, "load_vl_eval_config", load_model)

    assert agent_task.main() == 0
    assert json.loads(output.getvalue()) == ["爱奇艺", "芒果TV"]
    load_model.assert_not_called()


def test_worker_wires_scope_and_device_to_coverage(tmp_path, monkeypatch):
    output = worker_input(monkeypatch, ["--run-dir", str(tmp_path)], {"scope": "app", "app": "芒果TV"})
    adb = Mock()
    adb.serial = "test-s50"
    adb.device_state.return_value = SimpleNamespace(ok=True)
    config = SimpleNamespace(resolved_serial="test-s50", adb_path="", connect_timeout_sec=5)
    monkeypatch.setattr(agent_task, "load_config", lambda: SimpleNamespace(adb=config))
    monkeypatch.setattr(agent_task, "load_vl_eval_config", lambda: {})
    monkeypatch.setattr(agent_task, "AdbClient", Mock(return_value=adb))
    resolve = Mock(return_value=SimpleNamespace(name="芒果TV", entry_utterance="打开芒果TV", package="com.mgtv.auto"))
    monkeypatch.setattr(agent_task, "resolve_agent_scope", resolve)
    foreground = Mock(side_effect=["com.mgtv.auto", "com.other"])
    monkeypatch.setattr(agent_task, "foreground_package", foreground)

    def run_coverage(name, entry, directory, **callbacks):
        assert (name, entry, directory) == ("芒果TV", "打开芒果TV", tmp_path)
        assert callbacks["follow_subpages"]
        assert callbacks["device_time"] is adb.device_system_time
        assert callbacks["read_secperf_log"] is adb.read_secperf_log
        callbacks["send_text"](entry)
        assert callbacks["in_scope"]()
        assert not callbacks["in_scope"]()
        callbacks["emit"]({"type": "result", "outcome": "succeeded"})

    monkeypatch.setattr(agent_task, "run_coverage", run_coverage)
    assert agent_task.main() == 0
    resolve.assert_called_once_with(adb, {"scope": "app", "app": "芒果TV"})
    adb.send_sec_control_text.assert_called_once_with("打开芒果TV")
    assert json.loads(output.getvalue())["outcome"] == "succeeded"


def test_coverage_error_is_persisted_as_worker_result(tmp_path, monkeypatch):
    output = worker_input(monkeypatch, ["--run-dir", str(tmp_path)], {"scope": "home"})
    adb = Mock()
    adb.device_state.return_value = SimpleNamespace(ok=True)
    monkeypatch.setattr(agent_task, "load_config", lambda: SimpleNamespace(
        adb=SimpleNamespace(resolved_serial="test-s50", adb_path=""),
    ))
    monkeypatch.setattr(agent_task, "load_vl_eval_config", lambda: {})
    monkeypatch.setattr(agent_task, "AdbClient", Mock(return_value=adb))
    monkeypatch.setattr(agent_task, "resolve_agent_scope", Mock(return_value=SimpleNamespace(
        name="S50 首页", entry_utterance="回到桌面", package="com.example.launcher",
    )))
    monkeypatch.setattr(agent_task, "run_coverage", Mock(side_effect=agent_task.CoverageError("候选列表格式无效")))

    assert agent_task.main() == 1
    result = json.loads(output.getvalue())
    assert result["outcome"] == "error"
    assert result["reason"] == "候选列表格式无效"


def test_discovery_uses_doubao_direct_output_without_modifying_other_requests(monkeypatch):
    emit = Mock()
    chat = Mock(return_value='{"candidates":[]}')
    monkeypatch.setattr(agent_task, "_print_event", emit)
    monkeypatch.setattr(agent_task, "chat_vision", chat)
    config = {"model_id": "doubao-seed-2.1-pro", "extra_body": {"other": True}}

    assert agent_task._ask_vision(config, DISCOVER_PROMPT, {}, []) == {"candidates": []}
    assert chat.call_args.args[0]["extra_body"] == {"other": True, "thinking": {"type": "disabled"}}
    assert config["extra_body"] == {"other": True}
    assert [(event.args[0]["stage"], event.args[0]["state"]) for event in emit.call_args_list] == [
        ("discovery", "started"), ("discovery", "finished"),
    ]

    agent_task._ask_vision(config, READY_PROMPT, {}, [])
    assert chat.call_args.args[0] is config
    explicit = {"model_id": config["model_id"], "extra_body": {"thinking": {"type": "enabled"}}}
    agent_task._ask_vision(explicit, DISCOVER_PROMPT, {}, [])
    assert chat.call_args.args[0] is explicit


def test_model_timeout_is_reported_with_stage_without_remote_error_body(monkeypatch):
    emit = Mock()
    monkeypatch.setattr(agent_task, "_print_event", emit)

    def fail(*_args, **_kwargs):
        raise agent_task.JudgeClientError("private provider response") from TimeoutError("private URL")

    monkeypatch.setattr(agent_task, "chat_vision", fail)
    with pytest.raises(agent_task.AgentTaskError, match="识别页面控件失败：模型请求超时") as error:
        agent_task._ask_vision({}, DISCOVER_PROMPT, {}, [])

    assert "private" not in str(error.value)
    assert emit.call_args.args[0]["stage"] == "discovery"
    assert emit.call_args.args[0]["state"] == "failed"
    assert emit.call_args.args[0]["reason"] == "模型请求超时"
