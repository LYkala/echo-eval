"""S50 interruption playback with synthetic device time and no Android / sound hardware."""
from contextlib import nullcontext
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock
import wave

import pytest

from echo_eval.cases.dialogue_cases import DialogueCase, DialogueRound
from echo_eval.judge import dialogue_qa
from echo_eval.runner import dialogue_barge as barge, dialogue_voice as voice
from echo_eval.runner.pcm_microphone import PcmMicrophone


PLAN = dict(policy="second", turns=[], delayMs=3000, windowMs=2000)
OWNER = dict(request_id="r", session_id="s", run="run", generation=1)


def event(kind, ms, **fields):
    stamp = datetime.fromtimestamp(ms/1000, timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f %z")
    return dict(OWNER, event=kind, record_seq=ms, time=stamp, **fields)


WAKE = event("WAKE_ACCEPTED", 1100, device_pid=47)
OUTPUT = event("TTS_FIRST_OUTPUT", 3000, request_turn="u1", output_epoch=7, utterance=1)


def state(ms, frames, **fields):
    return dict(event="interaction", log_time=event("", ms)["time"][5:23], device_pid=47, fields={
        "stage": "interaction", "generation": "1", "epoch": "7", "lifecycle": "ACTIVE",
        "admitted": "true", "playback": "PLAYING", "playedFrames": str(frames), **fields})


PLAY = state(6050, 42)
STOP = event("INTERRUPT_REQUESTED", 6420, origin="cloud_playback_stop", interrupt_sequence=8)
ACK = event("INTERRUPT_STOPPED", 6432, origin="cloud_playback_stop", interrupt_sequence=8, confirmed=True)


def result(*events, **opts):
    return barge.judge(OUTPUT, WAKE, [OUTPUT, *events], 6200, 8000, 2000, 12500, **opts)


@pytest.mark.parametrize("policy,turns,expected", [
    ("second", [], {2}), ("specified", [3, 4, 15], {3, 4}), ("odd", [], {3, 5}), ("even", [], {2, 4})])
def test_selects_only_existing_followups(policy, turns, expected):
    plan = barge.parse_plan(json.dumps(dict(PLAN, policy=policy, turns=turns)))
    case = DialogueCase("164", [DialogueRound(i, "q", i, {}) for i in range(1, 6)])
    assert barge.targets(case, plan) == expected
    assert barge.targets(case, None) == set()
    assert barge.targets(DialogueCase("1", case.rounds[:1]), plan) == set()


@pytest.mark.parametrize("overrides", [dict(turns=[2]), dict(policy="specified", turns=[1]),
    dict(policy="specified", turns=[2, 2]), dict(policy="any"), dict(windowMs=0),
    dict(delayMs=-1), dict(windowMs=120001), dict(delayMs=True)])
def test_bad_plan_is_rejected(overrides):
    with pytest.raises(ValueError):
        barge.parse_plan(json.dumps({**PLAN, **overrides}))


def test_requires_confirmed_overlap_and_reports_device_not_acoustic_stop():
    r = result(PLAY, STOP, ACK)
    assert r["outcome"] == "passed" and r["request_ms"] == 220
    assert r["stop_ms"] == 232 and r["flush_ms"] == 12
    assert result(PLAY, STOP, dict(ACK, confirmed=False))["outcome"] == "failed"
    assert result(PLAY, STOP, dict(ACK, time=event("", 10000)["time"]))["outcome"] == "passed"
    assert result(PLAY, STOP, dict(ACK, time=event("", 10001)["time"]))["outcome"] == "failed"
    assert result(PLAY, state(10002, 8200))["outcome"] == "failed"
    assert result(PLAY, state(6090, 42, playback="IDLE"), STOP, ACK)["outcome"] == "no_overlap"


@pytest.mark.parametrize("events", [
    [STOP, ACK], [PLAY], [PLAY, STOP], [PLAY, ACK], [state(4100, 20), STOP, ACK],
    [PLAY, dict(STOP, origin="cleanup"), ACK], [PLAY, STOP, dict(ACK, interrupt_sequence=7)],
    [PLAY, STOP, dict(ACK, device_pid=9)], [PLAY, STOP, dict(ACK, request_id="another")],
    [PLAY, STOP, dict(ACK, session_id="other")], [PLAY, STOP, dict(ACK, generation=2)],
    [PLAY, STOP, dict(ACK, run="other")], [PLAY, STOP, dict(ACK, request_turn="u2")],
    [PLAY, dict(STOP, time=event("", 6100)["time"]), ACK], [state(6020, 2, epoch="8"), STOP, ACK],
    [PLAY, event("TTS_FIRST_OUTPUT", 6300, output_epoch=8), STOP, ACK],
    [PLAY, state(6350, 42, playback="IDLE"), STOP, ACK],
])
def test_no_false_success_from_routine_stop_or_mismatched_events(events):
    assert result(*events)["outcome"] == "uncertain"


def test_anchor_and_session_guard():
    info = dict(tts_first_output=True, asr_turn="u1")
    assert barge.anchor([OUTPUT], info, WAKE, 2000) is OUTPUT
    for rows in [[], [OUTPUT, OUTPUT], [dict(OUTPUT, run="other")], [dict(OUTPUT, request_turn="u2")]]:
        assert barge.anchor(rows, info, WAKE, 2000) is None
    assert barge.anchor([OUTPUT], info, WAKE, 4000) is None
    assert not barge.changed([OUTPUT, PLAY], WAKE, OUTPUT)
    assert barge.changed([dict(WAKE, device_pid=9)], WAKE, OUTPUT)
    assert barge.changed([state(5040, 23, generation="2")], WAKE, OUTPUT)
    assert barge.changed([dict(event="round_finished", device_pid=47)], WAKE, OUTPUT)


def test_rotate_preserves_contiguous_pcm_and_device_clock(tmp_path):
    mic = PcmMicrophone.__new__(PcmMicrophone)
    mic.wav_lock = threading.Lock()
    mic.start_bounds_ms, mic.rate = (1000, 1002), 16000
    paths = [tmp_path / n for n in ("a.wav", "b.wav", "c.wav")]
    mic.wav = wave.open(str(paths[0]), "wb")
    mic.wav.setparams((1, 2, mic.rate, 0, "NONE", "not compressed"))
    for i, path in enumerate(paths):
        if i:
            mic.rotate(path)
        mic.wav.writeframesraw(bytes([i])*3200)
    mic.wav.close()
    assert mic.start_bounds_ms == (1200, 1202)
    for i, path in enumerate(paths):
        with wave.open(str(path)) as wav:
            assert wav.readframes(1600) == bytes([i])*3200


def test_planned_cut_does_not_turn_a_normal_failure_into_success():
    meta = dict(question_playback_completed=True, reply_interrupted=True)
    asr = dict(status="scored", reference_units=4, text="test", errors=0)
    assert dialogue_qa.decide(meta, asr, {})[0] == "失败"
    assert dialogue_qa.decide(dict(meta, planned_interruption=2), asr, {})[0] == "计划打断"
    assert dialogue_qa.decide(dict(meta, context_reset_at=2), asr, {})[0] == "待确认"


def test_same_capture_plays_two_stimuli_once_and_never_sends_stop_to_trigger(tmp_path, monkeypatch):
    rows = [DialogueRound(i, "hello", i, dict(audio_path="sample.wav", speechOnsetMs=200, speechOffsetMs=2000))
            for i in (1, 2)]
    case = DialogueCase("164", rows)
    (tmp_path/"sample.wav").write_bytes(b"q")
    args = SimpleNamespace(wake_mode="adb", audio_dir=tmp_path, observe=3, turn_wait_seconds=20, barge=PLAN)
    adb = SimpleNamespace(serial="device")
    items, plays = [], []
    stream = MagicMock(items=items, mark=lambda: len(items), check_live=lambda: None,
                             detected_key=lambda _: None, adb=adb)
    monitor = SimpleNamespace(items=items, mark=stream.mark, check_live=stream.check_live, adb=adb,
                              condition=threading.Condition())
    mic = SimpleNamespace(levels=None, rotate=Mock(), start_bounds_ms=(0, 1))
    clock = [2.]
    monkeypatch.setattr(voice.time, "monotonic", lambda: clock[0])
    def play(file, flags):
        plays.append(Path(file).parent.parent.name)
        if len(plays) == 1:
            clock[0] = 4.6
            items.extend([event("ASR_FINAL", 2400, text="hello", complete=True, turn="u1", utterance=1), OUTPUT])
        else:
            items.extend([PLAY, STOP, ACK, event("ASR_FINAL", 8100, text="hello", complete=True, turn="u2", utterance=2),
                          event("TTS_FIRST_OUTPUT", 9000, request_turn="u2", output_epoch=8, utterance=2)])
    monkeypatch.setitem(sys.modules, "winsound", SimpleNamespace(PlaySound=play, SND_FILENAME=1, SND_NODEFAULT=2))
    monkeypatch.setattr(voice, "CaseTimingStream", lambda *_: stream)
    monkeypatch.setattr(voice, "WindowsMicrophone", lambda _: nullcontext(mic))
    monkeypatch.setattr(voice, "log_cursor", lambda _: (0, None))
    monkeypatch.setattr(voice, "assistant_pids", lambda _: ["47"])
    monkeypatch.setattr(voice, "ensure_wake_service", lambda _: dict(pid=47, already_running=True))
    monkeypatch.setattr(voice, "read_players", lambda *_: {})
    monkeypatch.setattr(voice, "adb_dialogue_wake", Mock(return_value=WAKE))
    monkeypatch.setattr(voice, "close_session", Mock(return_value=dict(status="closed")))
    monkeypatch.setattr(voice, "recover_monitor_records", lambda *_: None)
    monkeypatch.setattr(voice, "analyze_first_sound", lambda path, *_: (path/"first_sound.json").write_text(
        json.dumps(dict(alignment_score=.89, material_tail_ms=2000))))
    monkeypatch.setattr(voice, "shell_bytes", lambda *_a, **_k: "2000" if not plays else "6000" if len(plays)==1 else "12500")
    monkeypatch.setattr(voice.progress, "update_case", Mock())
    original = voice.wait_for_reply
    def wait(*args):
        if len(plays) == 1:
            return original(*args)
        return "follow_up_ready", []
    monkeypatch.setattr(voice, "wait_for_reply", wait)
    def review(path, rounds, *_a, **_k):
        for row in rounds:
            row.update(match_status="matched", mic_start_device_bounds_ms=[6000,6000])
    monkeypatch.setattr(voice, "review_case_scores", review)
    result = voice.capture_multi(args, case, 1, tmp_path/"1", set(), monitor, lambda: None)
    assert plays == ["turn-1", "turn-2"], result
    assert result["played_rounds"] == 2 and result["rounds"][0]["planned_interruption"] == 2
    assert result["rounds"][1]["barge"]["outcome"] == "passed"
    assert result["rounds"][1]["barge"]["replied"]
    assert barge.summary([case], [result], PLAN)["success_rate"] == 1
    assert barge.summary([case], [], PLAN)["success_rate"] is None
    assert voice.adb_dialogue_wake.call_count == mic.rotate.call_count == voice.close_session.call_count == 1


def test_actual_wait_counts_only_remaining_delay_and_bails_on_boundary(monkeypatch):
    clock = [1.]
    monkeypatch.setattr(barge.time, "monotonic", lambda: clock[0])
    cap = barge.Capture(PLAN, {2})
    monitor = SimpleNamespace(items=[OUTPUT], check_live=Mock(), condition=MagicMock())
    def tick(left):
        clock[0] += left
    monitor.condition.wait.side_effect = tick
    assert cap.wait(monitor, 0, WAKE, OUTPUT, 5700)
    assert clock[0] == pytest.approx(1.3)
    monitor.items.append(dict(event="round_finished", device_pid=47))
    assert not cap.wait(monitor, 0, WAKE, OUTPUT, 5800)
    assert clock[0] == pytest.approx(1.3)


def test_race_with_session_end_and_timing_uncertainty_do_not_pass():
    assert result(PLAY, STOP, ACK, state(6421, 123, stage="stop_requested"))["outcome"] == "uncertain"
    assert result(PLAY, STOP, ACK, uncertainty=230)["outcome"] == "uncertain"
    assert result(PLAY, STOP, ACK, dict(STOP, time=event("", 6425)["time"], interrupt_sequence=9))["outcome"] == "uncertain"
    assert result(PLAY, STOP, ACK, dict(event="playback_signal", signal="COMPLETED", generation="1",
                  log_time="01-01 00:00:06.100", device_pid=47))["outcome"] == "no_overlap"
    assert result(dict(PLAY, fields=dict(PLAY["fields"], playedFrames="0")), STOP, ACK)["outcome"] == "uncertain"


def test_summary_and_qa_exclude_a_cut_but_keep_played_rounds():
    first = dict(played=True, asr={}, timing={}, qa=dict(status="计划打断", reason="插话", truncated=False))
    second = dict(played=True, asr={}, timing={}, qa=dict(status="成功", reason="", truncated=False))
    summary = dict(state="completed", planned_rounds=2)
    dialogue_qa.aggregate(summary, [first, second], lambda _: (0,0), lambda *_: 0)
    qa = summary["qa"]
    assert qa["planned"] == qa["success"] == qa["planned_interruptions"] == 1
    assert qa["played"] == 2 and not qa["reasons"]


def test_no_silent_downgrade_on_unsupported_plan(monkeypatch, tmp_path):
    rows = [DialogueRound(1, "one", 1, {}), DialogueRound(2, "two", 2, {})]
    case = DialogueCase("a", rows)
    monkeypatch.setattr(voice, "load_dialogue_cases", lambda _: [case])
    monkeypatch.setattr(voice, "validate_assets", Mock())
    args = SimpleNamespace(excel=tmp_path/"a.csv", case_id=None, audio_dir=None, barge=dict(PLAN, policy="odd"))
    with pytest.raises(ValueError, match="无可插话"):
        voice.load_batch(args)
    rows[1].metadata["is_bargein"] = "yes"
    args.barge = None
    with pytest.raises(ValueError, match="打断"):
        voice.load_batch(args)
    args.barge = PLAN
    assert voice.load_batch(args) == [case]


def test_agent_transfers_plan_without_changing_unattended_mode(tmp_path, monkeypatch):
    from contextlib import ExitStack
    from echo_eval import cloud_agent
    from echo_eval.runner import cloud_voice
    monkeypatch.setattr(cloud_agent, "AdbClient", Mock(side_effect=cloud_agent.AdbError("offline")))
    job = dict(id="job_test", extension=".zip", claimId="test", taskType="dialogue-voice",
               backend="vl", params=dict(dialogue_adb_wake=True, dialogue_barge=PLAN))
    client = Mock()
    client.post.return_value = {}
    monkeypatch.setattr(cloud_agent, "dataset_dir", lambda *a: tmp_path)
    launch = Mock()
    monkeypatch.setattr(cloud_agent.subprocess, "Popen", launch)
    with ExitStack() as resources:
        cloud_agent.start_worker(client, job, tmp_path, cloud_agent.REPO_ROOT/"configs/device.yaml.example",
                                 tmp_path/"marker.json", ("http://127.0.0.1:18181/v1", "test-token"),
                                 resources=resources)
    cmd = launch.call_args.args[0]
    monkeypatch.setattr(sys, "argv", cmd[cmd.index("echo_eval.runner.cloud_voice"):])
    monkeypatch.setattr(cloud_voice, "voice_serial_lock", lambda _: nullcontext())
    runner = Mock(return_value=0)
    monkeypatch.setattr(cloud_voice, "run", runner)
    assert cloud_voice.main() == 0
    args = runner.call_args.args[0]
    assert args.barge == PLAN and args.unattended and args.wake_mode == "adb"


@pytest.mark.parametrize("extra", [
    [STOP, ACK, ACK], [STOP, ACK, dict(ACK, confirmed=False)], [dict(STOP, logcat_pid=48), ACK],
    [dict(STOP, record_seq=OUTPUT["record_seq"]), ACK], [STOP, dict(ACK, record_seq=STOP["record_seq"])],
    [STOP, dict(ACK, record_seq=None)], [dict(STOP, interrupt_sequence=True), dict(ACK, interrupt_sequence=True)],
    [STOP, dict(ACK, interrupt_sequence=9), ACK], [STOP, state(6422, 87, epoch="8"), ACK],
    [STOP, dict(event("TTS_FIRST_OUTPUT", 6427), session_id="new"), ACK],
    [STOP, event("WAKE_ACCEPTED", 6426), ACK],
    [state(6500, 0, playback="IDLE"), state(10003, 108)],
    [event("TTS_FIRST_OUTPUT", 8500, output_epoch=8), state(10003, 108)],
])
def test_conflicting_or_out_of_scope_interrupt_evidence_is_not_decisive(extra):
    assert result(PLAY, *extra)["outcome"] == "uncertain"


def test_logcat_request_pid_only_used_as_interrupt_evidence():
    from echo_eval.runner.voice_followup import DialogueMonitor
    row = DialogueMonitor.parse_event("12-25 12:12:12.234 47 48 I AISF_VOICE_TIMING: " + json.dumps(STOP))
    assert row["logcat_pid"] == 47 and "device_pid" not in row
    assert result(PLAY, row, ACK)["outcome"] == "passed"


def test_barge_clock_and_stop_edge_are_independent():
    from echo_eval.judge.voice_first_sound import barge_quiet_edges
    mic = [0]*30 + [400]*60 + [0]*90
    ref = [0]*len(mic)
    assert barge_quiet_edges(ref, mic, 0) == [900]
    assert barge_quiet_edges(ref[:92], mic, 0) == []
    ref[88] = 200
    assert barge_quiet_edges(ref, mic, 0) == []
    assert barge_quiet_edges([], [], 0) == []
    assert result(PLAY, STOP, ACK, uncertainty=230)["outcome"] == "uncertain"
    for edges, extra, expected in [([900], [], 300), ([], [], None), ([900, 1200], [], None),
                                    ([450], [], None), ([900], [event("TTS_FIRST_OUTPUT", 6680)], None)]:
        attempt = result(PLAY, STOP, ACK)
        assert attempt["onset_delay_ms"] == 3200
        finding = dict(material_tail_ms=2400, alignment_score=.9, barge_quiet_edges_ms=edges)
        barge._acoustic_review(attempt, finding, OUTPUT, extra, 1800)
        assert attempt.get("acoustic_stop_ms") == expected
        assert attempt["stop_ms"] == 232 and attempt["outcome"] == "passed"


def test_barge_summary_uses_separate_denominators_and_never_counts_skipped_as_success():
    passed = dict(result(PLAY, STOP, ACK), recognized=True, replied=False)
    failed = dict(result(PLAY, STOP, dict(ACK, confirmed=False)), recognized=False, replied=True, stop_ms=900)
    pending = dict(result(PLAY, STOP), recognized=None, replied=None)
    rows = [passed, failed, pending, dict(outcome="no_overlap", recognized=True), dict(outcome="skipped")]
    stats = barge.metrics(rows)
    assert (stats["overlap"], stats["coverage"], stats["decided"]) == (3, 2/5, 2)
    assert stats["recognized_rate"] == stats["replied_rate"] == 1/3
    assert stats["latency"]["stop_ms"] == dict(count=1, mean=232, p50=232, p90=232)
    assert stats["latency"]["onset_delay_ms"]["count"] == 3
    assert stats["latency"]["acoustic_stop_ms"]["mean"] is None
    assert barge.metrics([])["coverage"] is None and barge.metrics(rows[3:])["recognized_rate"] is None


@pytest.mark.parametrize("transition", [state(6360, 52, playback="IDLE"), state(6424, 55, epoch="8")])
def test_teardown_keeps_pair_separate_from_success(transition):
    row = result(PLAY, STOP, ACK, transition)
    assert row["outcome"] == "uncertain" and row["stop_pair_verified"]
    assert (row["request_ms"], row["stop_ms"], row["flush_ms"]) == (220, 232, 12)
    assert row["player_trace"][-1]["relative_ms"] in (160, 224)
    summary = barge.metrics([row])
    assert summary["paired_latency"]["stop_ms"]["mean"] == 232
    assert summary["decided"] == 0 and summary["latency"]["stop_ms"]["count"] == 0
    assert "acoustic_stop_ms" not in row


@pytest.mark.parametrize("bad", [
    [dict(ACK, logcat_pid=7)], [dict(ACK, confirmed=False)], [dict(ACK, request_id="other")],
    [dict(ACK, time=event("",10001)["time"])], [ACK, ACK], [dict(ACK, record_seq=STOP["record_seq"])],
    [event("INTERRUPT_REQUESTED", 6426, interrupt_sequence=9), ACK],
])
def test_never_reports_invalid_pair_during_teardown(bad):
    row = result(PLAY, state(6380, 52, playback="IDLE"), STOP, *bad)
    assert row["outcome"] == "uncertain" and not row.get("stop_pair_verified")
    assert "stop_ms" not in row and "flush_ms" not in row
    assert barge.metrics([row])["paired_latency"]["stop_ms"]["count"] == 0


@pytest.mark.parametrize("candidate", [False, True])
def test_unaligned_recording_retains_bounded_trace_without_grading(tmp_path, monkeypatch, candidate):
    from echo_eval.judge import dialogue_waveform
    monkeypatch.setattr(dialogue_waveform, "locate", lambda *_: {"question_onset_ms": 200} if candidate else {})
    previous = dict(barge_output=OUTPUT, wake_event=WAKE, match_status="matched", asr_turn="u1")
    row = dict(question_playback_completed=True, mic_start_device_bounds_ms=[5950, 6050],
               barge_observed_until_ms=7000)
    samples = [state(4000+i, i, private_field="text") for i in range(130)]
    data = [state(2990, 0), dict(PLAY, device_pid=49), state(6900, 3, generation="2"), *samples,
            STOP, ACK, state(7001, 9)]
    result = barge._measure(previous, row, tmp_path, data, PLAN)
    assert result["outcome"] == "uncertain" and result["player_trace_basis"] == "first_output"
    assert result["clock_error_ms"] == 60 and result["player_trace_truncated"]
    trace = result["player_trace"]
    assert len(trace) == 128 and (trace[0]["relative_ms"], trace[-1]["relative_ms"]) == (1000, 1129)
    assert not any("private_field" in e for e in trace)
    assert result.get("onset_candidate_ms") == (3200 if candidate else None)
    assert {"onset_ms", "overlap", "stop_pair_verified", "stop_ms", "onset_delay_ms"}.isdisjoint(result)
    assert barge.metrics([result])["decided"] == 0
    row["mic_start_device_bounds_ms"] = None
    assert barge._measure(previous, row, tmp_path, data, PLAN)["player_trace"] == trace
    previous["wake_event"] = dict(WAKE, generation=3)
    assert "player_trace" not in barge._measure(previous, row, tmp_path, data, PLAN)
