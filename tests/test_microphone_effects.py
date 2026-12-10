import json
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from echo_eval.runner import dialogue_voice as runner
from echo_eval.runner import microphone_effects as effects
from echo_eval.config import apply_runtime_overrides, export_config_dict, load_config


def test_default_input_uses_single_device_or_mapper_preference():
    api = Mock()
    api.waveInGetNumDevs.return_value = 1
    assert effects._default_input(api) == 0
    api.waveInMessage.assert_not_called()

    def preferred(_mapper, _message, index, _flags):
        index._obj.value = 1
        return 0

    api.waveInGetNumDevs.return_value = 2
    api.waveInMessage.side_effect = preferred
    assert effects._default_input(api) == 1
    api.waveInMessage.side_effect = None
    api.waveInMessage.return_value = 1
    with pytest.raises(OSError, match="无法确定默认麦克风"):
        effects._default_input(api)


@pytest.mark.parametrize("flag,expected", [(1, "disabled"), (0, "enabled"), (None, "unknown")])
def test_windows_effects_are_read_only_and_inverted(monkeypatch, flag, expected):
    api = Mock()
    api.waveInGetNumDevs.return_value = 1
    api.waveInGetDevCapsW.return_value = 1
    monkeypatch.setattr(effects, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(effects.ct, "WinDLL", lambda _: api, raising=False)
    monkeypatch.setattr(effects, "_endpoint_id", lambda *_: "input")
    read = Mock(side_effect=FileNotFoundError("driver") if flag is None else None,
                return_value=flag)
    monkeypatch.setattr(effects, "_disable_sysfx", read)
    info = effects.read_input_effects()
    assert info["state"] == expected
    read.assert_called_once_with("input")


@pytest.mark.parametrize("error", [AttributeError("waveInMessage"), OSError("winmm")])
def test_missing_audio_api_does_not_write(monkeypatch, error, capsys):
    monkeypatch.setattr(effects, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(effects.ct, "WinDLL", Mock(side_effect=error), raising=False)
    setter = Mock()
    monkeypatch.setattr(effects, "_turn_off_effects", setter)
    checks = []
    effects.check_input_effects(checks)
    assert "继续执行" in capsys.readouterr().out
    with pytest.raises(effects.AudioEnhancementsEnabled, match="未更改设置"):
        effects.check_input_effects(checks, "735", auto_disable=True)
    assert [row["state"] for row in checks] == ["unknown", "unknown"]
    setter.assert_not_called()


@pytest.fixture
def voice_batch(tmp_path, monkeypatch):
    source = tmp_path / "input.csv"
    source.write_text("stub", encoding="utf-8")
    args = SimpleNamespace(output=tmp_path, excel=source, no_quality=True)
    row = SimpleNamespace(turn=1, input_text="测试问句", metadata={})
    cases = [SimpleNamespace(case_id=i, rounds=[row]) for i in ("735", "736")]
    monitor = Mock()
    monitor.wait_ready.return_value = {"status": "已就绪"}
    capture = Mock(return_value=dict(outcome="reply_output_logged", question_playback_completed=True))
    probe = Mock()
    monkeypatch.setattr(effects, "read_input_effects", probe)
    monkeypatch.setattr(runner, "load_batch", lambda _: cases)
    monkeypatch.setattr(runner, "connected_adb", Mock())
    monkeypatch.setattr(runner, "WakeMonitor", lambda *_: nullcontext(monitor))
    monkeypatch.setattr(runner, "capture_case", capture)
    monkeypatch.setattr(runner, "progress", Mock())
    return args, probe, capture


@pytest.mark.parametrize("completed", [0, 1, 2])
def test_enabled_at_batch_or_case_boundary_preserves_results(voice_batch, completed, capsys):
    args, probe, capture = voice_batch
    # 0: before the batch; 1: before the first case; 2: before the second.
    probe.side_effect = [dict(state="disabled")] * completed + [dict(state="enabled", name="麦克风阵列")]
    assert runner.run(args) == 2
    summary = json.loads(next(args.output.glob("voice-*/summary.json")).read_bytes())
    played = max(0, completed - 1)
    assert capture.call_count == summary["executed"] == summary["passed"] == played
    assert summary["remaining_case_ids"] == ["735", "736"][played:]
    assert summary["failed"] == 0
    assert "麦克风阵列" in summary["stop_reason"]
    assert [check["case_id"] for check in summary["audio_checks"]] == [None, "735", "736"][:completed + 1]
    assert runner.progress.set_batch_phase.call_args.kwargs["phase"] == "audio_enhancements_enabled"
    assert "run: FAIL\n" + summary["stop_reason"] in capsys.readouterr().out
    if completed == 0:
        runner.connected_adb.assert_not_called()


def test_unknown_warns_and_rechecks_after_pause(voice_batch, capsys):
    args, probe, capture = voice_batch
    probe.side_effect = [dict(state="unknown", reason="驱动未提供"),
                         dict(state="disabled"), dict(state="disabled")]
    assert runner.run(args) == 0
    assert "驱动未提供" in capsys.readouterr().out
    assert capture.call_count == runner.progress.wait_if_paused.call_count == 2
    summary = json.loads(next(args.output.glob("voice-*/summary.json")).read_bytes())
    assert [row["state"] for row in summary["audio_checks"]] == ["unknown", "disabled", "disabled"]
    assert not summary["stop_reason"]


@pytest.mark.parametrize("boundary", [0, 1, 2])
def test_auto_disable_only_at_affected_boundary(voice_batch, monkeypatch, boundary):
    args, probe, capture = voice_batch
    args.auto_disable_mic_effects = True
    off = dict(state="disabled", endpoint_id="mic", disable_sysfx=1)
    on = dict(state="enabled", endpoint_id="mic", disable_sysfx=0)
    probe.side_effect = [off] * boundary + [on, off, off] + [off] * (2 - boundary)
    switch = Mock()
    monkeypatch.setattr(effects, "_turn_off_effects", switch)
    monkeypatch.setattr(effects, "time", SimpleNamespace(sleep=Mock(), monotonic=lambda: 0))
    assert runner.run(args) == 0
    switch.assert_called_once_with("mic")
    assert effects.time.sleep.call_count == 2
    assert capture.call_count == 2
    summary = json.loads(next(args.output.glob("voice-*/summary.json")).read_bytes())
    checks = summary["audio_checks"]
    assert [row["case_id"] for row in checks] == [None, "735", "736"]
    assert all(row["state"] == "disabled" for row in checks)
    assert checks[boundary]["initial_state"] == "enabled"
    assert checks[boundary]["auto_disable"] == "verified"
    assert not summary["remaining_case_ids"]


@pytest.mark.parametrize("problem", ["denied", "no_api", "switched", "rebound", "unknown"])
def test_auto_failure_never_consumes_the_next_case(voice_batch, monkeypatch, problem):
    args, probe, capture = voice_batch
    args.auto_disable_mic_effects = True
    off = dict(state="disabled", endpoint_id="mic")
    on = dict(state="enabled", endpoint_id="mic")
    errors = {"denied": PermissionError("denied"), "no_api": AttributeError("CoCreateInstance")}
    switch = Mock(side_effect=errors.get(problem))
    monkeypatch.setattr(effects, "_turn_off_effects", switch)
    monkeypatch.setattr(effects, "time", SimpleNamespace(sleep=Mock(), monotonic=lambda: 0))
    tail = {"denied": [on], "no_api": [on], "switched": [on, dict(off, endpoint_id="other")],
            "rebound": [on] + [off, on] * 4, "unknown": [dict(state="unknown", reason="未知")]}
    probe.side_effect = [off, off] + tail[problem]
    assert runner.run(args) == 2
    assert capture.call_count == 1
    summary = json.loads(next(args.output.glob("voice-*/summary.json")).read_bytes())
    assert summary["passed"] == 1 and summary["failed"] == 0
    assert summary["remaining_case_ids"] == ["736"]
    assert switch.call_count == int(problem != "unknown")
    if problem != "unknown":
        assert summary["audio_checks"][-1]["auto_disable"] == "failed"
    assert summary["stop_reason"]


def test_auto_disable_requires_local_boolean_and_survives_agent_export(tmp_path):
    path = tmp_path / "device.json"
    path.write_text("{}", encoding="utf8")
    config = load_config(path)
    key = "dialogue_auto_disable_mic_effects"
    assert apply_runtime_overrides(config, {key: True}).capture.dialogue_auto_disable_mic_effects is False
    path.write_text(json.dumps({"capture": {key: "false"}}), encoding="utf8")
    with pytest.raises(ValueError, match="自动关闭麦克风增强"):
        load_config(path)
    path.write_text(json.dumps({"capture": {key: True}}), encoding="utf8")
    path.write_text(json.dumps(export_config_dict(load_config(path))), encoding="utf8")
    assert load_config(path).capture.dialogue_auto_disable_mic_effects is True
