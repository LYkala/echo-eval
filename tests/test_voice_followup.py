from types import SimpleNamespace
from threading import Condition

import pytest

from echo_eval.cases.dialogue_cases import DialogueCase, DialogueRound
from echo_eval.runner import dialogue_voice as voice
from echo_eval.runner.voice_followup import DialogueMonitor, drained_tracks, follow_status


def presentation(phase):
    state = "LISTENING" if phase == "FOLLOW_UP" else phase
    return DialogueMonitor.parse_event(f"12-03 20:01:01.000 51 120 I VoiceCore: presentation state={state} phase={phase} revision=2")


def test_followup_requires_all_fields_after_this_reply():
    fields = dict(voice.FOLLOWUP_FIELDS, stage="interaction", device="BUFFERING")
    assert voice.post_reply_ready(fields, 2001, 2000)
    assert not voice.post_reply_ready(fields, 1999, 2000)
    assert not voice.post_reply_ready(fields, 2000, 2000)
    assert not voice.post_reply_ready(fields, 2001, 0)
    for key in voice.FOLLOWUP_FIELDS:
        assert not voice.post_reply_ready(dict(fields, **{key: "UNKNOWN"}), 2001, 2000)


def test_reply_anchor_excludes_previous_turn_and_wake_output():
    common = dict(request_id="r", session_id="s", utterance=2, time="1970-01-01 00:00:01.500 +00:00")
    final = dict(common, event="ASR_FINAL", text="正文")
    out = dict(common, event="TTS_FIRST_OUTPUT")
    def anchor(events, floor=1000, excluded=()):
        return voice.latest_body_reply_ms(events, {"request_id": "r"}, excluded, floor)
    assert anchor([out, final]) == 1500
    assert not anchor([out, final], floor=2000)
    assert not anchor([out, final], excluded={("s", 2)})
    assert not anchor([out, dict(final, text="小翼管家")])
    assert not anchor([dict(out, request_turn="other"), final])
    assert not anchor([dict(out, request_id="other"), final])


@pytest.mark.parametrize("close, count, live", [(False, 3, False), (False, 3, True), (True, 1, False)])
def test_one_wake_per_case_and_scoped_turn_windows(tmp_path, monkeypatch, close, count, live):
    monitor = SimpleNamespace(items=[], adb=object(), condition=Condition(), check_live=lambda: None)
    monitor.mark = lambda: len(monitor.items)
    ready = " ".join(f"{k}={v}" for k,v in voice.FOLLOWUP_FIELDS.items())
    def shell(adb, cmd, **kw):
        if cmd == "date +%s%3N" or live:
            return "1000"
        return "2000 stamp INFO 51-1 AISF_INTERACTION: stage=interaction generation=3 " + ready
    monkeypatch.setattr(voice, "shell_bytes", shell)
    wake = dict(event="WAKE_ACCEPTED", request_id="same", device_pid=51, generation=3,
                time="1970-01-01 00:00:00.700 +00:00")
    rows = [DialogueRound(i, f"question {i}", i, {}) for i in (1, 2, 3)]
    calls = []

    def capture(args, case, index, path, seen, strict, before_wake, **kw):
        row = kw["row"]
        assert kw["close_at_end"] == (row.turn == len(case.rounds))
        calls.append((row.turn, kw["inherited_wake"], bool(before_wake)))
        if before_wake:
            before_wake()
        excluded = kw["before_question"](wake)
        assert excluded == {("s", i) for i in range(1, row.turn)}
        common = dict(request_id="same", session_id="s", utterance=row.turn, time="1970-01-01 00:00:01.500 +00:00")
        monitor.items.extend([dict(common, event="ASR_FINAL", text="hello"),
                              dict(common, event="TTS_FIRST_OUTPUT"),
                              presentation("THINKING"), presentation("FOLLOW_UP")])
        if live:
            monitor.items.append(DialogueMonitor.parse_event(
                "01-01 00:00:02.000 51 120 I AISF_INTERACTION: stage=interaction generation=3 " + ready))
        if close:
            monitor.items.append(dict(event="round_finished", device_pid=51))
        return dict(outcome="reply_output_logged", question_playback_completed=True,
                    wake_event=wake, wake_accepted=True if before_wake else None)
    monkeypatch.setattr(voice, "capture_case", capture)
    result = voice.capture_multi(SimpleNamespace(), DialogueCase("c", rows), 1, tmp_path, set(), monitor, lambda: None)
    assert calls == [(1, None, True), (2, wake, False), (3, wake, False)][:count]
    assert result["played_rounds"] == count
    assert (result["outcome"] == "followup_not_run") == close


@pytest.mark.parametrize("floor, excluded, expected", [(1000, set(), 1), (2000, set(), 0), (1000, {("s", "turn", "u")}, 0)])
def test_file_recovery_is_scoped_and_deduplicated(tmp_path, monkeypatch, floor, excluded, expected):
    import json
    from echo_eval.runner.voice_state import CaseTimingStream

    event = dict(event="TTS_FIRST_OUTPUT", run="r", record_seq=9, request_id="right", session_id="s",
                 time="1970-01-01 00:00:01.500 +00:00", request_turn="u")
    payload = "\n".join("3000 date INFO 51-1 AISF_VOICE_TIMING: " + json.dumps(row)
                        for row in (event, dict(event, request_id="other", record_seq=10)))
    monkeypatch.setattr(voice, "shell_bytes", lambda *a, **k: payload)
    stream = CaseTimingStream(None, tmp_path)
    for _ in range(2):
        voice.recover_reply_events(stream, None, dict(request_id="right"), floor, excluded)
    assert len(stream.items) == expected
    if expected:
        assert stream.items[0]["capture_source"] == "aisf_file"


@pytest.mark.parametrize("capture, finished, expected", [("yes 58 51 68345", False, "follow_up_ready"),
                                                          ("", False, "no_progress_timeout"),
                                                          ("yes 58 51 68345", True, "session_finished")])
def test_empty_final_uses_live_capture_and_session_boundary(monkeypatch, capture, finished, expected):
    clock = [0.0]
    monkeypatch.setattr(voice.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(voice.time, "sleep", lambda n: clock.__setitem__(0, clock[0] + n))
    monkeypatch.setattr(voice, "shell_bytes", lambda *a, **k: capture)
    events = [dict(event="ASR_FINAL", text="", request_id="r", session_id="s", turn="u", record_seq=12)]
    if finished:
        events.append(dict(event="round_finished", device_pid=51))
    result, _ = voice.wait_for_reply(SimpleNamespace(items=events, check_live=lambda: None), 0, "question",
                                     {"request_id": "r"}, object(), 51, {}, 10, 180, lambda _: None,
                                     require_identity=True, next_phase=lambda: "等待追问窗口", idle={"last": 0.0})
    assert result == expected
    if result == "follow_up_ready":
        assert clock[0] == 2


def test_stale_followup_and_active_track():
    assert follow_status([presentation("FOLLOW_UP")], 51, False) != "可追问"
    row = "  69 no 51 233 44 I 0x209 00000001 00000001 16000 11 10 1 -11 0 0 0 00249291 1296 0 f 429432 1071 78.6 k"
    assert drained_tracks(row, 51) == {("69", "233"): "00249291"}
    assert drained_tracks(row.replace("1296 0 f", "1296 25 f"), 51) is None


def test_unanswered_turn_requires_capture_and_no_pending_media():
    fields = dict(voice.FOLLOWUP_FIELDS, stage="interaction", device="READY", activeRole="null",
                  mediaWait="NOT_WAITING", cloudBotVoice="false", playedFrames="0", responsePending="true")
    assert voice.listening_without_reply(fields)
    assert voice.listening_without_reply(dict(fields, activeRole="bot"))
    for key, value in (("mediaWait", "WAITING_MORE_MEDIA"), ("activeRole", "user"), ("playedFrames", "1600"),
                       ("capture", "UNKNOWN"), ("sync", "SUSPECT"), ("device", "BUFFERING")):
        assert not voice.listening_without_reply(dict(fields, **{key: value}))


def test_backchannel_keeps_only_the_prior_drained_output():
    previous = dict(local_playback_drained_positions=[["59", "81", "01812F80"]], local_output_epoch=457)
    fields = dict(voice.FOLLOWUP_FIELDS, stage="interaction", device="BUFFERING", epoch="457",
                  captureReleased="false", cloudBotVoice="false", activeRole="null",
                  mediaWait="WAITING_MORE_MEDIA", responsePending="true")
    events = [dict(event="ASR_FINAL", complete=True, suppressed="backchannel")]
    assert voice.backchannel_on_previous_output(fields, previous, events)
    assert voice.backchannel_on_previous_output(dict(fields, activeRole="bot"), previous, events)
    for key, value in (("epoch", "458"), ("playback", "PLAYING"), ("semantic", "THINKING"),
                       ("activeRole", "user"), ("cloudBotVoice", "true"), ("mediaWait", "WAITING_FIRST_AUDIO")):
        assert not voice.backchannel_on_previous_output(dict(fields, **{key: value}), previous, events)
    assert not voice.backchannel_on_previous_output(fields, previous, events + [dict(event="TTS_FIRST_AUDIO")])
    assert not voice.backchannel_on_previous_output(fields, previous, [dict(event="ASR_FINAL", complete=True)])


def test_device_rejection_requires_explicit_suppression_without_a_valid_final():
    wake = dict(request_id="r")
    reject = dict(request_id="r", session_id="s", turn="u-bc-00000001", event="ASR_FINAL",
                  complete=True, suppressed="backchannel", text="嗯（backchannel拒识）")
    def evidence(events):
        return voice.evidence(events, "原问句", wake, require_identity=True)
    assert evidence([reject])["missing_asr_kind"] == "backchannel_rejected"
    empty = dict(reject, turn="u", suppressed=False, text="")
    assert evidence([empty])["missing_asr_kind"] == "empty_final"
    assert evidence([reject, dict(empty, text="原问句")])["asr_text"] == "原问句"
    assert evidence([dict(reject, request_id="other")]).get("missing_asr_kind") != "backchannel_rejected"


@pytest.mark.parametrize("override,ready", [({}, True), ({"mediaWait":"WAITING_MORE_MEDIA"}, False),
    ({"semantic":"SPEAKING"}, False), ({"playback":"PLAYING"}, False), ({"cloudBotVoice":"true"}, False)])
def test_recheck_unanswered_timeout_before_playback(tmp_path, monkeypatch, override, ready):
    monitor = SimpleNamespace(items=[], adb=object(), condition=Condition(), check_live=lambda: None)
    monitor.mark = lambda: len(monitor.items)
    fields = dict(voice.FOLLOWUP_FIELDS, stage="interaction", generation="3", device="READY",
                  mediaWait="NOT_WAITING", playedFrames="0", activeRole="bot", cloudBotVoice="false",
                  responsePending="true")
    fields.update(override)
    text = " ".join(f"{key}={value}" for key, value in fields.items())
    def shell(adb, cmd, **kw):
        if cmd == "date +%s%3N":
            return "1000"
        return ("23000\n3000 stamp INFO 51-1 AISF_INTERACTION: " + text +
                "\n22500 stamp INFO 51-1 VoiceCore: snapshot lifecycle=ACTIVE phase=LISTENING")
    monkeypatch.setattr(voice, "shell_bytes", shell)
    monkeypatch.setattr(voice, "close_session", lambda *a: {"ok": True})
    wake = dict(event="WAKE_ACCEPTED", request_id="r", device_pid=51, generation=3)
    def capture(args, case, index, path, seen, strict, before_wake, **kw):
        kw["before_question"](wake)
        monitor.items.append(dict(event="ASR_FINAL", request_id="r", text="正文", turn="u"))
        return dict(outcome="reply_unconfirmed", wake_event=wake, question_playback_completed=True,
                    asr_text="正文", recording_end_reason="no_progress_timeout", last_progress_monotonic=0)
    monkeypatch.setattr(voice, "capture_case", capture)
    rows = [DialogueRound(i, "正文", i, {}) for i in (1, 2)]
    c = voice.capture_multi(SimpleNamespace(), DialogueCase("c", rows), 1, tmp_path, set(), monitor, None)
    assert c["played_rounds"] == (2 if ready else 1)
    assert c["rounds"][0]["outcome"] == "reply_unconfirmed"


def test_empty_final_rechecks_capture_after_cached_confirmation_expires(tmp_path, monkeypatch):
    monitor = SimpleNamespace(items=[], adb=object(), condition=Condition(), check_live=lambda: None)
    monitor.mark = lambda: len(monitor.items)
    fields = dict(voice.FOLLOWUP_FIELDS, stage="interaction", generation="3", device="READY",
                  mediaWait="NOT_WAITING", playedFrames="0", activeRole="null", cloudBotVoice="false")
    text = " ".join(f"{key}={value}" for key, value in fields.items())
    def shell(adb, cmd, **kw):
        if cmd == "date +%s%3N":
            return "1000"
        if "media.audio_flinger" in cmd:
            return "yes 4 51"
        return "14000\n3000 stamp INFO 51-1 AISF_INTERACTION: " + text
    monkeypatch.setattr(voice, "shell_bytes", shell)
    wake = dict(event="WAKE_ACCEPTED", request_id="r", device_pid=51, generation=3)
    def capture(args, case, index, path, seen, strict, before_wake, **kw):
        kw["before_question"](wake)
        monitor.items.append(dict(event="ASR_FINAL", request_id="r", text="", record_seq=4))
        return dict(outcome="asr_body_missing", wake_event=wake, question_playback_completed=True,
                    empty_ready_at=voice.time.monotonic()-8, empty_record_seq=4, last_progress_monotonic=0)
    monkeypatch.setattr(voice, "capture_case", capture)
    rows = [DialogueRound(i, "问句", i, {}) for i in (1, 2)]
    c = voice.capture_multi(SimpleNamespace(), DialogueCase("c", rows), 1, tmp_path, set(), monitor, None)
    assert c["played_rounds"] == 2
    assert "开播前复核" in c["rounds"][0]["followup_basis"]


@pytest.mark.parametrize("audible_until", [0, 32])
def test_reply_idle_watchdog(monkeypatch, audible_until):
    clock = [0.0]
    monkeypatch.setattr(voice.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(voice.time, "sleep", lambda n: clock.__setitem__(0, clock[0] + n))
    monkeypatch.setattr(voice, "read_players", lambda *_: {1: ("started", "new")})
    common = dict(session_id="s", request_id="w", utterance=1)
    final = dict(common, event="ASR_FINAL", text="hello", turn="u")
    output = dict(common, event="TTS_FIRST_OUTPUT", request_turn="u")

    class Stream:
        def check_live(self):
            pass

        @property
        def items(self):
            # Repeating the same log record or player state is not progress.
            return [final, output] + [dict(final, record_seq=i) for i in range(int(clock[0]))]

    levels = SimpleNamespace(mark=lambda: 0, status=lambda _: (
        bool(audible_until), max(0.0, clock[0] - audible_until)))
    idle = dict(last=0.0, source="start")
    end, _ = voice.wait_for_reply(Stream(), 0, "hello", {"request_id": "w"}, None,
                                  5, {}, 10, 15, lambda _: None, levels, True, idle=idle)
    assert end == "no_progress_timeout"
    assert clock[0] == audible_until + 20


@pytest.mark.parametrize("speaking_until, end_at", [(0, 7), (12, 14)])
def test_local_drain_requires_stable_empty_frames_after_reply(monkeypatch, speaking_until, end_at):
    clock = [0.0]
    monkeypatch.setattr(voice.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(voice.time, "sleep", lambda n: clock.__setitem__(0, clock[0] + n))
    monkeypatch.setattr(voice, "read_players", lambda *_: {1: ("started", "new")})
    def positions(*args, **kwargs):
        if clock[0] == 3:
            return None  # More audio arrived during a gap.
        frame = 10 if clock[0] < 5 else 20
        return [["2", "7", frame]]
    monkeypatch.setattr(voice, "local_output_positions", positions)
    stem = dict(session_id="s", request_id="w", utterance=1)
    events = [dict(stem, event="ASR_FINAL", text="hello", turn="u"),
              dict(stem, event="TTS_FIRST_OUTPUT", request_turn="u")]
    stream = SimpleNamespace(items=events, check_live=lambda: None)
    levels = SimpleNamespace(mark=lambda: 0, status=lambda _: (True, clock[0]))
    idle = dict(last=0.0, source="start")
    end, _ = voice.wait_for_reply(stream, 0, "hello", {"request_id": "w"}, None,
                                  5, {}, 30, 180, lambda _: None, levels, True,
                                  next_phase=(lambda *_: "设备仍在思考或播报" if clock[0] < speaking_until
                                              else "等待追问窗口") if speaking_until else None,
                                  idle=idle)
    assert end == "local_playback_drained"
    assert clock[0] == end_at
    assert idle["drained_positions"] == [["2", "7", 20]]


@pytest.mark.parametrize("epoch, state, drain, expected", [
    (7, "IDLE", "", True), (7, "IDLE", "drained=true", True), (7, "IDLE", "drained=false", False),
    (8, "IDLE", "drained=true", False), (7, "PLAYING", "drained=true", False),
])
def test_local_idle_with_pending_reply(monkeypatch, epoch, state, drain, expected):
    fields = (f"stage=interaction generation=3 epoch={epoch} lifecycle=ACTIVE admitted=true "
              f"playback={state} {drain} responsePending=true playedFrames=32000 capture=CAPTURING mic=READY")
    def shell(adb, command, timeout):
        if "media.audio_flinger" in command:
            return ""
        return "10000\n9500 stamp INFO 51-7 AISF_INTERACTION: " + fields

    monkeypatch.setattr(voice, "shell_bytes", shell)
    positions = voice.local_output_positions(object(), 51, require_capture=True, output_epoch=7, generation=3)
    assert bool(positions) is expected
