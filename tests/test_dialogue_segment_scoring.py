"""Segment MOS is independent of completion, previous sessions and model outages."""
import csv
import hashlib
import json

import pytest

from echo_eval.judge import dialogue_quality as q
from echo_eval.judge.dialogue_replay import ArchivedRows
from echo_eval.judge.dialogue_table import METRICS, SEGMENT_SCORE
from test_dialogue_acoustic import _capture
from test_dialogue_mos_result import AUDIO, MODEL, NULL, VALID
from test_dialogue_text_evidence import capture


def recording(batch, case=1, *, response="two", **tags):
    d = batch / str(case)
    d.mkdir()
    meta = _capture(d, response=response)
    meta.update(case_id=str(case), turn=1, outcome="reply_unconfirmed", expected_text="问句", **tags)
    q.write_atomic(d/"voice.json", meta)
    q.write_atomic(d/"timeline.json", [])
    return d


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    def fail(*args, **kwargs):
        pytest.fail("unexpected network request")
    monkeypatch.setattr(q, "configured", lambda *_: dict(model_id="test", max_retries=4))
    monkeypatch.setattr(q, "chat_vision", fail)
    monkeypatch.setattr(q, "submit_audio", fail)
    monkeypatch.setattr(q, "score_session", lambda *_: q.missing("offline"))


def test_unconfirmed_and_reset_separate_from_whole_turn(tmp_path, monkeypatch):
    recording(tmp_path)
    recording(tmp_path, 2, response="speech", context_reset_at=1)
    recording(tmp_path, 3, response="speech")
    recording(tmp_path, 4, response="none")
    recording(tmp_path, 5, reply_interrupted=True)
    prompts = []

    def score(model, messages, **kwargs):
        assert model["max_retries"] == 0
        prompt = messages[0]["content"]
        prompts.append(prompt)
        if prompt == q.SEGMENT_PROMPT:
            assert "问句" not in messages[1]["content"][0]["text"]
            return VALID
        assert prompt == q.AUDIO_PROMPT
        return '{"score":2,"reason":"音质一般"}'

    monkeypatch.setattr(q, "chat_vision", score)
    out = tmp_path / "quality"
    summary = q.score_batch(tmp_path, out, None, "", "")
    assert prompts == [q.SEGMENT_PROMPT, q.SEGMENT_PROMPT, q.AUDIO_PROMPT]
    assert summary["segment_mos"] == dict(version=1, played=5, eligible=2, scored=2,
                                          reset_eligible=1, mean=4.5, errors=0)
    assert summary["mos_mean"] == 2 and summary["e2e_mos_mean"] is None
    assert summary["coverage"]["mos"]["scored"] == 1
    assert summary["qa"]["success"] == summary["interaction"]["success"] == 0
    assert summary["processed_played_rounds"] == 5
    assert (out/"1"/"segment.wav").exists() and not (out/"1"/"reply.wav").exists()
    assert not (out/"3"/"segment.wav").exists()
    with (out/"turns.csv").open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert rows[0][SEGMENT_SCORE] == "4.5" and rows[0][METRICS[4]] == ""
    assert rows[0]["片段SHA256"] == hashlib.sha256((out/"1"/"segment.wav").read_bytes()).hexdigest()
    assert rows[1]["片段会话重建"] == "是" and rows[2][SEGMENT_SCORE] == ""
    assert "片段 MOS 均分 4.50" in (out/"turns.html").read_text(encoding="utf-8")
    rebuilt = q.score_batch(tmp_path, out, None, "", "", report_only=True)
    assert rebuilt["segment_mos"] == summary["segment_mos"] and len(prompts) == 3


def test_replay_reuses_only_verified_segment_and_no_extra_files(tmp_path, monkeypatch):
    recording(tmp_path)
    out = tmp_path/"quality"
    monkeypatch.setattr(q, "chat_vision", lambda *args, **kwargs: VALID)
    q.score_batch(tmp_path, out, None, "", "")
    archive = ArchivedRows(tmp_path/"attempt")
    with (out/"turns.csv").open(encoding="utf-8-sig", newline="") as stream:
        row, = csv.DictReader(stream)
    snap = q.read_json(out/"1"/"metrics.json")
    info = snap["segment_mos"]
    for field, wrong in (("片段起点(ms)", "10"), ("片段终点(ms)", "11"), ("片段SHA256", ""),
                         ("混音SHA256", "other"), ("片段状态", "pending"), (SEGMENT_SCORE, "nan")):
        archive.tables = [{("1", 1): dict(row, **{field: wrong})}]
        assert archive.for_segment(snap, info) is None
    assert archive.reused == 0
    archive.tables = [{("1", 1): row}]
    monkeypatch.setattr(q, "chat_vision", lambda *a, **kw: pytest.fail("duplicate call"))
    for mode in ("offline", "missing"):
        report = tmp_path / mode
        summary = q.score_batch(tmp_path, report, None, "", "", archived_rows=archive, replay_mode=mode)
        assert summary["segment_mos"]["mean"] == 4.5 and summary["mos_mean"] is None
        assert not list(report.rglob("*.wav"))
    assert archive.reused == 2
    # A re-render must not trust a score for a changed recording.
    q.write_atomic(out/"1"/"metrics.json", dict(snap, segment_mos=dict(info, clip_sha256="incorrect")))
    assert q.score_batch(tmp_path, out, None, "", "", report_only=True)["segment_mos"]["scored"] == 0


@pytest.mark.parametrize("report_only", [True, False])
def test_same_pcm_reuses_score_but_refreshes_provenance(tmp_path, monkeypatch, report_only):
    recording(tmp_path)
    out = tmp_path / "quality"
    monkeypatch.setattr(q, "chat_vision", lambda *args, **kwargs: VALID)
    q.score_batch(tmp_path, out, None, "", "")
    path = out / "1/metrics.json"
    snapshot = q.read_json(path)
    previous = snapshot["segment_mos"]
    previous.update(first_phrase=True, safe_end_ms=3900, soft_attack=True)
    q.write_atomic(path, snapshot)
    monkeypatch.setattr(q, "chat_vision", lambda *a, **kw: pytest.fail("unexpected repeat scoring"))
    summary = q.score_batch(tmp_path, out, None, "", "", report_only=report_only)
    segment = q.read_json(path)["segment_mos"]
    assert segment["score"] == previous["score"] and "supplementary" not in summary
    assert not {"first_phrase", "safe_end_ms", "soft_attack"}.intersection(segment)


def test_failed_segment_does_not_recompute_text_or_whole_mos_on_resume(tmp_path, monkeypatch):
    capture(tmp_path, 1, context_reset_at=1)
    recording(tmp_path, 2, response="speech")
    calls = []
    monkeypatch.setattr(q, "segment_clip", lambda *args: (b"wav", dict(start_ms=12,end_ms=920,end_basis="test")))
    monkeypatch.setattr(q.time, "sleep", lambda _: None)

    def score(model, kind, data, audio, **kwargs):
        calls.append(kind)
        if kind == "segment_mos":
            raise q.JudgeClientError("HTTP 503 sensitive")
        return dict(status="scored", score=0 if kind == "text" else 3)

    monkeypatch.setattr(q, "request_score", score)
    out = tmp_path/"quality"
    summary = q.score_batch(tmp_path, out, None, "", "")
    assert summary["segment_mos"]["errors"] == 1 and summary["segment_mos"]["mean"] is None
    assert summary["metric_retries"] == dict(attempted=1, recovered=0)
    assert summary["text_mean"] == 0 and summary["mos_mean"] == 3
    assert "sensitive" not in (out/"1"/"metrics.json").read_text(encoding="utf8")
    assert calls == ["text", "segment_mos", "segment_mos", "segment_mos", "mos"]
    calls.clear()
    # Leave the failed attempt in the original; recover to a separate report.
    def recover(model, kind, *args, **kwargs):
        calls.append(kind)
        return dict(status="scored", score=4)
    monkeypatch.setattr(q, "request_score", recover)
    for _ in range(2):
        result = q.score_batch(tmp_path, tmp_path/"resume", None, "", "", resume=True)
        assert result["segment_mos"]["mean"] == 4 and result["text_mean"] == 0 and result["mos_mean"] == 3
    assert calls == ["segment_mos"] and q.read_json(out/"summary.json") == summary


def test_failing_whole_model_never_triggers_fallback(tmp_path, monkeypatch):
    recording(tmp_path, response="speech")
    def fail(*args, **kwargs):
        raise q.JudgeClientError("HTTP 401")
    monkeypatch.setattr(q, "chat_vision", fail)
    monkeypatch.setattr(q, "segment_clip", lambda *_: pytest.fail("double billing"))
    result = q.score_batch(tmp_path, tmp_path/"q", None, "", "")
    assert result["mos_status"] == {"error": 1}
    assert not result["segment_mos"]["eligible"] and not result["metric_retries"]["attempted"]


def test_segment_never_uses_full_score_or_retries_a_valid_low_score(monkeypatch):
    calls = []
    replies = iter([VALID, NULL, '{"score":1,"reason":"含混"}'])
    def score(model, prompt, audio):
        calls.append((prompt, audio))
        return next(replies)
    monkeypatch.setattr(q, "submit_audio", score)
    whole = q.evaluate("mos", MODEL, {}, {}, AUDIO)
    segment = q.evaluate("segment_mos", MODEL, {}, whole, AUDIO)
    assert segment["score"] == 1 and segment["retry_reasons"] == ["null_score"]
    assert q.evaluate("segment_mos", MODEL, {}, segment, AUDIO) == segment
    assert len(calls) == 3 and calls[0] != calls[1] == calls[2]


@pytest.mark.parametrize("status", [400, 401, 403, 413, 422])
def test_text_permanent_failures_never_trigger_network_retry(monkeypatch, status):
    def reject(*args, **kwargs):
        raise q.JudgeClientError(f"HTTP {status} private response")
    monkeypatch.setattr(q, "chat_vision", reject)
    result = q.evaluate("text", {"model_id":"test"}, {}, {})
    assert result["status"] == "error" and result["attempts"] == 1
    assert "retry_reasons" not in result and "private" not in str(result)


def test_transient_then_invalid_text_shared_budget_and_cache(tmp_path, monkeypatch):
    capture(tmp_path, 1)
    attempts = []
    sleeps = []
    def chat(model, *args, **kwargs):
        attempts.append(model["max_retries"])
        if len(attempts) == 1:
            raise q.JudgeClientError("HTTP 429 sensitive")
        if len(attempts) == 2:
            return "bad JSON"
        return json.dumps(dict.fromkeys(q.DIMENSIONS, 0) | {"reason": "未回答"})
    monkeypatch.setattr(q, "chat_vision", chat)
    monkeypatch.setattr(q.time, "sleep", sleeps.append)
    for _ in range(2):
        summary = q.score_batch(tmp_path, tmp_path/"quality", None, "", "")
        assert summary["metric_retries"] == dict(attempted=1, recovered=1)
        assert summary["text_mean"] == 0
    assert attempts == [0,0,0] and sleeps == [1]
    text = q.read_json(tmp_path/"quality"/"1"/"metrics.json")["text"]
    assert text["retry_reasons"] == ["http_429", "format"]


def test_follow_pending_and_segment_cut_failure_isolated(tmp_path, monkeypatch):
    recording(tmp_path)
    recording(tmp_path, 2)
    out = tmp_path/"quality"
    out.mkdir()
    q.write_atomic(out/"capture.json", dict(planned=2, ready=2, closed=True))
    clip = q.segment_clip
    def split(directory, *args):
        if directory.name == "2":
            raise RuntimeError("sensitive")
        return clip(directory, *args)
    def score(*args, **kwargs):
        pending = q.read_json(out/"summary.json")
        assert pending["segment_mos_status"] == {"pending": 1}
        assert not pending["processed_played_rounds"]
        return VALID
    monkeypatch.setattr(q, "segment_clip", split)
    monkeypatch.setattr(q, "chat_vision", score)
    result = q.score_batch(tmp_path, out, None, "", "", follow=True)
    assert result["processed_played_rounds"] == 2 and result["state"] == "completed"
    assert result["segment_mos"]["scored"] == 1 and result["metric_errors"]["segment_mos"] == 1
    assert "sensitive" not in (out/"turns.csv").read_text(encoding="utf-8-sig")
