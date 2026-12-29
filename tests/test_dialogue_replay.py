"""Replaying cloud attempts must never touch the device or the old report."""
import csv
import hashlib
from zipfile import ZipFile

import pytest

from echo_eval.judge import dialogue_quality as quality
from echo_eval.judge import dialogue_replay as replay
from echo_eval.judge.dialogue_table import METRICS
from test_dialogue_independent import row, event, audio


def attempt_dir(tmp, count=1, mixed=False):
    job = tmp/"job_test"
    attempt = job/"attempts"/"1"
    root = attempt/"cases"/hashlib.sha256(b"145").hexdigest()[:24]
    (attempt/"batch"/"quality").mkdir(parents=True)
    quality.write_atomic(attempt/"batch"/"summary.json", dict(
        results=[dict(case_id="145", run_dir="../../wrong")], planned_rounds=count, played_rounds=count))
    rows = []
    manifest = "id,turn,expected_text,audio_path\n"
    with ZipFile(job/"dataset.zip", "w") as archive:
        for n in range(1, count+1):
            d = root/f"turn-{n}" if count > 1 else root
            (d/"steps").mkdir(parents=True)
            audio(d/"steps")
            meta = dict(row(n), outcome="reply_output_logged", match_status="matched", tts_first_output=True,
                        playback_end_confirmed=True, recording_end_reason="session_finished", asr_turn="u")
            q = d/"steps"/"question.wav"
            if mixed:
                meta["noise_mix"] = dict(mixedSha256="a"*64, assetName="噪声", measuredSnrDb=10, gainDb=0)
            archive.write(q, f"audio/{n}.wav")
            q.unlink()
            manifest += f"145,{n},{meta['expected_text']},{n}.wav\n"
            quality.write_atomic(d/"voice.json", meta)
            quality.write_atomic(d/"timeline.json", [event(n, "错字")])
            rows.append(meta)
        archive.writestr("cases.csv", manifest)
    if count > 1:
        quality.write_atomic(root/"voice.json", dict(case_id="145", rounds=rows))
    return attempt, root


def table(directory, *, score="0", reply="答", duplicate=False):
    with (directory/"turns.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["用例 ID","轮次","参考问句","已归属回复原文",*METRICS[2:5]])
        for _ in range(2 if duplicate else 1):
            writer.writerow(["145",1,row()["expected_text"],reply,score,4.5,3.5])


@pytest.fixture(autouse=True)
def local_models(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("unexpected model request")
    monkeypatch.setattr(quality, "configured", unexpected)
    monkeypatch.setattr(quality, "request_score", unexpected)


def test_offline_restores_questions_and_preserves_evidence(tmp_path):
    attempt, case = attempt_dir(tmp_path, 2)
    (case/"turn-2"/"voice.json").unlink()
    (case/"turn-2"/"steps"/"microphone.wav").unlink()
    (case/"turn-2"/"timeline.json").unlink()
    old = {p:p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    out = tmp_path/"result"
    result = replay.replay(attempt, out, "offline")
    assert result["processed_played_rounds"] == 2 and result["state"] == "completed"
    assert result["replay"] == dict(mode="offline",reused=0,model_errors=0,recordings=1,
                                    uploaded_questions=0,dataset_questions=2,invalid_mixes=0)
    assert all((out/f).is_file() for f in ("summary.json","turns.csv","turns.html","ASR待复核.csv"))
    assert "离线复算，未调用模型" in (out/"turns.html").read_text(encoding="utf-8")
    detail = result["recording"]
    assert detail["measured"] + sum(detail["missing"].values()) == detail["played"] == 2
    assert not list(out.rglob("*.wav")) and not list(tmp_path.glob("evidence-*"))
    assert all(p.read_bytes() == value for p,value in old.items())
    with pytest.raises(ValueError, match="已存在"):
        replay.replay(attempt, out, "offline")


def test_never_substitute_clean_question_for_mix(tmp_path):
    attempt, case = attempt_dir(tmp_path, mixed=True)
    (tmp_path/"batch").mkdir()
    stats = replay.stage(attempt, tmp_path/"batch")
    assert not stats["dataset_questions"]
    (case/"steps"/"question.wav").write_bytes(b"wrong")
    (tmp_path/"batch2").mkdir()
    stats = replay.stage(attempt, tmp_path/"batch2")
    assert stats["invalid_mixes"] == 1 and not list((tmp_path/"batch2").rglob("question.wav"))


def test_broken_optional_package_does_not_lose_other_metrics(tmp_path):
    attempt, case = attempt_dir(tmp_path)
    (attempt.parent.parent/"dataset.zip").write_bytes(b"corrupt")
    result = replay.replay(attempt, tmp_path/"report", "offline")
    assert result["state"] == "completed"
    assert result["replay"]["invalid_dataset"] and not result["replay"]["dataset_questions"]
    assert result["processed_played_rounds"] == 1 and not result["first_audio_ms_count"]


def test_missing_reuses_valid_zero_and_session_full_recomputes(tmp_path, monkeypatch):
    attempt, case = attempt_dir(tmp_path)
    table(attempt/"batch"/"quality")
    monkeypatch.setattr(quality, "configured", lambda *args: {"model_id":"stub"})
    monkeypatch.setattr(quality, "final_reply", lambda *args: "答")
    monkeypatch.setattr(quality, "scored_clip", lambda *args: (b"audio",dict(end_basis="valid")))
    monkeypatch.setattr(quality.dialogue_qa, "playback_confirmed", lambda *args: True)
    out = tmp_path/"missing"
    result = replay.replay(attempt, out, "missing")
    assert result["replay"]["reused"] == 3
    assert result["text_mean"] == 0 and result["mos_mean"] == 3.5 and result["e2e_mos_mean"] == 4.5
    assert "沿用历史评分" in (out/"turns.csv").read_text(encoding="utf-8-sig")
    calls = []
    def score(kind, *args):
        calls.append(kind)
        return dict(status="scored",score=70 if kind=="text" else 4, reason="test")
    monkeypatch.setattr(quality,"evaluate",score)
    monkeypatch.setattr(quality.session_mos,"session_audio",lambda *args: (
        b"audio",dict(actual_rounds=1,estimated_gaps_ms=[],early_end=False)))
    monkeypatch.setattr(quality.session_mos,"transport_audio",lambda *args:(b"audio","wav"))
    output = attempt/"replays"/"one"/"report"
    output.parent.mkdir(parents=True)
    assert replay.replay(attempt,output,"full")["replay"]["reused"] == 0
    assert calls == ["text","mos","e2e_mos"]
    assert not list(output.rglob("*.wav"))
    calls.clear()
    again = replay.replay(attempt,tmp_path/"again","missing")
    assert not calls and again["text_mean"] == 70 and again["replay"]["reused"] == 3


def test_reuse_rejects_conflicting_or_ambiguous_history(tmp_path):
    attempt, case = attempt_dir(tmp_path)
    directory = attempt/"batch"/"quality"
    record = dict(case_id="145", turn=1, played=True, question=row()["expected_text"], reply="答")
    table(directory, score="NaN")
    cache = replay.ArchivedRows(attempt)
    assert list(cache.for_turn(record)) == ["mos"]
    assert not cache.for_turn(dict(record, reply="另一个回复"))
    assert not cache.for_turn(dict(record, question="另一轮"))
    assert not cache.for_turn(dict(record, noise_mix=dict(mixedSha256="other")))
    assert not cache.for_session([record, dict(record, turn=2)])
    table(directory, duplicate=True)
    assert not replay.ArchivedRows(attempt).for_turn(record)


def test_credential_errors_sanitized_and_other_metrics_continue(tmp_path,monkeypatch):
    attempt, case = attempt_dir(tmp_path)
    monkeypatch.setattr(quality,"configured",lambda *args: {"model_id":"stub"})
    monkeypatch.setattr(quality,"final_reply",lambda *args:"答")
    def failure(*args):
        raise RuntimeError("secret-mock")
    monkeypatch.setattr(quality,"evaluate",failure)
    out=tmp_path/"failed"
    assert replay.main([str(attempt),"--output",str(out),"--mode","missing"]) == 0
    summary=quality.read_json(out/"summary.json")
    assert summary["state"] == "completed" and summary["replay"]["model_errors"] >= 1
    assert "secret-mock" not in (out/"turns.csv").read_text(encoding="utf-8-sig")


@pytest.mark.parametrize("issue",["duplicate","mismatch","played","in_progress","turn"])
def test_validate_before_scoring(tmp_path,issue):
    attempt, root = attempt_dir(tmp_path,2)
    path=attempt/"batch"/"summary.json"
    manifest=quality.read_json(path)
    if issue == "duplicate":
        manifest["results"] *= 2
    elif issue == "played":
        manifest["played_rounds"] = 1
    else:
        path = root/"turn-1"/"voice.json"
        manifest=quality.read_json(path)
        if issue == "mismatch":
            manifest["case_id"] = "99"
        elif issue == "in_progress":
            manifest["outcome"] = issue
        else:
            manifest["turn"] = 2
    quality.write_atomic(path,manifest)
    assert replay.main([str(attempt),"--output",str(tmp_path/"new")]) == 2
    assert not (tmp_path/"new").exists() and not list(tmp_path.glob("evidence-*"))


def test_cannot_write_to_capture_or_follow_links(tmp_path):
    attempt, root = attempt_dir(tmp_path)
    with pytest.raises(ValueError, match="原始"):
        replay.replay(attempt, root/"new", "offline")
    link=root/"steps"/"question.wav"
    try:
        link.symlink_to(root/"voice.json")
    except OSError:
        pytest.skip("symlink unavailable")
    with pytest.raises(ValueError,match="链接"):
        replay.replay(attempt,tmp_path/"out","offline")
