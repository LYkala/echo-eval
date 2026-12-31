"""Resuming a WAV import never changes evidence or expands model permissions."""
import json
import os
from pathlib import Path
import shutil

import pytest

from echo_eval.judge import dialogue_audio_batch as batch, dialogue_quality as quality
from test_dialogue_audio_batch import _result, _row, _save


@pytest.fixture
def pair(tmp_path, monkeypatch):
    source = tmp_path / "pairs"
    _save(source, [dict(_row(source, 1, mixed=True), expected_text="question")])
    plugin = tmp_path / "local.py"
    plugin.write_text("# synthetic recognizer", encoding="utf-8")
    monkeypatch.setenv("ECHO_EVAL_REPLY_RECOGNIZER", str(plugin))
    monkeypatch.delenv("ECHO_EVAL_REPLY_WHISPER_MODEL", raising=False)
    monkeypatch.setattr(batch.dialogue_transcription, "_recognize", lambda *a: "heard")
    monkeypatch.setattr(quality, "configured", lambda path, profile: dict(model_id=profile))
    monkeypatch.setattr(quality, "request_score", lambda *a, **k: pytest.fail("unexpected model request"))
    return source, tmp_path / "out"


def _files(directory):
    return {p.relative_to(directory):p.read_bytes() for p in directory.rglob("*") if p.is_file()}


def test_offline_resume_rebuilds_report_and_preserves_input(pair, monkeypatch):
    source, out = pair
    original = _files(source)
    saved = quality.publish
    published = []

    def during_worker(path, records, planned, state, **kwargs):
        value = saved(path, records, planned, state, **kwargs)
        if path == out and state == "completed":
            with pytest.raises(RuntimeError, match="正在运行"):
                with quality.exclusive(out / "worker.lock"):
                    pytest.fail("report published after releasing the batch lock")
            published.append(value["recording_options"])
        return value

    monkeypatch.setattr(quality, "publish", during_worker)
    batch.main([str(source), str(out)])
    marker = (out / batch.SOURCE_MARKER).read_text(encoding="utf-8")
    assert "pairs" not in marker and "question" not in marker
    old = _result(out, 1)
    (out / "turns.html").unlink()
    batch.main([str(source), str(out), "--resume"])
    assert (out / "turns.html").exists() and _files(source) == original
    assert _result(out, 1)["timing"] == old["timing"]
    assert published == [dict(transcribe=False, score_content=False, score_mos=False)] * 2
    assert not list(out.rglob("*.wav"))


def test_orphaned_content_request_needs_consent_other_work_survives(pair, monkeypatch):
    source, out = pair
    calls = []

    def request(model, kind, data, audio=None, **kwargs):
        calls.append(kind)
        if kind == "text" and calls.count("text") == 1:
            raise KeyboardInterrupt()
        return dict(status="scored", score=0 if kind == "text" else 4, reason="synthetic")

    monkeypatch.setattr(quality, "request_score", request)
    args = [str(source), str(out), "--transcribe", "--score-content", "--score-mos"]
    with pytest.raises(KeyboardInterrupt):
        batch.main(args)
    assert calls == ["mos", "text"]
    assert _result(out, 1)["mos"]["score"] == 4
    assert list(out.rglob(".request-transcript_content-*.json"))
    monkeypatch.setattr(batch.dialogue_transcription, "_recognize", lambda *a: pytest.fail("repeated transcription"))
    batch.main([*args, "--resume"])
    row = _result(out, 1)
    assert calls == ["mos", "text"] and row["transcription"]["reused"]
    assert row["transcript_content"]["error_code"] == "outcome_unknown"
    batch.main([*args, "--resume", "--retry-uncertain-requests"])
    batch.main([*args, "--resume"])
    assert calls == ["mos", "text", "text"]
    assert _result(out, 1)["transcript_content"]["score"] == 0
    assert not list(out.rglob(".request-*.json"))
    assert json.loads((out / "summary.json").read_bytes())["supplementary"]["content_mean"] == 0


def test_only_reuse_identical_model_input_on_resume(pair, monkeypatch):
    source, out = pair
    calls = []

    def request(model, kind, data, audio=None, **kwargs):
        calls.append(model["model_id"])
        return dict(status="scored", score=4, reason="ok")

    monkeypatch.setattr(quality, "request_score", request)
    batch.score_audio_batch(source, out, score_mos=True, audio_profile="same")
    with pytest.raises(ValueError, match="启用项"):
        batch.score_audio_batch(source, out, score_mos=True, audio_profile="new", resume=True)
    with pytest.raises(ValueError, match="启用项"):
        batch.score_audio_batch(source, out, resume=True)
    monkeypatch.setattr(quality, "configured", lambda *args: dict(model_id="revised"))
    for _ in range(2):
        batch.score_audio_batch(source, out, score_mos=True, audio_profile="same", resume=True)
    assert calls == ["same", "revised"]


@pytest.mark.parametrize("field", ["resume", "retry_unknown", "paired_resume", "paired_metrics"])
def test_manifest_never_grants_retry_or_billing_permission(pair, field):
    source, out = pair
    entry, = json.loads((source / "manifest.json").read_bytes())
    _save(source, [dict(entry, **{field:True})])
    with pytest.raises(ValueError, match="未支持字段"):
        batch.score_audio_batch(source, out)
    assert not out.exists()


@pytest.mark.parametrize("option", [
    dict(score_mos=True), dict(transcribe=True), dict(transcribe=True, score_content=True),
])
def test_options_do_not_automatically_carry_over_or_expand(pair, option):
    source, out = pair
    batch.score_audio_batch(source, out)
    original = _files(out)
    with pytest.raises(ValueError, match="启用项"):
        batch.score_audio_batch(source, out, resume=True, **option)
    assert _files(out) == original


@pytest.mark.parametrize("target", ["manifest", "question", "microphone", "input_root", "report_root"])
def test_binding_rejects_changed_bytes_and_copied_directories(pair, tmp_path, target):
    source, out = pair
    batch.score_audio_batch(source, out)
    if target == "input_root":
        source = shutil.copytree(source, tmp_path / "copied-pairs")
    elif target == "report_root":
        out = shutil.copytree(out, tmp_path / "copied-report")
    elif target == "manifest":
        path = source / "manifest.json"
        path.write_bytes(path.read_bytes() + b" ")
    else:
        path = source / "demo" / "turn-1" / (target + ".wav")
        samples = bytearray(path.read_bytes())
        samples[-1] ^= 1
        path.write_bytes(samples)
    original = _files(out)
    with pytest.raises(ValueError, match="已变化"):
        batch.score_audio_batch(source, out, resume=True)
    assert _files(out) == original


@pytest.mark.parametrize("target", ["worker.lock", "audio-source.json", "1/turn-1/metrics.json", "input"])
def test_hardlinks_in_existing_report_or_source_are_refused(pair, tmp_path, target):
    source, out = pair
    batch.score_audio_batch(source, out)
    linked = source / "demo/turn-1/microphone.wav" if target == "input" else out / target
    os.link(linked, tmp_path / "alias")
    original = _files(out)
    with pytest.raises(ValueError, match="链接"):
        batch.score_audio_batch(source, out, resume=True)
    assert _files(out) == original


def test_missing_foreign_or_nested_directories_cannot_receive_resumed_writes(pair):
    source, out = pair
    with pytest.raises(ValueError, match="已存在"):
        batch.score_audio_batch(source, out, resume=True)
    assert not out.exists()
    out.mkdir()
    (out / "summary.json").write_bytes(b"foreign")
    for path in (out, source, source / "demo", source.parent):
        with pytest.raises(ValueError):
            batch.score_audio_batch(source, path, resume=True)
    assert _files(out) == {Path("summary.json"):b"foreign"}


def test_worker_lock_and_retry_flag_are_enforced(pair):
    source, out = pair
    with pytest.raises(SystemExit) as error:
        batch.main([str(source), str(out), "--retry-uncertain-requests"])
    assert error.value.code == 2 and not out.exists()
    batch.score_audio_batch(source, out)
    original = _files(out)
    with quality.exclusive(out / "worker.lock"), pytest.raises(RuntimeError, match="正在运行"):
        batch.score_audio_batch(source, out, resume=True)
    assert _files(out) == original
