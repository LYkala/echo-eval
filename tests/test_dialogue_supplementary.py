import csv
import json

import pytest

from echo_eval.judge import dialogue_quality as q
from test_dialogue_segment_scoring import recording


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def configured(tmp_path, monkeypatch):
    plugin = tmp_path / "local.py"
    plugin.write_text('import sys,json\nassert sys.stdin.buffer.read(4)==b"RIFF"\n'
                      'print(json.dumps({"text":"=local <hello>"}))', encoding="utf-8")
    monkeypatch.setenv("ECHO_EVAL_REPLY_RECOGNIZER", str(plugin))
    monkeypatch.delenv("ECHO_EVAL_REPLY_WHISPER_MODEL", raising=False)
    monkeypatch.delenv("ECHO_EVAL_SCORE_LOCAL_REPLY", raising=False)
    monkeypatch.setattr(q, "configured", lambda *args: dict(model_id="mock"))
    monkeypatch.setattr(q, "score_session", lambda *args: q.missing("disabled"))
    calls = []

    def score(model, messages, **kwargs):
        prompt = messages[0]["content"]
        if "独立转写" in prompt:
            data = json.loads(messages[1]["content"])
            assert data["answer"] == "=local <hello>" and data["standalone"] and not data["history"]
            calls.append(data)
            return json.dumps(dict(task_completion=0, correctness=0, relevance=0, reason="zero"))
        return json.dumps(dict(score=4, reason="voice"))

    monkeypatch.setattr(q, "chat_vision", score)
    recording(tmp_path, response="speech")
    return calls


def test_independent_text_grade_requires_explicit_flag_and_never_enters_history(tmp_path, monkeypatch, configured):
    out = tmp_path / "quality"
    first = q.score_batch(tmp_path, out, None, "", "")
    assert not configured and first["supplementary"]["transcribed"] == 1
    assert not first["supplementary"]["content_scored"]
    old = read(out / "1/metrics.json")
    assert old["mos"]["status"] == "scored" and old["text"]["status"] == "skipped"
    monkeypatch.setenv("ECHO_EVAL_SCORE_LOCAL_REPLY", "1")
    result = q.score_batch(tmp_path, out, None, "", "")
    r = read(out / "1/metrics.json")
    assert r["transcription"]["reused"] and len(configured) == 1
    assert result["supplementary"]["content_scored"] == 1 and result["supplementary"]["content_mean"] == 0
    assert r["transcript_content"]["score"] == 0
    assert all(old[k] == r[k] for k in ("qa", "verdict", "timing", "mos", "asr", "text", "reply", "text_evidence"))
    assert not result["coverage"]["text"]["scored"] and result["text_mean"] is None
    assert result["platform_health"]["models"]["scored"] == 2
    assert not r["reply"] and not r["text_evidence"]["eligible"]
    with (out / "turns.csv").open(encoding="utf-8-sig") as f:
        row = next(csv.DictReader(f))
    assert row["独立转写正文"] == "'=local <hello>" and row["独立内容分（百分制）"] == "0.0"
    page = (out / "turns.html").read_text(encoding="utf-8")
    assert "&lt;hello&gt;" in page and "<hello>" not in page
    q.score_batch(tmp_path, out, None, "", "")
    assert len(configured) == 1
    monkeypatch.setattr(q.dialogue_transcription, "configured", lambda: pytest.fail("recognizer opened during report"))
    merged = q.score_batch(tmp_path, out, None, "", "", report_only=True)
    assert merged["supplementary"]["content_scored"] == 1 and len(configured) == 1
    data = read(tmp_path / "1/voice.json")
    q.write_atomic(tmp_path / "1/voice.json", dict(data, expected_answer="changed"))
    updated = q.score_batch(tmp_path, out, None, "", "", report_only=True)
    assert updated["supplementary"]["content_scored"] == 0


def test_ordinary_replay_does_not_launch_recognizer(tmp_path, monkeypatch, configured):
    monkeypatch.setenv("ECHO_EVAL_SCORE_LOCAL_REPLY", "1")
    monkeypatch.setattr(q.dialogue_transcription, "configured", lambda: pytest.fail("recognizer in replay"))
    for mode in ("offline", "missing", "full"):
        report = q.score_batch(tmp_path, tmp_path / mode, None, "", "", replay_mode=mode)
        assert "supplementary" not in report
    assert not configured


def test_plugin_error_is_local_to_that_metric(tmp_path, monkeypatch, configured):
    monkeypatch.setenv("ECHO_EVAL_REPLY_RECOGNIZER", str(tmp_path / "none.exe"))
    result = q.score_batch(tmp_path, tmp_path / "quality", None, "", "")
    assert result["supplementary"]["transcription_errors"] == 1
    assert result["platform_health"]["issues"]["scoring"] == 1
    assert result["mos_status"] == {"scored": 1} and result["first_audio_ms_count"] == 1
