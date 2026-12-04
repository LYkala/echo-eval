import hashlib

import pytest

from echo_eval.runner import dialogue_voice as voice
from echo_eval.runner.voice_state import CaseTimingStream, readiness


PID = 51
DETECTED = dict(event="WAKE_DETECTED", device_pid=PID, wake_sequence=7)
ACCEPTED = dict(event="WAKE_ACCEPTED", device_pid=PID, wake_sequence=7, request_id="r")
STATE = ("stage=interaction lifecycle=ACTIVE admitted=true semantic=LISTENING "
         "mic=READY capture=CAPTURING playback=IDLE responsePending=true generation=4")


@pytest.mark.parametrize("age,pid,state,ready", [
    (100, PID, STATE, True),
    (100, PID, STATE.replace("playback=IDLE", "playback=PLAYING"), False),
    (100, PID, STATE.replace("admitted=true", "admitted=false"), False),
    (16000, PID, STATE, False),
    (100, PID + 1, STATE, False),
])
def test_current_wait_for_user_snapshot(monkeypatch, age, pid, state, ready):
    digest = "sha256_" + hashlib.sha256(b"r").hexdigest()[:32]
    output = f"100000\n{100000-age} date INFO {pid}-2 AISF_INTERACTION: {state} requestHash={digest}"
    monkeypatch.setattr(voice, "shell_bytes", lambda *a, **kw: output)
    context = voice.active_listening_context(None, PID)
    assert bool(context) == ready
    if ready:
        assert voice.request_scope(dict(request_id="r", generation=4), context) == "本次请求"
        assert voice.request_scope(dict(request_id="other", generation=4), context) == "其他请求"


def test_wake_at_current_marker_only(tmp_path):
    stream = CaseTimingStream(None, tmp_path)
    stream.check_live = lambda: None
    stream.items = [DETECTED]
    def listening(*args):
        return {"generation": 4}

    assert stream.wait_voice_wake(1, 0, set(), PID, listening) is None
    assert stream.wait_voice_wake(0, 0, set(), PID+1, listening) is None
    assert stream.wait_voice_wake(0, 0, set(), PID, lambda *a: None) is None
    assert stream.wait_voice_wake(0, 0, {stream.detected_key(DETECTED)}, PID, listening) is None
    wake = stream.wait_voice_wake(0, 0, set(), PID, listening)
    assert wake == dict(DETECTED, generation=4)
    assert voice.wake_latency(stream.items, wake) is None
    stream.items.append(dict(event="wake_attempt", device_pid=PID))
    assert stream.wait_voice_wake(0, 0, set(), PID, listening) is None
    stream.items.append(ACCEPTED)
    assert stream.wait_voice_wake(0, 0, set(), PID, listening) is ACCEPTED


def test_lifecycle_after_detected_wake():
    events = [DETECTED, dict(event="round_finished", device_pid=PID, attempt=1, log_time="1"),
              dict(event="listen_ready", device_pid=PID, log_time="2"),
              dict(event="service_state", device_pid=PID, state="LISTENING", log_time="3")]
    assert readiness(events, DETECTED)["status"] == "已就绪"
    events.append(dict(DETECTED, wake_sequence=8))
    assert readiness(events, DETECTED)["status"] == "已检测到其他唤醒"


@pytest.mark.parametrize("initial, late, enabled", [(ACCEPTED, None, True), (None, DETECTED, True), (None, None, False)])
def test_voice_wake_without_adb(initial, late, enabled):
    from unittest.mock import Mock

    stream = Mock()
    stream.wait_voice_wake.side_effect = [initial, late]
    result = {}
    wake = voice.confirm_dialogue_wake(stream, 0, 10, set(), PID, result, lambda _: None, enabled)
    assert wake == (initial or late)
    assert result == {"voice_wake_confirmed": bool(wake)}
    stream.adb.shell.assert_not_called()


@pytest.mark.parametrize("outcome, pid, status, event, ok", [
    ("OPENED", PID, -1, ACCEPTED, True),
    ("OPENED", PID, -1, None, False),
    ("OPENED", PID, -1, DETECTED, False),
    ("OPENED", PID + 1, -1, ACCEPTED, False),
    ("FAILED", PID, 0, ACCEPTED, False),
])
def test_adb_wake_requires_receipt_and_new_admission(outcome, pid, status, event, ok):
    from types import SimpleNamespace
    from unittest.mock import Mock

    stream = Mock()
    stream.mark.return_value = 23
    stream.wait_voice_wake.side_effect = [None, None, event]
    fields = f"command=wake outcome={outcome} pid={pid} connected=true".split()
    output = "\n".join("INSTRUMENTATION_RESULT: " + f for f in fields) + f"\nINSTRUMENTATION_CODE: {status}"
    stream.adb.shell.return_value = SimpleNamespace(stdout=output, stderr="", returncode=0)
    result = {}
    wake = voice.confirm_dialogue_wake(stream, 0, 10, set(), PID, result, lambda _: None, True)
    assert bool(wake) == ok and result["adb_wake_fallback"]["ok"] == ok
    assert not result["voice_wake_confirmed"]
    stream.adb.shell.assert_called_once()
    command = stream.adb.shell.call_args.args[0]
    assert "pidof com.huawei.aisf.voiceassistant" in command and "--no-restart -e adbVoice wake" in command
    if ok:
        assert stream.wait_voice_wake.call_args.args[0] == 23
