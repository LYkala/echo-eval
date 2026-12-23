"""A failed wake may be retried, but a question must never be replayed."""
import json
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from echo_eval.cloud_agent import case_rows
from echo_eval.runner import dialogue_voice as voice
from echo_eval.runner.voice_followup import DialogueMonitor
from echo_eval.runner.voice_state import CaseTimingStream, finished_wake_attempt

PID = 6461


def event(name, **fields):
    return dict(event=name, device_pid=PID, log_time="22:05:54.163", **fields)


def receipt(command, **overrides):
    fields = dict(command=command, pid=PID, outcome="OPENED" if command == "wake" else "PROBED",
                  connected="true", listening="true", activeMedia="false",
                  runtimeAvailable="true", backgroundEnabled="true")
    fields.update(overrides)
    text = "".join(f"INSTRUMENTATION_RESULT: {k}={v}\n" for k, v in fields.items())
    return SimpleNamespace(returncode=0, stdout=text + "INSTRUMENTATION_CODE: -1\n", stderr="")


def ended():
    return [event("WAKE_DETECTED", wake_sequence=17), event("service_state", state="ROUND"),
            event("wake_attempt", attempt=28), event("WAKE_REQUESTED", wake_sequence=17),
            event("WAKE_ACCEPTED", generation=17, request_id="short", wake_sequence=17),
            event("round_finished", attempt=28), event("service_state", state="STARTING"),
            event("service_state", state="LISTENING")]


@pytest.mark.parametrize("events", [
    [], ended()[:5], ended()[:-1], ended()[:5] + ended()[6:],
    ended()[:5] + [event("round_finished", attempt=27)] + ended()[6:],
    ended() + [event("WAKE_DETECTED")], ended() + [event("TTS_FIRST_OUTPUT")],
    ended() + [event("WAKE_ACCEPTED", request_id="other")],
    ended() + [event("service_state", state="STOPPING")],
    ended() + [dict(ended()[-1], device_pid=23)],
    [event("WAKE_DETECTED", wake_sequence=16)] + ended(),
    [event("WAKE_DETECTED", wake_sequence=16)] + ended()[1:],
])
def test_ambiguous_attempt_cannot_be_retried(events):
    assert finished_wake_attempt(events, PID, set()) is None


def test_seen_wake_cannot_be_retried():
    assert finished_wake_attempt(ended(), PID, {("request", "short")}) is None


class MemoryStream(CaseTimingStream):
    """Use the actual in-memory event reader without spawning logcat."""
    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass


@pytest.mark.parametrize("second", ["fresh", "stale", "busy", "timeout", "race", "offline", "closed",
                                     "open_pending", "wrong_receipt"])
def test_105_retry_requires_idle_and_new_admission(tmp_path, monkeypatch, second):
    played = []
    monkeypatch.setitem(sys.modules, "winsound", SimpleNamespace(
        PlaySound=lambda path, _: played.append(Path(path).name), SND_FILENAME=1, SND_NODEFAULT=2))
    wav = tmp_path / "question.wav"
    wav.write_bytes(b"test")
    args = SimpleNamespace(wake_mode="adb", recover_ready_timeout=True, observe=1, audio_dir=tmp_path)
    row = SimpleNamespace(turn=1, input_text="问题", metadata={})
    case = SimpleNamespace(case_id="105", rounds=[row, row])
    adb = Mock(serial="test")
    stream = MemoryStream(adb, tmp_path)
    stream.check_live = Mock()
    stream.mark = lambda: len(stream.items)
    commands = []
    def shell(cmd, **kwargs):
        if "adbVoice probe" in cmd:
            commands.append("probe")
            if second == "race":
                stream.items.append(event("wake_attempt", attempt=29))
            return receipt("probe", activeMedia="true" if second == "busy" else "false")
        assert "adbVoice wake" in cmd and 20 < kwargs["timeout"] <= 25
        commands.append("wake")
        if commands == ["wake"]:
            stream.items.extend(ended())
            if second == "offline":
                stream.mark = Mock(side_effect=RuntimeError("logcat lost"))
            if second in ("open_pending", "wrong_receipt"):
                return receipt("wake", outcome="OPEN_PENDING", pid=PID if second == "open_pending" else 11)
            raise voice.AdbTimeoutError("adb 超时")
        if second == "timeout":
            raise voice.AdbTimeoutError("adb 超时")
        stream.items.append(event("WAKE_ACCEPTED", request_id="short" if second == "stale" else "fresh"))
        return receipt("wake")
    adb.shell.side_effect = shell
    if second == "stale":
        stream.wait_voice_wake = Mock(return_value=ended()[4])
    monkeypatch.setattr(voice, "dialogue_component", lambda _: "component")
    monkeypatch.setattr(voice, "CaseTimingStream", lambda *_: stream)
    monkeypatch.setattr(voice, "audio_file", lambda *_: wav)
    monkeypatch.setattr(voice, "log_cursor", lambda _: (0, None))
    monkeypatch.setattr(voice, "ensure_wake_service", lambda _: dict(pid=PID, already_running=True))
    monkeypatch.setattr(voice, "WindowsMicrophone", lambda _: nullcontext(SimpleNamespace(levels=[])))
    def read_players(*args):
        if second == "closed":
            stream.items.append(event("round_finished", attempt=29))
        return []
    monkeypatch.setattr(voice, "read_players", read_players)
    monkeypatch.setattr(voice, "wait_for_reply", Mock(return_value=("follow_up_ready", [])))
    monkeypatch.setattr(voice, "analyze_first_sound", Mock())
    monkeypatch.setattr(voice.time, "sleep", lambda _: None)
    seen = {("request", "previous")}
    result = voice.capture_case(args, case, 17, tmp_path / "turn-1", seen, True,
                                before_wake=lambda: True, row=row, session_adb=adb, close_at_end=False)
    if second in ("offline", "wrong_receipt"):
        assert commands == ["wake"]
    else:
        assert commands == (["wake", "probe"] if second in ("busy", "race") else ["wake", "probe", "wake"])
        first = result["wake_recovery"]["first_attempt"]
        if second == "open_pending":
            assert first["receipt"]["outcome"] == "OPEN_PENDING"
        else:
            assert first["timed_out"]
    if second in ("fresh", "open_pending"):
        assert played == ["question.wav"]
        assert result["wake_event"]["request_id"] == "fresh"
        assert ("request", "short") in seen
    else:
        assert not played and not result["question_playback_completed"]
        assert result["outcome"] == "boundary_unconfirmed"


@pytest.mark.parametrize("scenario", ["recover", "busy", "new_session", "wrong_pid"])
def test_343_revalidates_handover_and_keeps_unplayed_case_pending(tmp_path, monkeypatch, scenario):
    path = tmp_path / "progress.json"
    monkeypatch.setenv("ECHO_EVAL_PROGRESS_FILE", str(path))
    monkeypatch.setattr(voice.time, "sleep", lambda _: None)
    dataset = tmp_path / "input.csv"
    dataset.write_text("test")
    args = SimpleNamespace(wake_mode="adb", recover_ready_timeout=True, no_quality=True,
                           output=tmp_path / "captures", excel=dataset)
    cases = [SimpleNamespace(case_id=cid, rounds=[SimpleNamespace(input_text=cid, metadata={}, turn=1)])
             for cid in ["312", "343"]]
    monitor = DialogueMonitor(Mock(), tmp_path)
    monitor.mark = lambda: len(monitor.items)
    monitor.check_live = Mock()
    monitor.wait_ready = Mock(return_value=dict(status="未见完整就绪信号", device_pid=PID, attempt=28))
    calls = []
    def probe(*args, **kw):
        calls.append("probe")
        if len(calls) == 1 or scenario == "recover" and len(calls) == 3:
            return receipt("probe")
        if scenario == "new_session":
            monitor.items.append(event("WAKE_ACCEPTED", request_id="other"))
            return receipt("probe")
        if scenario == "wrong_pid":
            return receipt("probe", pid=77)
        return receipt("probe", activeMedia="true")
    monitor.adb.shell.side_effect = probe
    monkeypatch.setattr(voice, "dialogue_component", lambda _: "component")
    monkeypatch.setattr(voice, "connected_adb", Mock())
    monkeypatch.setattr(voice, "assistant_pids", lambda _: [str(PID)])
    monkeypatch.setattr(voice, "DialogueMonitor", lambda *_: nullcontext(monitor))
    monkeypatch.setattr(voice, "check_input_effects", Mock())
    monkeypatch.setattr(voice, "load_batch", lambda _: cases)
    def capture(args, case, index, directory, seen, strict, before_wake, **kw):
        if index == 1:
            assert not before_wake()
            monitor.items.extend(ended())
            return dict(outcome="reply_unconfirmed", wake_event=ended()[4], wake_mode="adb",
                        adb_wake=dict(ok=True), session_close=dict(ok=False, status="close 未确认",
                        receipt=dict(error="STOP_NOT_CONFIRMED")), question_playback_completed=True)
        directory.mkdir()
        voice.progress.update_case(index=index, case_id="343", name="343", status="running",
                                   device_status="running", run_dir=str(directory), touch_device_current=True)
        try:
            assert before_wake() and ("request", "short") in seen
        except voice.WakeBoundaryError as exc:
            (directory / "voice.json").write_text("{}")
            return dict(outcome="boundary_unconfirmed", error=str(exc), question_playback_completed=False)
        assert scenario == "recover"
        return dict(outcome="reply_output_logged", question_playback_completed=True)
    monkeypatch.setattr(voice, "capture_case", capture)
    assert voice.run(args) == 1
    summary = json.loads(next(args.output.glob("voice-*/summary.json")).read_bytes())
    progress = json.loads(path.read_bytes())
    assert summary["failed"] == 1 and summary["results"][0]["case_id"] == "312"
    probes = summary["results"][0]["wake_handover"]["preflight_probes"]
    if scenario == "recover":
        assert not summary["stop_reason"] and summary["played_rounds"] == 2
        assert summary["passed"] == 1 and progress["done"] == 2
        assert probes == ["未满足 activeMedia", "空闲"]
    else:
        assert len(probes) == (3 if scenario == "busy" else 1)
        assert summary["stop_reason"] and summary["remaining_case_ids"] == ["343"]
        row = progress["cases"][1]
        assert row["status"] == row["device_status"] == "pending" and "started_at" not in row
        assert progress["done"] == summary["executed"] == summary["played_rounds"] == 1
        client = Mock()
        assert case_rows(client, {"taskType": "dialogue-voice"}, tmp_path, progress, {"312"}, final=True) == []
        assert [c.args[2] for c in client.upload.call_args_list] == ["turn-1/voice.json"]


def test_unplayed_multiturn_preserves_diagnostics_but_no_result(tmp_path):
    folder = tmp_path / "captures" / "voice-1" / "17"
    files = {"turn-1/voice.json", "turn-1/timeline.json", "turn-1/steps/microphone.wav"}
    for name in files:
        path = folder / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.touch()
    client = Mock()
    row = dict(case_id="105", run_dir=str(folder), phase="wake_pending", status="pending")
    assert not case_rows(client, {"taskType": "dialogue-voice"}, tmp_path, {"cases": [row]}, set(), final=True)
    assert {call.args[2] for call in client.upload.call_args_list} == files
