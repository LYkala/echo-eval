"""INFO and DEBUG can arrive in either order and via different log readers."""
import csv
import json
import shlex
from types import SimpleNamespace

import pytest

from echo_eval.judge import dialogue_qa
from echo_eval.runner import dialogue_diagnostics as diag, dialogue_text as dt, dialogue_voice as voice
from echo_eval.runner.voice_capture import timing_event
from echo_eval.runner.voice_clock import device_event_ms


WAKE = dict(run="run", request_id="req", generation=1, session_id="s")
FINAL = dict(WAKE, event="ASR_FINAL", utterance=1, turn="u1", revision="2", text_id=3,
             record_seq=7, time="2026-12-22 10:10:01.000 +0800", complete=True, text_length=3)
OUTPUT = dict(WAKE, event="TTS_FIRST_OUTPUT", record_seq=10, request_turn="u1", output_epoch=1,
              time="2026-12-22 10:10:02.000 +0800")
META = dict(wake_event=WAKE, question_device_start_ms=device_event_ms(FINAL)-1000,
            speech_offset_ms="2500", question_playback_completed=True)


def body(header=FINAL, text="你好吗", **kw):
    row = dict(header, text=text, part=1, parts=1, record_seq=header["record_seq"]+1)
    row.pop("text_length")
    row.update(kw)
    return row


def test_receive_summary_and_debug_for_recognition_and_reply():
    caption = dict(FINAL, event="TTS_TEXT", text_id=5, record_seq=12, request_turn="u1",
                   turn="bot", text_length=2)
    rows = [FINAL, body(), OUTPUT, caption, body(caption, "你好")]
    events = [timing_event("AISF_VOICE_TIMING: " + json.dumps(r)) for r in rows]
    rec = voice.evidence(events, "你好吗", WAKE, True)
    assert rec["asr_text"] == "你好吗" and rec["reply_text"] == "你好" and rec["tts_first_output"]
    rec["wake_event"] = WAKE
    voice.record_window_asr(rec, events, 0, "你好吗")
    assert rec["asr_text"] == "你好吗" and len(rec["asr_segments"]) == 1
    assert events == rows
    assert dt.text_events(dt.text_events(events)) == dt.text_events(events)


def test_no_text_never_implies_bad_recognition_or_a_fabricated_transcript():
    rec = voice.evidence([FINAL, OUTPUT], "你好吗", WAKE, True)
    assert not rec["asr_text"] and rec["note"] == diag.MISSING
    rec.update(META, window_diagnostics=diag.observe(META, [FINAL, OUTPUT]))
    voice.record_window_asr(rec, [FINAL, OUTPUT], 0, "你好吗")
    assert rec["sentence_match"] is None and not rec.get("wer")
    assert dialogue_qa.decide(rec, {}, {}) == ("待确认", diag.MISSING)
    assert diag.summary([rec])["compact_without_text"] == 1
    assert diag.summary([dict(rec, asr_text="你好吗")])["compact_without_text"] == 0


def test_java_length_and_out_of_order_fragments_allow_exact_duplicates():
    a = body(text="好", parts=2)
    b = body(text="🙂", parts=2, part=2, record_seq=9)
    assert voice.joined_parts([b, FINAL, a, a, FINAL]) == "好🙂"
    assert voice.joined_parts([a, b]) == "好🙂"
    assert voice.joined_parts([{"text": "旧格式"}]) == "旧格式"
    assert voice.joined_parts([]) is None


def replay_log(monkeypatch, *records):
    def shell(adb, command, timeout):
        assert "logcat -d" in command and "ASR_FINAL" in command and timeout <= 2
        return "\n".join("AISF_VOICE_TIMING: " + json.dumps(r) for r in records)
    monkeypatch.setattr(dt, "shell_bytes", shell)


def test_ring_buffer_can_complete_the_latest_revision_without_using_expected_text(monkeypatch):
    previous = body(text="你", revision="1", record_seq=5, text_id=2)
    first = body(text="你", parts=2)
    second = body(text="好呀", parts=2, part=2, record_seq=9)
    replay_log(monkeypatch, second, first, second)
    window = [previous, FINAL, first, OUTPUT]
    recovered = dt.recover_final_payloads(None, window, WAKE, META["question_device_start_ms"])
    restored = dt.merge_final_payloads(window, recovered)
    assert dt.text_events(restored) == [previous, first, second, OUTPUT]
    result = voice.evidence(restored, "你好吗", WAKE, True)
    assert recovered == [second]
    assert result["asr_text"] == "你好呀" and not result["sentence_match"]
    assert result["tts_first_output"]


@pytest.mark.parametrize("invalid", [
    dict(run="other"), dict(request_id="late"), dict(session_id="other"), dict(generation=3),
    dict(revision="9"), dict(text_id=12), dict(time="wrong"), dict(utterance=2), dict(turn="other"),
    dict(gap=True), dict(afterAudioClosed=True), dict(suppressed=True), dict(interrupted=True),
    dict(complete=False), dict(parts=2), dict(text="只有"), dict(text="坏�字"), dict(record_seq=7),
])
def test_reread_never_uses_wrong_record(monkeypatch, invalid):
    replay_log(monkeypatch, body(**invalid))
    assert not dt.recover_final_payloads(None, [FINAL], WAKE, META["question_device_start_ms"])


def test_reread_is_bounded_and_does_not_touch_normal_or_previous_questions(monkeypatch):
    def unexpected(*args, **kw):
        pytest.fail("unexpected logcat reread")
    monkeypatch.setattr(dt, "shell_bytes", unexpected)
    for window in ([], [FINAL, body()], [dict(FINAL, request_id="previous")]):
        assert not dt.recover_final_payloads(None, window, WAKE, META["question_device_start_ms"])
    assert not dt.recover_final_payloads(None, [FINAL], WAKE, device_event_ms(FINAL) + 1)
    def offline(*args, **kw):
        raise dt.AdbError("offline")
    monkeypatch.setattr(dt, "shell_bytes", offline)
    assert not dt.recover_final_payloads(None, [FINAL], WAKE, META["question_device_start_ms"])
    assert dt.recover_final_payloads(None, [FINAL], WAKE, META["question_device_start_ms"], [body()]) == [body()]


def test_older_revision_visible_for_review_only():
    from echo_eval.judge.dialogue_independent import partial_text
    from echo_eval.judge.dialogue_evidence import asr_score
    previous = body(text="你好", revision="1", record_seq=5, text_id=2)
    events = [previous, FINAL, OUTPUT]
    rec = dict(META, question_event_index=0, expected_text="你好吗", asr_text=None,
               attribution={"status":"window"}, window_diagnostics=diag.observe(META, events))
    assert partial_text(rec, events) == "你好"
    assert asr_score(rec, events)["status"] == "skipped"
    assert dialogue_qa.decide(rec, {}, {}) == ("待确认", "部分 ASR 终稿缺少原文")
    assert diag.summary([rec])["compact_without_text"] == 1
    for field in ("turn", "session_id", "request_id", "run", "generation", "utterance"):
        assert not partial_text(rec, [dict(previous, **{field: "other"}), FINAL])
    assert not partial_text(dict(rec, question_event_index=1), events)
    assert not partial_text(rec, [dict(previous, parts=2), FINAL])
    assert not partial_text(rec, [previous, dict(FINAL, interrupted=True)])


@pytest.mark.parametrize("field", dt.IDENTITY + dt.FLAGS)
def test_never_pair_another_scope_or_conflicting_flags(field):
    assert voice.joined_parts([FINAL, body(**{field: "other"})]) is None


@pytest.mark.parametrize("parts", [
    [body(text="你")], [body(parts=2)], [body(part=0)], [body(parts=True)],
    [body(), body(text="你好呀")], [body(), dict(FINAL, text_length=2)],
    [body(text="你好🙂")],
])
def test_withhold_incomplete_or_inconsistent_text(parts):
    rows = [FINAL, *parts]
    assert dt.text_events(rows) == [row for row in rows if dt.compact(row)]
    assert voice.evidence(rows, "你好吗", WAKE, True)["asr_text"] is None


def test_fragments_cannot_be_assembled_across_the_question_marker():
    rec = dict(META)
    rows = [FINAL, body(text="你", parts=2), body(text="好吗", part=2, parts=2)]
    voice.record_window_asr(rec, rows, 2, "你好吗")
    assert rec["asr_text"] is None and not rec["asr_segments"]


def test_dumps_must_be_consistent_with_a_compact_final():
    dump = voice.dump_final_event(json.dumps(dict(recordType="asr", isFinal=True, text="你好吗",
        sessionId="s", turn="u1", requestId="req", generation=1, observedAtMillis=20, revision=2)), WAKE, 10)
    assert voice.compatible_dump_finals([dump], [FINAL]) == [dump]
    for events in ([dict(FINAL, gap=True)], [dict(FINAL, text_length=4)], [FINAL, dict(FINAL, run="r2")]):
        assert not voice.compatible_dump_finals([dump], events)
    assert not voice.compatible_dump_finals([dump, dict(dump, text="你好呀")], [FINAL])


def test_diagnostics_deduplicate_revisions_and_separate_unlinked_output():
    early = dict(OUTPUT, request_turn="previous", clock_offset_ms=-800)
    rows = [FINAL, body(), dict(FINAL, revision="3", text_id=4), dict(FINAL, turn="u2"),
            dict(FINAL, turn="u3", suppressed="backchannel"), dict(FINAL, turn="u4", text_length=0),
            dict(FINAL, turn="u5", clock_offset_ms=-1100), dict(FINAL, turn="u6", request_id="other"),
            dict(FINAL, turn="u7", interrupted=True), early, dict(OUTPUT, clock_offset_ms=600)]
    diag_row = diag.observe(META, rows)
    assert diag.values(dict(window_diagnostics=diag_row)) == ["部分终稿仅有摘要", 2, "是", 1, -1300, 100, "是"]
    assert diag.observe(dict(META, speech_offset_ms=None), rows)["first_output_delta_ms"] is None
    assert diag.observe(META, [FINAL, dict(OUTPUT, clock_offset_ms=-1100)])["linked_turns"] == 0
    assert diag.observe(META, [dict(FINAL, suppressed="backchannel")])["asr_log"] == "未见有效终稿"


def test_case_review_and_report(tmp_path, monkeypatch):
    monkeypatch.setattr(voice, "shell_bytes", lambda *args, **kwargs: "")
    row = dict(META, case_id="c", turn=1, expected_text="你好吗", outcome="reply_unconfirmed",
               question_event_index=1, asr_segments=[])
    (tmp_path / "timeline.json").write_text(json.dumps([dict(FINAL, turn="previous"), FINAL, OUTPUT]))
    voice.review_case_scores(tmp_path, [row], None, single=True)
    case = SimpleNamespace(case_id="c", rounds=[SimpleNamespace(turn=1, input_text="你好吗")])
    voice.save_summary(tmp_path, [case], [row], "")
    with (tmp_path / "turn_results.csv").open(encoding="utf-8-sig") as stream:
        report = next(csv.DictReader(stream))
    assert report["ASR日志状态"] == diag.MISSING and report["WER"] == ""
    assert report["疑似提前播报"] == "是" and report["疑似拆句"] == "否"
    summary = json.loads((tmp_path / "summary.json").read_text(encoding="utf-8-sig"))
    assert summary["window_diagnostics"] == dict(observed=1, split_windows=0, early_output_windows=1,
                                                  linked_early_windows=1, compact_without_text=1)


@pytest.mark.parametrize("before", ["", "INFO", "D", "VERBOSE"])
def test_debug_property_restore_even_on_error(monkeypatch, before):
    levels = [before]

    def shell(adb, command, timeout):
        op, tag, *rest = shlex.split(command)
        assert tag == dt.TAG
        if op == "getprop":
            return levels[-1] + "\n"
        assert op == "setprop"
        levels.append(rest[0])

    monkeypatch.setattr(dt, "shell_bytes", shell)
    with pytest.raises(RuntimeError):
        with dt.debug_timing(None) as setup:
            assert levels[-1] in ("DEBUG", "D", "VERBOSE")
            assert setup == ("already_enabled" if before in ("D", "VERBOSE") else "enabled")
            raise RuntimeError("test cancellation")
    assert levels == ([before] if before in ("D", "VERBOSE") else [before, "DEBUG", before])


def test_cold_tcp_device_reconnects_before_setup(monkeypatch):
    calls = []
    adb = SimpleNamespace(serial="example:5555", connect=lambda timeout_sec: calls.append(timeout_sec))
    def shell(*args, **kwargs):
        if not calls:
            raise dt.AdbError("offline")
        return "D"
    monkeypatch.setattr(dt, "shell_bytes", shell)
    with dt.debug_timing(adb) as setup:
        assert setup == "already_enabled" and calls == [5]


def test_debug_denied_does_not_block_or_overwrite(monkeypatch, capsys):
    def shell(adb, command, timeout):
        if command.startswith("setprop"):
            raise dt.AdbError("denied")
        return "INFO"
    monkeypatch.setattr(dt, "shell_bytes", shell)
    with dt.debug_timing(None) as setup:
        assert setup == "unavailable"
        assert "无法开启" in capsys.readouterr().out


def test_agent_window_warns_once_per_job(tmp_path, capsys):
    from echo_eval import cloud_agent
    folder = tmp_path / "captures" / "voice-test"
    folder.mkdir(parents=True)
    job = dict(id="test", taskType="dialogue-voice")
    seen = set()
    cloud_agent.log_case_errors(job, tmp_path, {}, seen)
    assert not capsys.readouterr().out
    cloud_agent.write_json(folder / "summary.json", {"window_diagnostics": {"compact_without_text": 1}})
    for _ in range(2):
        cloud_agent.log_case_errors(job, tmp_path, {}, seen)
    assert capsys.readouterr().out.count(diag.WARNING) == 1


@pytest.mark.parametrize("legacy", [None, "0", "1"])
def test_agent_scopes_logging_to_worker_lifetime(tmp_path, monkeypatch, legacy):
    from contextlib import ExitStack
    from echo_eval import cloud_agent as agent
    config = agent.REPO_ROOT / "configs" / "device.yaml.example"
    job = dict(id="test", taskType="dialogue-voice", claimId="a", extension=".zip", backend="mock")
    monkeypatch.setattr(agent, "dataset_dir", lambda *args: tmp_path)
    monkeypatch.setattr(agent, "notify", lambda *args: {})
    monkeypatch.setattr(agent, "AdbClient", lambda *args: object())
    levels = ["INFO"]

    def shell(adb, command, timeout):
        if command.startswith("getprop"):
            return levels[-1]
        levels.append(shlex.split(command)[-1])

    def launch(args, **kwargs):
        assert "ECHO_EVAL_DIALOGUE_DEBUG_TIMING" not in kwargs["env"]
        assert levels[-1] == "DEBUG"
        assert kwargs["env"][diag.TIMING_SETUP_ENV] == "enabled"
        return object()

    monkeypatch.setattr(agent.subprocess, "Popen", launch)
    monkeypatch.setattr(dt, "shell_bytes", shell)
    monkeypatch.delenv("ECHO_EVAL_DIALOGUE_DEBUG_TIMING", raising=False)
    if legacy is not None:
        monkeypatch.setenv("ECHO_EVAL_DIALOGUE_DEBUG_TIMING", legacy)
    with ExitStack() as resources:
        agent.start_worker(None, job, tmp_path, config, tmp_path / "active.json", resources=resources)
        assert levels == ["INFO", "DEBUG"]
    assert levels == ["INFO", "DEBUG", "INFO"]


@pytest.mark.parametrize("status", ["enabled", "already_enabled", "unavailable", "unexpected"])
def test_setup_result_does_not_substitute_for_actual_text(monkeypatch, status):
    monkeypatch.setenv(diag.TIMING_SETUP_ENV, status)
    observation = diag.observe(META, [FINAL, OUTPUT])
    assert observation["asr_log"] == diag.MISSING
    assert observation.get("timing_log_setup") == (None if status == "unexpected" else status)
    assert diag.observe(META, [FINAL, body(), OUTPUT])["asr_log"] == "有正文记录"


def test_debug_respects_operator_change(monkeypatch):
    replies = iter(["INFO", "", "DEBUG", "WARN"])
    monkeypatch.setattr(dt, "shell_bytes", lambda *args, **kw: next(replies))
    with dt.debug_timing(None):
        pass


def test_character_accuracy_uses_actual_text_even_if_reference_differs():
    from echo_eval.judge.dialogue_evidence import asr_score
    meta = dict(META, question_event_index=0, expected_text="你好吗")
    assert asr_score(dict(meta), [FINAL])["status"] == "skipped"
    events = [FINAL, body(text="你好呀"), OUTPUT]
    meta.update(voice.evidence(events, meta["expected_text"], WAKE, True))
    score = asr_score(meta, events)
    assert score["text"] == "你好呀" and score["errors"] == 1 and score["reference_units"] == 3
