"""Platform telemetry must leave device verdicts and scores alone."""
from array import array
import csv
import json

import pytest

from echo_eval.judge import dialogue_health as health, dialogue_quality as quality
from test_dialogue_acoustic import _capture, _write
from test_dialogue_recording import _read
from test_dialogue_text_evidence import capture


def row(**fields):
    return dict({"played": True, "timing": {}, "asr": {"status": "skipped"},
                 "text": {"status": "skipped"}, "mos": {"status": "skipped"}}, **fields)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_low_asr_and_zero_text_are_still_measurements(tmp_path, monkeypatch):
    for n in (1, 2):
        directory = capture(tmp_path, n)
        if n == 1:
            _capture(directory, mixed=False)
    monkeypatch.setattr(quality, "configured", lambda *_: {})
    monkeypatch.setattr(quality, "score_session", lambda *_: quality.missing("disabled"))
    monkeypatch.setattr(quality, "evaluate", lambda *args: dict(status="scored", score=0, attempts=2)
                        if args[0] == "text" else quality.missing("disabled"))
    out = tmp_path / "quality"
    summary = quality.score_batch(tmp_path, out, None, "", "")
    stats = summary["platform_health"]
    assert stats["processed"] == stats["played"] == stats["measured"] == 2
    assert stats["captured"] == 1 and stats["issues"]["capture"] == 1
    assert stats["models"] == dict(scored=2, failed=0, reused=0)
    assert stats["issues"]["scoring"] == stats["issues"]["response"] == 0
    record = read(out / "2/metrics.json")
    assert record["text"]["score"] == 0 and record["qa"]["status"] == "失败"
    assert record["platform_health"]["measured"]
    assert record["platform_health"]["issues"]["capture"] == ["question", "microphone"]
    assert summary["metric_retries"] == dict(attempted=2, recovered=2)
    assert "平台健康" in (out / "turns.html").read_text(encoding="utf-8")
    with (out / "turns.csv").open(encoding="utf-8-sig", newline="") as f:
        first, second = csv.DictReader(f)
    assert first["有单轮指标"] == second["有单轮指标"] == "是"
    assert second["平台排查项"] == "采集异常" and "麦克风" in second["排查建议"]
    assert quality.score_batch(tmp_path, out, None, "", "", report_only=True)["platform_health"] == stats


def test_quiet_dropout_interference_and_broken_files_are_distinct(tmp_path):
    for i in range(1, 8):
        directory = tmp_path / str(i)
        directory.mkdir()
        meta = _capture(directory, response="two" if i == 3 else "none", silence=3100)
        mic = directory / "microphone.wav"
        if i == 2:
            _write(mic, _read(mic)[:1320 * 16] + array("h", [0] * 64000))
        if i == 4:
            meta["noise_mix"]["mixedSha256"] = "x" * 64
        if i == 5:
            mic.write_bytes(mic.read_bytes()[:-50])
        if i == 6:
            _write(mic, [0] * 80000)
        if i == 7:
            meta["question_playback_completed"] = False
        quality.write_atomic(directory / "voice.json", dict(meta, case_id=str(i), turn=1))
    out = tmp_path / "report"
    summary = quality.score_batch(tmp_path, out, None, "", "", replay_mode="offline")
    stats = summary["platform_health"]
    assert stats["played"] == stats["processed"] == 6 and stats["captured"] == 4
    assert stats["issues"]["response"] == 1 and stats["issues"]["capture"] == 3
    assert stats["issues"]["acoustic"] == 2 and stats["issues"]["scoring"] == 0
    assert stats["models"] == dict(scored=0, failed=0, reused=0)
    rows = [read(out / f"{n}/metrics.json") for n in range(1, 8)]
    flags = [r["platform_health"]["issues"] for r in rows[:-1]]
    assert flags[0]["response"] == ["quiet"] and "acoustic" not in flags[0]
    assert flags[1]["acoustic"] == ["dropout"]
    assert flags[2]["acoustic"] == ["multiple"] and rows[2]["platform_health"]["measured"]
    assert flags[3]["capture"] == ["mixed_digest"]
    assert flags[4]["capture"] == ["microphone"]
    assert flags[5]["capture"] == ["silent_input"]
    assert "platform_health" not in rows[6]
    assert all("recording_risk" not in r["timing"] for r in rows)


@pytest.mark.parametrize("extra", [
    dict(planned_interruption=True), dict(context_reset_at=1), dict(reply_interrupted=True),
    dict(attribution={"status": "uncertain"}), dict(attribution={"reply_source_turns": [1]}),
    dict(outcome="capture_error"), dict(evidence_source="audio_only"),
])
def test_do_not_blame_device_for_other_windows(tmp_path, extra):
    meta = dict(_capture(tmp_path), match_status="matched", tts_first_output=True)
    record = row(timing={"recording_status": "uncertain"})
    check = health.inspect_turn(tmp_path, meta, record)
    assert check["issues"]["response"] == ["unverified_output"]
    assert "response" not in health.inspect_turn(tmp_path, dict(meta, **extra), record)["issues"]


@pytest.mark.parametrize("fields,expected", [
    (dict(asr=dict(status="scored", accuracy=0)), True),
    (dict(text=dict(status="scored", score=0)), True),
    (dict(segment_mos=dict(status="scored", score=1)), True),
    (dict(timing=dict(asr_first_ms=0, asr_event="ASR_FINAL")), False),
    (dict(timing=dict(first_audio_ms=0)), True),
    (dict(timing=dict(tail_to_output_ms=100)), True),
    (dict(timing=dict(waveform_review=dict(first_audio_ms=100))), False),
    (dict(asr_tail=dict(status="有效", raw_ms=1)), True),
    (dict(asr_tail=dict(status="时钟边界", raw_ms=1)), False),
    (dict(e2e_mos=dict(status="scored", score=5)), False),
])
def test_coverage_respects_independent_evidence(tmp_path, fields, expected):
    assert health.inspect_turn(tmp_path, {}, row(**fields))["measured"] is expected


def test_partial_and_session_counts_do_not_inflate_health(tmp_path):
    record = row(text=dict(status="error", attempts=3), mos=dict(status="configuration_error"),
                 segment_mos=dict(status="scored", score=3, reused_from_report=True))
    record["platform_health"] = health.inspect_turn(tmp_path, {}, record)
    unplayed = row(played=False, e2e_mos=dict(status="scored", score=2, attempts=1))
    pending = row(text=dict(status="scored", score=5, attempts=1), segment_mos=dict(status="pending"))
    rows = [unplayed, record, pending]
    stats = health.aggregate(rows)
    assert stats["played"] == 2 and stats["processed"] == quality.processed_played(rows) == 1
    assert stats["issues"]["scoring"] == stats["issues"]["capture"] == 1
    assert stats["measured"] == 1 and stats["models"] == dict(scored=1, failed=1, reused=1)
    assert health.aggregate([row()]) is None
    assert health.aggregate([{}]) is None


def test_diagnostics_do_not_erase_real_metrics(tmp_path, monkeypatch):
    def broken(*_):
        raise RuntimeError("private details")
    monkeypatch.setattr(health, "_audio_defects", broken)
    result = health.inspect_turn(tmp_path, {}, row(text=dict(status="scored", score=0)))
    assert result["measured"] and result["issues"]["insufficient"] == ["diagnostic_error"]
    assert "private" not in str(result)
