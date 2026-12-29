"""Recover scores from sealed evidence. No device, playback, or model service required."""
from collections import Counter
import argparse
import wave

import pytest

from echo_eval.cloud_voice_assets import scoring_progress
from echo_eval.judge import dialogue_quality as q


@pytest.fixture(autouse=True)
def no_live_models(monkeypatch):
    monkeypatch.setenv("ECHO_EVAL_AUDIO_PROFILE", "test_no_model_config")
    monkeypatch.setenv("ECHO_EVAL_TEXT_PROFILE", "test_no_model_config")


def capture(folder, count=2):
    batch = folder / "captures" / "voice-resume"
    for n in range(1, count+1):
        d = batch / str(n)
        (d/"steps").mkdir(parents=True)
        q.write_atomic(d/"voice.json", dict(case_id=str(n), turn=1, expected_text=f"question {n}",
                                            question_playback_completed=True, match_status="matched",
                                            tts_first_output=True, outcome="reply_output_logged",
                                            recording_end_reason="session_finished", playback_end_confirmed=True))
        q.write_atomic(d/"timeline.json", [])
        with wave.open(str(d/"steps"/"microphone.wav"),"wb") as wav:
            wav.setparams((1,2,16000,0,"NONE",""))
            wav.writeframes(b"\x00\x20"*16000)
    q.write_atomic(batch/"summary.json", dict(played_rounds=count, planned_rounds=count))
    return batch


def test_relaunch_only_after_close_and_never_play_again(tmp_path):
    batch = capture(tmp_path)
    worker = q.BackgroundQuality(batch, 2, tmp_path/"unconfigured.yaml")
    worker.process.kill()
    worker._watcher.join(timeout=10)
    worker.checkpoint(1)
    signal = lambda: scoring_progress({"taskType":"dialogue-voice"}, tmp_path)["voiceScoring"]
    assert signal()["interrupted"] and not worker.retried
    worker.checkpoint(2, closed=True)
    assert worker.wait() in (0, 1)
    assert signal() == {"played":2, "interrupted":False}
    summary = q.read_json(worker.out/"summary.json")
    assert summary["processed_played_rounds"] == 2
    assert summary["recovery"] == q.read_json(worker.out/"recovery.json")
    assert summary["recovery"]["attempt"] == 2 and summary["recovery"]["previous_exit_code"] != 0
    assert q.read_json(worker.out/"worker.json")["attempt"] == 2
    assert q.read_json(worker.out/"recovery.json")["played_rounds"] == 2
    pid = worker.process.pid
    worker.wait()
    assert worker.process.pid == pid


def test_missing_evidence_never_claims_completion_or_loops(tmp_path):
    batch = capture(tmp_path)
    worker = q.BackgroundQuality(batch, 2, tmp_path/"unconfigured.yaml")
    worker.checkpoint(1, closed=True)
    assert worker.wait() == 2
    assert q.read_json(worker.out/"summary.json")["state"] == "interrupted"
    assert (worker.out/"worker.failed").is_file()
    assert worker.retried
    pid = worker.process.pid
    assert worker.wait() == 2 and worker.process.pid == pid


def test_recovery_keeps_previous_progress_until_new_results_ready(tmp_path):
    row = dict(case_id="1",turn=1,question="q",played=True,asr={"status":"skipped"},
               text={"status":"skipped"},mos={"status":"skipped"},timing={})
    q.publish(tmp_path, [row], 2, "interrupted")
    previous = (tmp_path/"turns.csv").read_bytes()
    recovery = {"attempt":2,"previous_processed_played_rounds":1,"played_rounds":2}
    pending = dict(row, text={"status":"pending"})
    for rows in ([], [pending]):
        progress = q.publish(tmp_path, rows, 2, "running", recovery=recovery)
        assert progress["processed_played_rounds"] == 1 and progress["state"] == "running"
        assert progress["recovery"] == recovery
        assert (tmp_path/"turns.csv").read_bytes() == previous
    result = q.publish(tmp_path, [row,dict(row,case_id="2")], 2, "completed", recovery=recovery)
    assert result["processed_played_rounds"] == 2


def test_no_relaunch_after_operator_cancel_or_completed_with_metric_errors(tmp_path):
    batch = capture(tmp_path)
    worker = q.BackgroundQuality(batch, 2, tmp_path/"unconfigured.yaml")
    worker.process.kill()
    worker.checkpoint(2, closed=True)
    worker.wait(recover=False)
    assert not worker.retried and (worker.out/"worker.failed").exists()
    other = q.BackgroundQuality(capture(tmp_path/"other"), 2, tmp_path/"unconfigured.yaml")
    other.checkpoint(2, closed=True)
    assert other.wait() in (0, 1)
    report = q.read_json(other.out/"summary.json")
    assert report["state"] == "completed" and "recovery" not in report
    assert not other.retried


def test_manual_resume_reuses_exact_input_and_keeps_source(tmp_path, monkeypatch):
    batch = capture(tmp_path)
    original, dest = batch/"quality", batch/"quality-recovery"
    calls = []
    def score(model, kind, payload, audio, **kwargs):
        calls.append(kind)
        return dict(status="scored", score=0 if kind == "text" else 4)
    monkeypatch.setattr(q,"configured",lambda *args: dict(model_id="synthetic"))
    monkeypatch.setattr(q,"request_score",score)
    monkeypatch.setattr(q,"final_reply",lambda *args: "answer")
    monkeypatch.setattr(q,"scored_clip",lambda *args: (b"RIFF", dict(end_basis="verified")))
    report = q.score_batch(batch,original,None,"","")
    assert Counter(calls) == {"text":2,"mos":2,"e2e_mos":2}
    assert report["text_mean"] == 0
    # Simulate interruption after the text score of the second turn was persisted.
    partial = original/"2"/"metrics.json"
    values = q.read_json(partial)
    values["mos"] = {}
    q.write_atomic(partial, values)
    (original/"2"/"session.json").unlink()
    before = {p:p.read_bytes() for p in original.rglob("*") if p.is_file()}
    calls.clear()
    for _ in range(2):
        summary = q.score_batch(batch,dest,None,"","",resume=True)
        assert summary["processed_rounds"] == 2
        assert summary["text_mean"] == 0 and summary["mos_mean"] == 4
    assert calls == ["mos", "e2e_mos"]
    assert before == {p:p.read_bytes() for p in original.rglob("*") if p.is_file()}
    calls.clear()
    # A broken recovery cache must not hide still-valid original scores.
    (dest/"1"/"session.json").write_bytes(b"{")
    q.write_atomic(dest/"1"/"metrics.json", dict(case_id="1",turn=1,text=42))
    q.score_batch(batch,dest,None,"","",resume=True)
    assert calls == []
    monkeypatch.setattr(q,"scored_clip",lambda *args: (b"RIFF-revised",dict(end_basis="verified")))
    q.score_batch(batch,dest,None,"","",resume=True)
    assert calls == ["mos", "mos"]


def test_invalid_or_changed_cache_does_not_suppress_model_call(monkeypatch):
    model = {"model_id":"one"}
    calls = []
    def request(*args, **kwargs):
        calls.append(1)
        return dict(status="scored", score=4)
    monkeypatch.setattr(q,"request_score",request)
    old = q.evaluate("mos", model, {}, {}, b"audio")
    for altered in (dict(old,score=True), dict(old,score=6), dict(old,status="error"), None):
        q.evaluate("mos", model, {}, altered, b"audio")
    q.evaluate("mos", {"model_id":"two"}, {}, old, b"audio")
    assert len(calls) == 6


def test_manual_resume_never_writes_evidence_or_other_batch(tmp_path):
    batch = capture(tmp_path)
    dest = tmp_path/"output"
    for out in (batch, batch/"quality", batch/"quality"/"bad", batch/"1"/"bad"):
        with pytest.raises(ValueError):
            q.score_batch(batch,out,None,"","",resume=True)
    assert not (batch/"quality").exists() and not (batch/"1"/"bad").exists()
    dest.mkdir()
    q.write_atomic(dest/"resume-source.json", {"batch":"another"})
    with pytest.raises(ValueError,match="其他批次"):
        q.score_batch(batch,dest,None,"","",resume=True)
    (batch/"quality").mkdir()
    with q.exclusive(batch/"quality"/"capture.lock"), pytest.raises(RuntimeError):
        q.score_batch(batch,tmp_path/"new-output",None,"","",resume=True)


def test_resume_cli_uses_independent_output_and_rejects_duplicate_turns(tmp_path):
    batch = capture(tmp_path)
    parser = argparse.ArgumentParser()
    q.add_score_arguments(parser)
    args = parser.parse_args([str(batch), "--resume", "--model-config", str(tmp_path/"unconfigured.yaml")])
    assert q.run_score(args) in (0, 1)
    summary = batch/"quality-recovery"/"summary.json"
    assert q.read_json(summary)["processed_played_rounds"] == 2 and not (batch/"quality").exists()
    q.write_atomic(batch/"2"/"voice.json", q.read_json(batch/"1"/"voice.json"))
    assert q.run_score(args) == 2
    assert q.read_json(summary)["state"] == "interrupted"
