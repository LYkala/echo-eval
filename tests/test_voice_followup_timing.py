"""First-stage follow-up changes. No Android device or audio hardware required."""
from threading import Condition
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from echo_eval.cases.dialogue_cases import DialogueCase, DialogueRound
from echo_eval.runner import dialogue_voice as voice


WAKE = dict(event="WAKE_ACCEPTED", device_pid=51, generation=2, request_id="r",
            session_id="s", time="1970-01-01 00:00:01.000 +0000")
STATE = dict(voice.FOLLOWUP_FIELDS, generation="2", stage="interaction", device="READY",
             cloudBotVoice="false", mediaWait="NOT_WAITING", activeRole="null", playedFrames="0")
LIVE = dict(event="interaction", device_pid=51, fields=STATE, log_time="01-01 00:00:02.000")


def test_normal_reply_still_needs_five_quiet_seconds(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(voice.time, "monotonic", lambda: now[0])
    normal = voice.ReplyQuietWindow()
    assert not normal.observe("a")
    now[0] = 2
    assert not normal.observe("a")
    now[0] = 5
    assert normal.observe("a")
    assert not normal.observe("b")


@pytest.mark.parametrize("event", [
    dict(LIVE, device_pid=52), dict(LIVE, log_time="bad"), dict(LIVE, log_time="01-01 00:00:00.999"),
    dict(LIVE, fields=dict(STATE, generation="3")), dict(LIVE, fields=dict(STATE, stage="stop_requested")),
    dict(LIVE, fields=dict(STATE, mic="NOT_READY")), dict(LIVE, fields=dict(STATE, admitted="false")),
])
def test_incomplete_or_conflicting_live_state_cannot_skip_file(event):
    assert not voice.FollowupStateLogs.live_current([LIVE, event], WAKE, 1000, 2500)


def test_real_time_preferred_but_stale_state_and_final_review_read_file(monkeypatch):
    read = Mock(return_value="2500\nfile-only-signal")
    monkeypatch.setattr(voice, "shell_bytes", read)
    monkeypatch.setattr(voice.time, "monotonic", lambda: 1.5)
    logs = voice.FollowupStateLogs()
    assert logs.read(None, [], WAKE, 1000, 0) == ["2500", "file-only-signal"]
    assert logs.read(None, [LIVE], WAKE, 1000, 0) == ["", "file-only-signal"]
    assert not logs.live_current([LIVE], WAKE, 1000, 4001)
    logs.final_review = True
    assert logs.read(None, [LIVE], WAKE, 1000, 0)[0] == "2500"
    assert read.call_count == logs.stats["adb_reads"] == 2
    assert logs.stats["live_hits"] == 1 and logs.stats["adb_read_ms"] >= 0


def test_interrupted_empty_final_uses_own_timer_and_rechecks_before_playback(tmp_path, monkeypatch):
    clock = [0.0]
    monitor = SimpleNamespace(items=[], adb=object(), condition=Condition(), check_live=lambda: None)
    monitor.mark = lambda: len(monitor.items)
    monkeypatch.setattr(voice.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(voice, "review_case_scores", lambda *a, **kw: None)
    log_reads = []
    def shell(adb, command, **kwargs):
        if command == "date +%s%3N":
            return "1000"
        log_reads.append(command)
        return "4000\n2000 t INFO 51-2 AISF_INTERACTION: " + " ".join(f"{k}={v}" for k, v in STATE.items())
    monkeypatch.setattr(voice, "shell_bytes", shell)

    def capture(*args, **kw):
        kw["before_question"](WAKE)
        if kw["row"].turn == 1:
            events = [dict(WAKE, event="INTERRUPT_STOPPED", observed_at_ms=1500),
                      dict(WAKE, event="ASR_FINAL", text="", complete=True, observed_at_ms=1800)]
            monitor.items.extend([*events, LIVE])
            idle = {}
            clock[0] = 1
            assert kw["next_phase"](events, idle) == "等待追问窗口"
            clock[0] = 2.999
            assert kw["next_phase"](events, idle) == "等待追问窗口"
            clock[0] = 3
            assert kw["next_phase"](events, idle) == "可追问"
            assert idle["reply_interrupted"] and not log_reads
        else:
            assert len(log_reads) == 1
        return dict(outcome="reply_unconfirmed", question_playback_started=True,
                    question_playback_completed=True, question_device_start_ms=1000, wake_event=WAKE)

    monkeypatch.setattr(voice, "capture_case", capture)
    case = DialogueCase("c", [DialogueRound(i, "正文", i, {}) for i in (1, 2)])
    record = voice.capture_multi(SimpleNamespace(), case, 1, tmp_path, set(), monitor, None)
    first = record["rounds"][0]
    assert record["played_rounds"] == 2
    assert first["followup_log_stats"]["adb_reads"] == 1
    assert first["followup_device_state"]["next_question_wait_ms"] == 0
    assert {"checkpoint", "followup_wait"} <= first["stage_timings_ms"].keys()
