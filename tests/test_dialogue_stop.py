"""Natural round shutdown versus an actual mid-reply stop. Synthetic S50 clocks."""
from types import SimpleNamespace

import pytest

from echo_eval.judge import dialogue_qa as qa, dialogue_stop as stop
from echo_eval.runner import dialogue_voice as voice


def trace():
    common = dict(run="run", request_id="req", generation=6, session_id="sess")
    def event(name, seq, t, **kw):
        return dict(common, event=name, record_seq=seq, time=f"2026-12-25 14:37:{t} +08:00", **kw)
    wake = event("WAKE_ACCEPTED", 1, "00.001", device_pid=42)
    final = event("ASR_FINAL", 2, "01.000", utterance=9, complete=True, turn="u", text="钥匙")
    output = event("TTS_FIRST_OUTPUT", 3, "02.000", utterance=9, request_turn="u", output_epoch=15)
    second = event("TTS_FIRST_OUTPUT", 4, "04.000", utterance=10, output_epoch=16)
    caption = event("TTS_TEXT", 5, "05.000", utterance=9, turn="b", text="已准备好。", complete=True)
    receipt = dict(origin="cloud_playback_stop", interrupt_sequence=8)
    request = event("INTERRUPT_REQUESTED", 6, "28.125", **receipt)
    ack = event("INTERRUPT_STOPPED", 7, "28.142", confirmed=True, device_pid=42, **receipt)
    finished = dict(event="round_finished", log_time="12-25 14:37:28.156", attempt=7, device_pid=42)
    events = [dict(event="wake_attempt", attempt=7, device_pid=42), wake, final, output, second, caption,
              request, finished, ack]
    link = dict(record_seq=3, output_epoch=15, session_id="sess", source_turn=1, asr_turn="u")
    original = "playback_end_unconfirmed"
    meta = dict(wake_event=wake, question_event_index=2, turn=1, outcome=original,
                window_result=dict(outcome=original), execution_outcome=original, match_status="matched",
                question_playback_completed=True, tts_first_output=True, asr_turn="u", asr_text="钥匙",
                reply_text="已准备好。", playback_end_confirmed=False, recording_end_reason="session_finished",
                session_close=dict(ok=True, status="会话已自然结束"), playback_player_ids=[87],
                idle_at_decision_seconds=12.4, last_progress_source="S50 音轨播放位置前进",
                attribution=dict(status="window", asr_turns=["u"], outputs=[link]))
    return meta, events


def test_natural_close_retains_raw_result_and_no_unearned_qa_success():
    meta, events = trace()
    assert not qa.confirmed_interrupt(meta, events)
    stop.review_session_end(meta, events)
    assert meta["outcome"] == "reply_output_logged"
    assert meta["execution_outcome"] == meta["window_result"]["outcome"] == "playback_end_unconfirmed"
    assert not meta["playback_end_confirmed"]
    assert qa.execution(meta) == ("已完成", "")
    assert stop.stop_kind(meta, events) == "session_end"
    meta["session_end_stop"] = True
    good = dict(status="scored", text="钥匙", errors=0, reference_units=2)
    assert qa.decide(meta, good, dict(first_audio_ms=800))[0] == "待确认"
    assert qa.interaction(meta, good, dict(first_audio_ms=800))[0] == "待确认"
    assert qa.decide(meta, dict(good, errors=1), {}) == ("失败", "ASR 准确率未超过 80%")


@pytest.mark.parametrize("change", [
    lambda m,e: m.update(idle_at_decision_seconds=0.6),
    lambda m,e: m.update(recording_end_reason="interrupted_reply_ready"),
    lambda m,e: m.update(session_close=dict(ok=False)),
    lambda m,e: m.update(session_close=dict(ok=True, status="CLOSED")),
    lambda m,e: m.update(planned_interruption=2),
    lambda m,e: m.update(barge_output=dict(turn=2)),
    lambda m,e: e[6].update(interrupt_sequence=7),
    lambda m,e: e[6].update(origin="barge_in"),
    lambda m,e: e[6].update(device_pid=99),
    lambda m,e: e.insert(5, dict(event="WAKE_REQUESTED")),
    lambda m,e: e.insert(5, dict(e[8], record_seq=5, confirmed=False)),
    lambda m,e: e[7].update(attempt=8),
    lambda m,e: e[7].update(log_time="12-25 14:37:32.000"),
    lambda m,e: e[7].update(log_time="bad"),
    lambda m,e: e[7].update(device_pid=99),
    lambda m,e: e[8].update(device_pid=99),
    lambda m,e: e[5].update(interrupted=True),
    lambda m,e: e[4].update(request_turn="other"),
    lambda m,e: e.pop(6),
    lambda m,e: e.pop(7),
    lambda m,e: e.insert(5,dict(e[2],record_seq=5,turn="another")),
    lambda m,e: e.insert(5,dict(e[8],record_seq=5,interrupt_sequence=1)),
])
def test_active_interrupt_or_conflict_retains_failure(change):
    m,e = trace()
    change(m,e)
    assert qa.confirmed_interrupt(m,e)
    stop.review_session_end(m,e)
    assert m["outcome"] == "playback_end_unconfirmed"


@pytest.mark.parametrize("change", [
    lambda m,e: m.update(last_progress_source="TTS_FIRST_OUTPUT"),
    lambda m,e: m["attribution"].update(asr_turns=["x","u"]),
    lambda m,e: m.update(playback_player_ids=[]),
    lambda m,e: e[4].update(output_epoch=18),
    lambda m,e: e[5].update(parts=2,part=1),
    lambda m,e: e[5].update(complete=False),
    lambda m,e: e[5].update(utterance=10),
    lambda m,e: m.update(asr_ownership=dict(inferred=True)),
])
def test_terminal_stop_alone_cannot_promote_case(change):
    m,e = trace()
    change(m,e)
    stop.review_session_end(m,e)
    assert m["outcome"] == "playback_end_unconfirmed" and not m["playback_end_confirmed"]


def dump(position, queued=0):
    return ("69 yes 42 233 44 I 0x209 00000001 00000001 16000 11 10 1 -11 0 0 0 "
            f"{position:08x} 1296 {queued} f 0 0 0")


def test_reuse_track_samples_only_after_progress_and_before_natural_close():
    m,e = trace()
    tracker = voice.TerminalDrain()
    for t,position in enumerate([10,20,20,20]):
        tracker.observe(dump(position), 42, voice.output_tracks(dump(position), 42), e[:6], t*3)
    proof = tracker.proof(10)
    assert proof and proof["stable_ms"] == 6000 and not tracker.proof(16)
    for field, value in (("epoch", 7),("last_seq",4),("stable_ms",3000),("output_seq",3)):
        stale = dict(m,terminal_drain=dict(proof,**{field:value}))
        stop.review_session_end(stale,e)
        assert not stale["playback_end_confirmed"]
    m["terminal_drain"] = proof
    stop.review_session_end(m,e)
    assert m["playback_end_confirmed"] and m["outcome"] == "reply_output_logged"
    bad = dict(status="scored", text="错", errors=1, reference_units=2)
    assert qa.interaction(m,bad,dict(first_audio_ms=800)) == ("成功", "")
    assert qa.decide(m,bad,dict(first_audio_ms=800)) == ("失败", "ASR 准确率未超过 80%")
    assert qa.interaction(m,bad,{})[0] == "待确认"


@pytest.mark.parametrize("last", ["",dump(30),dump(20,1),dump(20).replace("42","75"),dump(0)])
def test_new_audio_missing_or_queued_invalidates_drain(last):
    _,e = trace()
    tracker = voice.TerminalDrain()
    for t,position in enumerate([10,20,20,20]):
        tracker.observe(dump(position), 42, voice.output_tracks(dump(position), 42), e[:6], t*3)
    tracker.observe(last, 42, voice.output_tracks(last, 42), e[:6], 12)
    assert tracker.proof(12) is None


def test_noise_does_not_force_early_stop_or_extra_queries(monkeypatch):
    _,events = trace()
    now = [0.]
    samples = []
    monkeypatch.setattr(voice.time,"monotonic",lambda:now[0])
    monkeypatch.setattr(voice.time,"sleep",lambda n:now.__setitem__(0,now[0]+n))
    monkeypatch.setattr(voice,"read_players",lambda *_:{87:("started","new")})
    def sample(*args):
        samples.append(now[0])
        return dump(10 if len(samples)==1 else 20)
    monkeypatch.setattr(voice,"audio_track_dump",sample)
    stream = SimpleNamespace(items=events[:6])
    def check():
        if now[0] >= 20:
            stream.items = events
    stream.check_live = check
    idle = dict(last=0.)
    levels = SimpleNamespace(mark=lambda:0, status=lambda _:(True,0.0))
    reason,_=voice.wait_for_reply(stream,2,"钥匙",events[1],None,42,{},10,180,
            lambda _:None,levels,True,idle=idle)
    assert reason == "session_finished" and now[0] == 20
    assert idle["terminal_drain"]["epoch"] == 16 and idle["terminal_drain"]["stable_ms"] >= 5000
    assert all(b-a>=3 for a,b in zip(samples,samples[1:]))


@pytest.mark.parametrize("override", [None, dict(direction="TX"), dict(media_sequence=4), dict(payload_bytes=0),
                                      dict(session_id="other"), dict(time="2026-12-25 14:37:02.450 +08:00")])
def test_short_answer_first_packet_and_output_are_not_proof_of_completion(override):
    m, events = trace()
    m.update(last_progress_source="TTS_FIRST_OUTPUT", audio_in_window=True)
    events.pop(4)
    output = events[3]
    output.update(media_sequence=0)
    events[2]["record_seq"] = 1
    events[1]["record_seq"] = 0
    packet = dict(output, event="TTS_FIRST_AUDIO", direction="RX", payload_bytes=4096,
                  record_seq=2, time="2026-12-25 14:37:01.951 +08:00")
    packet.update(override or {})
    events.insert(3, packet)
    stop.review_session_end(m, events)
    assert (m["outcome"] == "reply_output_logged") == (override is None)
    assert not m["playback_end_confirmed"]
