"""Separate a capture window, a microphone interval, and a device verdict."""
import csv
import json

import pytest

from echo_eval.judge import dialogue_audio_batch as batch, dialogue_quality as q
from echo_eval.judge import dialogue_reply_audio as audio
from test_dialogue_audio_batch import _row, _save, _result


def test_observable_pause_is_not_speech_or_proof_of_completion():
    levels = [10] * 30 + [400] * 25 + [10] * 18 + [700] * 26 + [10] * 68
    record = dict(timing=dict(first_audio_ms=200, acoustic_onset_ms=300, acoustic_end_ms=990, alignment=.99))
    a = audio.observe({"capture_status":"complete"}, record, levels)
    assert a["reply_end"] == "unknown" and a["status"] == "review"
    assert (a["span_ms"], a["active_ms"], a["tail_quiet_ms"]) == (690,510,680)
    assert a["intervals"] == [dict(start_ms=300,end_ms=550),dict(start_ms=730,end_ms=990)]
    assert audio.observe(dict(playback_end_confirmed=True), record, levels)["reply_end"] == "confirmed"
    assert "qa" not in record and "acoustic_clip_ready" not in record["timing"]


@pytest.mark.parametrize("risk", [dict(context_reset_at=1),dict(reply_interrupted=True),
    dict(planned_interruption=True),dict(recording_end_reason="no_progress_timeout"),
    dict(match_status="ambiguous"),dict(attribution=dict(status="uncertain"))])
def test_risk_keeps_onset_but_cannot_create_whole(risk):
    rec = dict(timing=dict(first_audio_ms=0, acoustic_onset_ms=500, alignment=.98))
    levels = [20]*50 + [300]*40 + [10]*55 + [400]*60 + [10]*120
    candidate = audio.observe({},rec,levels)
    assert candidate["status"] == "review" and candidate["end_ms"] == 900
    blocked = audio.observe(risk,rec,levels)
    assert blocked["status"] == "onset" and blocked["risk"] and "end_ms" not in blocked
    assert audio.observe({},rec,levels[:90])["status"] == "onset"


def test_review_only_does_not_send_audio_or_text(tmp_path,monkeypatch):
    root,out = tmp_path/"source",tmp_path/"out"
    _save(root,[dict(_row(root,1),review_only=True,reply_end="unknown",capture_status="complete")])
    monkeypatch.setattr(q, "configured", lambda *a: {"model_id":"fake"})
    monkeypatch.setattr(q, "request_score", lambda *a,**kw: pytest.fail("review sent"))
    monkeypatch.setattr(q.dialogue_transcription, "configured", lambda: object())
    monkeypatch.setattr(q.dialogue_transcription, "transcribe", lambda *a,**kw: pytest.fail("review transcribed"))
    s=batch.score_audio_batch(root,out,transcribe=True,score_content=True,score_mos=True)
    record = _result(out,1)
    a = record["reply_audio"]
    assert a["status"] == "review" and a["capture_status"] == "complete" and a["reply_end"] == "unknown"
    assert len(a["clip_sha256"]) == 64 and a["span_ms"] == 700
    assert not s["recording"]["isolated"] and not s["segment_mos"]["eligible"]
    assert s["reply_audio"]["counts"] == {"review":1} and "transcription" not in record
    assert not list(out.rglob("*.wav"))
    with (out/"turns.csv").open(encoding="utf-8-sig",newline="") as f:
        row = next(csv.DictReader(f))
        assert json.loads(row["回复录音证据 JSON"]) == a
        assert json.loads(row["现场环境诊断 JSON"]) == record["environment"]


def test_capture_complete_and_uncertain_end_are_independent(tmp_path):
    root,out=tmp_path/"input",tmp_path/"output"
    cases = [dict(capture_status="complete",reply_end="unknown"),
             dict(capture_status="truncated"),dict(reply_end="interrupted"),
             dict(interrupted=True,capture_status="complete",reply_end="unknown"),dict(capture_status="failed")]
    _save(root,[dict(_row(root,i),**c) for i,c in enumerate(cases,1)])
    summary = batch.score_audio_batch(root,out)
    assert summary["recording"]["isolated"] == 1
    first = _result(out,1)["reply_audio"]
    assert first["status"] == "whole" and first["reply_end"] == "unknown"
    for i in range(2,6):
        r=_result(out,i)
        assert r["reply_audio"]["status"] not in ("whole","review","segment")
        assert not r["segment_mos"]["eligible"]
        assert r["timing"]["first_audio_ms"] == 800


@pytest.mark.parametrize("bad", [dict(reply_end="confirmed"),dict(review_only="true"),dict(capture_status=1)])
def test_manifest_cannot_invent_verdict(tmp_path,bad):
    root=tmp_path/"input"
    _save(root,[dict(_row(root,1),**bad)])
    with pytest.raises(ValueError):
        batch.score_audio_batch(root,tmp_path/"output")
