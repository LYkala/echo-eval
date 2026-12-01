import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from echo_eval.cases.excel_cases import CaseStep, EvalCase
from echo_eval.config import load_config
from echo_eval.precondition import deterministic
from echo_eval.runner import excel_runner


def test_capture_reads_device_clock_on_each_side_of_playback(tmp_path, monkeypatch):
    config_path = tmp_path / "device.yaml"
    config_path.write_text("adb:\n  host: test-device\n", encoding="utf-8")
    cfg = load_config(config_path)
    cfg.capture.local_dir = str(tmp_path / "captures")
    cfg.run.wake_enabled = False
    cfg.run.head_delay_sec = 0
    cfg.run.tail_sec = 0
    cfg.run.return_home_after_case = False
    cfg.asr.enabled = False
    cfg.mos.enabled = False

    events = []
    reference = datetime(2020, 1, 1, tzinfo=timezone.utc)
    timestamps = iter(reference + timedelta(seconds=s) for s in (0, 1.125, 2.875, 4.125, 5))

    def read_clock():
        events.append("device clock")
        return next(timestamps)

    def record(path, **kwargs):
        events.append("record")
        path.touch()
        return object(), object()

    def play(path, **kwargs):
        events.append(path)

    adb = Mock()
    adb.device_state.return_value = SimpleNamespace(ok=True)
    adb.device_system_time.side_effect = read_clock
    snapshots = iter([
        {"media_volume": {"index": 6}, "screen_brightness": {"value": 64}},
        {"media_volume": {"index": 7}, "screen_brightness": {"value": 64}},
        {"media_volume": {"index": 7}, "screen_brightness": {"value": 64}},
        {"media_volume": {"index": 7}, "screen_brightness": {"value": 128}},
    ])

    def read_controls(device):
        assert device is adb
        events.append("device state")
        return next(snapshots)

    monkeypatch.setattr(excel_runner, "AdbClient", Mock(return_value=adb))
    monkeypatch.setattr(excel_runner, "read_system_snapshot", read_controls)
    monkeypatch.setattr(excel_runner, "prepare_case_precondition", Mock(return_value={}))
    monkeypatch.setattr(excel_runner, "update_case", Mock())
    monkeypatch.setattr(excel_runner, "start_scrcpy_record", record)
    monkeypatch.setattr(excel_runner, "wait_scrcpy_record", Mock(return_value={}))
    monkeypatch.setattr(excel_runner, "probe_has_audio", Mock(return_value=False))
    monkeypatch.setattr(
        excel_runner, "synthesize_with_library",
        lambda text, *args, **kwargs: SimpleNamespace(
            path=f"{text}.wav", backend="test", duration_sec=1
        ),
    )
    monkeypatch.setattr(excel_runner, "play_audio_file", play)

    case = EvalCase(
        case_id="DEV-001",
        name="Device-clock playback",
        steps=[CaseStep("first", wait_sec=0), CaseStep("second", wait_sec=0)],
    )
    capture = excel_runner.capture_one_case(case, cfg, case_index=1, case_total=1)

    assert events == [
        "device clock", "record",
        "device state", "device clock", "first.wav", "device clock", "device state",
        "device state", "device clock", "second.wav", "device clock", "device state",
    ]
    timeline = json.loads((capture.run_dir / "timeline.json").read_text(encoding="utf-8"))
    assert timeline["clock_source"] == "s50_adb"
    assert timeline["record_started_at"] == reference.isoformat()
    assert [step["play_offset_sec"] for step in timeline["steps"]] == [1.125, 4.125]
    assert [step["play_end_offset_sec"] for step in timeline["steps"]] == [2.875, 5]
    assert timeline["steps"][0]["play_ended_at"] == "2020-01-01T00:00:02.875000+00:00"
    first, second = (step["device_state"] for step in timeline["steps"])
    assert first["before"]["media_volume"]["index"] == 6
    assert first["after"]["media_volume"]["index"] == 7
    assert second["before"]["screen_brightness"]["value"] == 64
    assert second["after"]["screen_brightness"]["value"] == 128


def test_text_broadcast_samples_latency_start_before_any_followup(tmp_path, monkeypatch):
    config_path = tmp_path / "device.yaml"
    config_path.write_text("adb:\n  host: test-device\nrun:\n  use_text_interface: true\n", encoding="utf-8")
    cfg = load_config(config_path)
    cfg.capture.local_dir = str(tmp_path / "captures")
    cfg.run.head_delay_sec = cfg.run.tail_sec = 0
    cfg.run.return_home_after_case = False
    cfg.asr.enabled = cfg.run.wake_enabled = cfg.latency.enabled = True
    cfg.latency.window_sec = 2
    cfg.mos.enabled = False

    reference = datetime(2020, 1, 1, tzinfo=timezone.utc)
    timestamps = iter(reference + timedelta(seconds=s) for s in (0, 0.25, 0.75, 3, 3.125))
    events = []
    adb = Mock()
    adb.device_state.return_value = SimpleNamespace(ok=True)

    def read_clock():
        events.append("clock")
        return next(timestamps)

    def record(path, **kwargs):
        events.append("record")
        path.touch()
        return object(), object()

    adb.device_system_time.side_effect = read_clock
    adb.send_sec_control_text.side_effect = lambda text: events.append(("broadcast", text))
    monkeypatch.setattr(excel_runner, "AdbClient", Mock(return_value=adb))
    monkeypatch.setattr(excel_runner, "prepare_case_precondition", Mock(return_value={}))
    monkeypatch.setattr(excel_runner, "update_case", Mock())
    monkeypatch.setattr(excel_runner, "start_scrcpy_record", record)
    monkeypatch.setattr(excel_runner, "wait_scrcpy_record", Mock(return_value={}))
    monkeypatch.setattr(excel_runner, "probe_has_audio", Mock(return_value=False))
    monkeypatch.setattr(excel_runner, "read_system_snapshot", lambda _: events.append("snapshot") or {})
    monkeypatch.setattr(excel_runner.time, "sleep", lambda sec: events.append(("wait", sec)))
    for name in ("select_wake_audio", "synthesize_with_library", "play_audio_file", "extract_asr_frames_from_video", "judge_asr_utterance"):
        monkeypatch.setattr(excel_runner, name, Mock(side_effect=AssertionError(name)))

    case = EvalCase(
        "TEXT-001", "文字指令", steps=[CaseStep("滑动到播客", wait_sec=0), CaseStep("返回", wait_sec=0)],
        expected="进入播客页\n回到上一级",
    )
    capture = excel_runner.capture_one_case(case, cfg, extract_frames_flag=False)
    assert events == [
        "clock", "record", "snapshot", "clock", ("broadcast", "滑动到播客"), "clock", ("wait", 2.0), "snapshot",
        "snapshot", "clock", ("broadcast", "返回"), "clock", ("wait", 2.0), "snapshot",
    ]
    timeline = json.loads((capture.run_dir / "timeline.json").read_text(encoding="utf-8"))
    assert timeline["input_mode"] == "text"
    assert timeline["wake"] is None
    assert timeline["steps"][0]["latency_started_at"] == "2020-01-01T00:00:00.750000+00:00"
    assert capture.tts_meta == []

    measure = Mock(return_value={"status": "measured", "latency_sec": 0.3})
    judge = Mock(return_value={"passed": True})
    monkeypatch.setattr(excel_runner, "measure_latency_offline", measure)
    monkeypatch.setattr(excel_runner, "judge_images", judge)
    assert excel_runner.judge_one_capture(capture, cfg).passed is True
    assert judge.call_args.kwargs["case_context"]["input_mode"] == "text"
    assert [call.kwargs["play_end_offset_sec"] for call in measure.call_args_list] == [0.75, 3.125]
    assert [call.kwargs["play_start_offset_sec"] for call in measure.call_args_list] == [0.25, 3.0]
    summary = json.loads((capture.run_dir / "latency_summary.json").read_text(encoding="utf-8"))
    assert summary["start_event"] == "text_broadcast_return"
    assert not (capture.run_dir / "asr_summary.json").exists()

    require_wake = Mock(side_effect=AssertionError("text mode must skip wake audio preflight"))
    monkeypatch.setattr(excel_runner, "require_wake_audio", require_wake)
    monkeypatch.setattr(excel_runner, "load_cases", Mock(return_value=[]))
    with pytest.raises(ValueError, match="未解析到任何用例"):
        excel_runner.run_excel(tmp_path / "test.csv", config_path=config_path)
    require_wake.assert_not_called()


def test_scrcpy_reapplies_volume_before_sending_case_text(tmp_path, monkeypatch):
    config_path = tmp_path / "device.yaml"
    config_path.write_text("adb:\n  host: test-device\nrun:\n  use_text_interface: true\n", encoding="utf-8")
    cfg = load_config(config_path)
    cfg.capture.local_dir = str(tmp_path / "captures")
    cfg.run.head_delay_sec = cfg.run.tail_sec = 0
    cfg.run.return_home_after_case = False
    cfg.mos.enabled = cfg.latency.enabled = False

    events = []
    current_volume = 40

    def set_volume(adb, index):
        nonlocal current_volume
        events.append(("set active volume", index))
        current_volume = index
        return f"set {index}"

    def send_text(text):
        nonlocal current_volume
        events.append(("broadcast", text))
        current_volume += 5

    def start_recording(path, **kwargs):
        events.append(("record", kwargs["require_audio"]))
        path.touch()
        return object(), object()

    adb = Mock()
    adb.device_state.return_value = SimpleNamespace(ok=True)
    adb.device_system_time.return_value = datetime(2020, 1, 1, tzinfo=timezone.utc)
    adb.send_sec_control_text.side_effect = send_text
    monkeypatch.setattr(excel_runner, "AdbClient", Mock(return_value=adb))
    monkeypatch.setattr(excel_runner, "prepare_case_precondition", Mock(return_value={"steps": [
        {"text": "亮度调到50%", "source": "deterministic:brightness", "ok": True},
        {"text": "音量调到50%", "source": "deterministic:volume", "ok": True},
    ]}))
    monkeypatch.setattr(excel_runner, "start_scrcpy_record", start_recording)
    monkeypatch.setattr(excel_runner, "wait_scrcpy_started", lambda *args: events.append("recording ready"))
    monkeypatch.setattr(excel_runner, "wait_scrcpy_record", Mock(return_value={"audio": True}))
    monkeypatch.setattr(excel_runner, "probe_has_audio", Mock(return_value=True))
    monkeypatch.setattr(excel_runner, "update_case", Mock())
    monkeypatch.setattr(
        deterministic, "read_media_volume", lambda adb, **kwargs: SimpleNamespace(
            index=current_volume, minimum=0, maximum=100,
        ),
    )
    monkeypatch.setattr(deterministic, "set_media_volume", set_volume)
    monkeypatch.setattr(
        excel_runner, "read_system_snapshot", lambda adb: {"media_volume": {"index": current_volume}},
    )

    case = EvalCase("SYS2-001", "调高音量", steps=[CaseStep("增大音量", wait_sec=0)])
    capture = excel_runner.capture_one_case(case, cfg, extract_frames_flag=False)

    assert events == [("record", True), "recording ready", ("set active volume", 50), ("broadcast", "增大音量")]
    assert capture.timeline["capture_audio"] is True
    assert capture.timeline["steps"][0]["device_state"] == {
        "before": {"media_volume": {"index": 50}},
        "after": {"media_volume": {"index": 55}},
    }
    precondition = json.loads((capture.run_dir / "precondition.json").read_text(encoding="utf-8"))
    assert precondition["recording_volume_steps"] == [{"text": "音量调到50%", "ok": True, "commands": ["set 50"]}]
