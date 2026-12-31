"""Explicit consent boundaries for single-turn scoring of paired WAV imports."""
import csv
import json

import pytest

from echo_eval.judge import dialogue_quality as q
from echo_eval.judge.dialogue_audio_batch import main, score_audio_batch
from test_dialogue_audio_batch import _row, _save, _result


@pytest.fixture
def paired(tmp_path, monkeypatch):
    source = tmp_path / "pairs"
    rows = [dict(_row(source, 1, mixed=True), expected_text="=question", expected_answer="reference"),
            _row(source, 2, response="two"), _row(source, 3),
            dict(_row(source, 4), interrupted=True)]
    _save(source, rows)
    plugin = tmp_path / "transcribe.py"
    plugin.write_text('import sys\nassert sys.stdin.buffer.read(4)==b"RIFF"\nprint(\'{"text":"heard"}\')', encoding="utf-8")
    monkeypatch.setenv("ECHO_EVAL_REPLY_RECOGNIZER", str(plugin))
    monkeypatch.delenv("ECHO_EVAL_REPLY_WHISPER_MODEL", raising=False)
    monkeypatch.setenv("ECHO_EVAL_SCORE_LOCAL_REPLY", "1")
    profiles, calls = [], []

    def configured(path, name):
        profiles.append(name)
        return dict(model_id=name)

    def request(model, kind, data, audio=None, **kwargs):
        calls.append((model["model_id"], kind))
        if kind == "text":
            assert audio is None and data == dict(question="=question", answer="heard", expected_answer="reference",
                                                   history=[], standalone=True, answer_source="local_transcription")
            return dict(status="scored", score=0, reason="wrong")
        assert kind in ("mos", "segment_mos") and audio.startswith(b"RIFF")
        assert "reference" not in json.dumps(data) and "heard" not in json.dumps(data)
        return dict(status="scored", score=4, reason="ok")

    monkeypatch.setattr(q, "request_score", request)
    monkeypatch.setattr(q, "configured", configured)
    monkeypatch.setattr(q, "score_session", lambda *a,**k:pytest.fail("no session upload"))
    return source, tmp_path / "report", profiles, calls


@pytest.mark.parametrize("content,mos", [(False,False),(True,False),(False,True),(True,True)])
def test_separate_model_options_never_upgrade_device_metrics(paired, content, mos):
    source, out, profiles, calls = paired
    flags = (["--transcribe","--score-content"] if content else []) + (["--score-mos"] if mos else [])
    main([str(source),str(out),"--audio-profile","speaker","--text-profile","reader",*flags])
    report = q.read_json(out / "summary.json")
    assert report["report_mode"] == ("paired" if flags else "offline")
    assert set(profiles) == ({"speaker"} if mos else set()) | ({"reader"} if content else set())
    assert calls.count(("reader","text")) == int(content)
    assert calls.count(("speaker","mos")) == 2 * int(mos)
    assert calls.count(("speaker","segment_mos")) == int(mos)
    assert len(calls) == 3*int(mos)+int(content)
    assert not list(out.rglob("*.wav"))
    whole, piece, no_ref, interrupted = [_result(out,i) for i in range(1,5)]
    for record in (whole,piece,no_ref,interrupted):
        assert "qa" not in record and not record["reply"]
        assert record["text"]["status"] == record["asr"]["status"] == "skipped"
    assert "transcription" not in piece and "transcription" not in interrupted
    assert "transcription" in whole if content else "transcription" not in whole
    if content:
        assert report["supplementary"]["content_mean"] == 0 and report["supplementary"]["transcribed"] == 2
        assert no_ref["transcript_content"]["status"] == "skipped"
        assert report["text_mean"] is None and not report["coverage"]["text"]["scored"]
    assert report["segment_mos"]["scored"] == int(mos)
    with (out / "turns.csv").open(encoding="utf-8-sig",newline="") as f:
        assert next(csv.DictReader(f))["参考问句"] == "'=question"


def test_missing_transcription_does_not_send_audio_instead(paired,monkeypatch):
    source,out,profiles,calls = paired
    with pytest.raises(ValueError,match="--transcribe"):
        score_audio_batch(source,out,score_content=True)
    monkeypatch.setenv("ECHO_EVAL_REPLY_RECOGNIZER",str(out / "absent.exe"))
    report = score_audio_batch(source,out,transcribe=True,score_content=True)
    assert not calls and report["supplementary"]["transcription_errors"] == 2
    assert report["recording"]["measured"] == 4


@pytest.mark.parametrize("bad", [dict(expected_text=" "),dict(expected_text="x"*4097),
    dict(expected_text="\0"),dict(expected_text=1),dict(expected_answer="missing question"),
    dict(score_mos=True),dict(score_content=True),dict(model_config="secret")])
def test_manifest_cannot_enable_judges_or_inject_invalid_text(tmp_path,bad):
    source=tmp_path/"pairs"
    _save(source,[dict(_row(source,1),**bad)])
    with pytest.raises(ValueError):
        score_audio_batch(source,tmp_path/"out")


def test_ordinary_replays_cannot_enable_recording_judges(tmp_path):
    with pytest.raises(ValueError,match="纯录音"):
        q.score_batch(tmp_path, tmp_path/"out", None,"","",replay_mode="offline",paired_metrics={"mos"})
