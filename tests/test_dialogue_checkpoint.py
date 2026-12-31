"""No real service or field audio. Failures injected at the request boundary."""
from collections import Counter

import pytest

from echo_eval.judge import dialogue_quality as q
from test_dialogue_scoring_resume import capture
from test_dialogue_supplementary import configured


def test_interrupt_during_paid_request_keeps_earlier_scores(tmp_path, monkeypatch):
    batch = capture(tmp_path, 1)
    out = batch/"quality"
    calls = Counter()
    monkeypatch.setattr(q, "final_reply", lambda *_: "answer")
    monkeypatch.setattr(q, "configured", lambda *_: dict(model_id="synthetic"))
    monkeypatch.setattr(q, "scored_clip", lambda *_: (b"wav", dict(end_basis="local")))

    def score(model, kind, *args, **kwargs):
        calls[kind] += 1
        if kind == "mos" and calls[kind] == 1:
            raise KeyboardInterrupt()
        return dict(status="scored", score=0 if kind == "text" else 4)

    monkeypatch.setattr(q, "request_score", score)
    with pytest.raises(KeyboardInterrupt):
        q.score_batch(batch,out,None,"","")
    partial = q.read_json(out/"1/metrics.json")
    assert partial["in_progress"] and partial["text"]["score"] == 0
    assert "timing" in partial and "mos" not in partial
    assert len(list(out.rglob(".request-*.json"))) == 1
    original = {p:p.read_bytes() for p in out.rglob("*") if p.is_file()}
    dest = batch/"recovered"
    progress = q.score_batch(batch,dest,None,"","",resume=True)["metric_progress"]["metrics"]
    assert calls == {"text":1,"mos":1,"e2e_mos":1}
    assert progress["text"]["zero"] == progress["text"]["reused"] == 1
    assert progress["text"]["submitted"] == 0 and progress["mos"]["failed"] == 1
    assert progress["mos"]["reasons"]["outcome_unknown"] == 1
    done = q.score_batch(batch,dest,None,"","",resume=True,retry_unknown=True)
    assert done["mos_mean"] == 4 and calls == {"text":1,"mos":2,"e2e_mos":1}
    q.score_batch(batch,dest,None,"","",resume=True)
    assert calls["mos"] == 2 and original == {p:p.read_bytes() for p in out.rglob("*") if p.is_file()}
    assert "resume_cache" not in q.read_json(dest/"1/metrics.json")
    with pytest.raises(ValueError,match="resume"):
        q.score_batch(batch,out,None,"","",retry_unknown=True)


@pytest.mark.parametrize("wrapped", [False,True])
def test_read_timeout_is_not_billed_again_and_does_not_erase_transcription(tmp_path, monkeypatch, configured, wrapped):
    out = tmp_path/"quality"
    monkeypatch.setenv("ECHO_EVAL_SCORE_LOCAL_REPLY","1")
    calls = []

    def score(model, kind, *args, **kwargs):
        calls.append(kind)
        saved = q.read_json(out/"1/metrics.json")
        assert saved["transcription"]["text"] == "=local <hello>"
        if kind == "mos":
            if wrapped:
                raise q.JudgeClientError("private detail") from TimeoutError()
            raise TimeoutError()
        return dict(status="scored", score=0)

    monkeypatch.setattr(q,"request_score",score)
    for attempt in range(2):
        s=q.score_batch(tmp_path,out,None,"","")
        rows=s["metric_progress"]["metrics"]
        assert rows["mos"]["failed"] == 1 and rows["mos"]["submitted"] == 1-attempt
        assert rows["transcript_content"]["zero"] == rows["transcription"]["scored"] == 1
        assert rows["first_audio_ms"]["scored"] == 1
        record=q.read_json(out/"1/metrics.json")
        assert record["mos"]["error_code"] == "outcome_unknown"
        assert "private detail" not in str(record)
        assert record["reply_audio"]["status"] == "whole" and not record["reply"]
        assert "分项结果" in (out/"turns.html").read_text(encoding="utf8")
    assert calls == ["mos","text"]


def test_model_skip_is_a_receipt_and_not_an_unresolved_submission(tmp_path,monkeypatch,configured):
    out=tmp_path/"quality"
    monkeypatch.setenv("ECHO_EVAL_SCORE_LOCAL_REPLY","1")
    calls=[]
    def request(model,kind,*args,**kwargs):
        calls.append(kind)
        return q.missing("需要前文") if kind=="text" else dict(status="scored",score=3)
    monkeypatch.setattr(q,"request_score",request)
    for _ in range(2):
        q.score_batch(tmp_path,out,None,"","")
        assert not list(out.rglob(".request-*.json"))
        tx=q.read_json(out/"1/metrics.json")["transcript_content"]
        assert tx["status"]=="skipped" and tx["model_skip"]
    assert calls==["mos","text"]


def test_report_rebuild_rejects_old_score_when_cut_changed(tmp_path, monkeypatch, configured):
    out=tmp_path/"quality"
    q.score_batch(tmp_path,out,None,"","")
    before=q.read_json(out/"1/metrics.json")
    assert before["mos"]["status"]=="scored"
    original=q.scored_clip
    def revised(*args):
        wav,info=original(*args)
        return wav[:-8]+b"newbytes", info
    monkeypatch.setattr(q,"scored_clip",revised)
    q.score_batch(tmp_path,out,None,"","",report_only=True)
    after=q.read_json(out/"1/metrics.json")
    assert after["reply_audio"]["clip_sha256"]!=before["reply_audio"]["clip_sha256"]
    assert "transcription" not in after and after["mos"]["status"]=="skipped"


def test_transcription_uses_own_boundaries_and_digest(tmp_path,configured):
    out=tmp_path/"quality"
    q.score_batch(tmp_path,out,None,"","")
    r=q.read_json(out/"1/metrics.json")
    meta=q.read_json(tmp_path/"1/voice.json")
    wav=(out/"1/reply.wav").read_bytes()
    del r["mos"]
    tx=q.dialogue_transcription
    assert tx.eligible(meta,r)
    assert tx.transcribe(tx.configured(),wav,meta,r)["status"]=="transcribed"
    r["reply_audio"]["clip_sha256"]="0"*64
    assert tx.transcribe(tx.configured(),wav,meta,r)["status"]=="skipped"
