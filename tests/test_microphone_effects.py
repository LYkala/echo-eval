import json
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from echo_eval.runner import dialogue_voice as runner
from echo_eval.runner import microphone_effects as effects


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
    monkeypatch.setattr(effects, "_endpoint_guid", lambda *_: "input")
    read = Mock(side_effect=FileNotFoundError("driver") if flag is None else None,
                return_value=flag)
    monkeypatch.setattr(effects, "_disable_sysfx", read)
    info = effects.read_input_effects()
    assert info["state"] == expected
    read.assert_called_once_with("input")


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
