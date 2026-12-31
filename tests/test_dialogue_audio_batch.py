"""Exercise the real offline scorer with synthetic, clock-free WAV pairs."""
import json
from pathlib import Path

import pytest

from echo_eval.judge import dialogue_quality
from echo_eval.judge.dialogue_audio_batch import main, score_audio_batch
from test_dialogue_acoustic import _capture


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("unexpected model access")
    monkeypatch.setattr(dialogue_quality, "configured", unexpected)
    monkeypatch.setattr(dialogue_quality, "request_score", unexpected)


def _row(root, turn, *, mixed=False, response="speech", case="demo"):
    folder = root / case / f"turn-{turn}"
    folder.mkdir(parents=True)
    captured = _capture(folder, mixed=mixed, response=response)
    row = dict(case_id=case, turn=turn, played=True, interrupted=False, mixed=mixed)
    if mixed:
        row.update(mixed_sha256=captured["noise_mix"]["mixedSha256"].upper(),
                   speech_onset_ms=20, speech_offset_ms=720)
    return row


def _save(root, rows):
    (root / "manifest.json").write_text(json.dumps(rows), encoding="utf-8-sig")


def _result(output, turn, case=1):
    path = output / str(case) / f"turn-{turn}" / "metrics.json"
    return json.loads(path.read_text(encoding="utf-8"))


def test_offline_cli_preserves_inputs_and_reports_only_audio(tmp_path, capsys):
    root, out = tmp_path / "in", tmp_path / "out"
    _save(root, [_row(root, 1), _row(root, 2, mixed=True), _row(root, 1, mixed=True, case="B", response="two")])
    # Ignore any stray device logs, historical measurements and old verdicts.
    dest = root / "demo" / "turn-1"
    (dest / "voice.json").write_text('{"outcome":"reply_output_logged","tts_first_output":true}')
    (dest / "timeline.json").write_text('[{"event":"ASR_FINAL","text":"ignore"}]')
    before = {f: f.read_bytes() for f in root.rglob("*") if f.is_file()}
    main([str(root), str(out)])
    assert "测得首音 3 轮" in capsys.readouterr().out
    assert before == {f: f.read_bytes() for f in root.rglob("*") if f.is_file()}
    assert not list(out.rglob("*.wav"))
    assert (out / "turns.csv").is_file() and (out / "turns.html").is_file()
    summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    assert summary["evidence_source"] == "audio_only" and summary["report_mode"] == "offline"
    assert not summary["audio_import_issues"] and not summary["metric_errors"]
    health = summary["platform_health"]
    assert health["captured"] == health["measured"] == health["audio_only"] == 3
    assert not any(health["models"].values())
    assert summary["recording"]["isolated"] == 2 and summary["segment_mos"]["eligible"] == 1
    plain, mixed, phrase = _result(out, 1), _result(out, 2), _result(out, 1, case=2)
    assert plain["timing"]["first_audio_ms"] == 800
    assert mixed["timing"]["first_audio_ms"] == 1080 and mixed["timing"]["pcm_verified"]
    assert (mixed["mos"]["start_ms"], mixed["mos"]["end_ms"]) == (2120, 2820)
    assert phrase["segment_mos"]["eligible"] and "start_ms" not in phrase["mos"]
    for record in (plain, mixed, phrase):
        assert "qa" not in record and "verdict" not in record and not record["reply"]
        assert record["timing"]["asr_first_ms"] is None
        assert all(record[k]["status"] == "skipped" for k in ("asr", "text", "mos", "segment_mos"))
    with pytest.raises(ValueError, match="全新"):
        score_audio_batch(root, out)


def test_bad_audio_isolated_and_interruption_never_produces_mos_candidate(tmp_path):
    root, out = tmp_path / "in", tmp_path / "out"
    rows = [_row(root, i, mixed=True) for i in range(1, 8)]
    rows[0]["mixed_sha256"] = "a" * 64
    del rows[1]["mixed_sha256"]
    rows[2]["speech_offset_ms"] = 1001
    (root / "demo" / "turn-4" / "microphone.wav").write_bytes(
        b"RIFF\x10\0\0\0WAVEJUNK\xff\xff\xff\x7fjunk")
    (root / "demo" / "turn-5" / "question.wav").unlink()
    rows[5]["interrupted"] = True
    rows[6]["played"] = False
    _save(root, rows)
    summary = score_audio_batch(root, out)
    assert summary["recording"]["played"] == 6 and summary["recording"]["measured"] == 1
    assert not summary["recording"]["isolated"] and not summary["segment_mos"]["eligible"]
    assert [e["turn"] for e in summary["audio_import_issues"]] == [1, 2, 3, 4, 5]
    assert summary["platform_health"]["issues"]["capture"] == 5
    assert summary["platform_health"]["captured"] == 1
    assert "摘要" in summary["audio_import_issues"][0]["reason"]
    for issue in summary["audio_import_issues"]:
        record = _result(out, issue["turn"])
        assert record["timing"]["recording_reason"] == issue["reason"]
        assert not record["platform_health"]["captured"]
    assert _result(out, 6)["timing"]["first_audio_ms"] == 1080
    assert not _result(out, 7)["played"]
    for turn in (1, 2, 3, 4, 5, 7):
        assert _result(out, turn)["timing"]["first_audio_ms"] is None


def test_unplayed_manifest_never_counts_as_passed(tmp_path):
    root, out = tmp_path / "in", tmp_path / "out"
    root.mkdir()
    _save(root, [dict(case_id="q1", turn=1, played=False, mixed=True, interrupted=False)])
    summary = score_audio_batch(root, out)
    assert summary["processed_played_rounds"] == summary["recording"]["measured"] == 0
    assert summary["first_audio_ms_mean"] is None and "verdict" not in _result(out, 1)


@pytest.mark.parametrize("changes", [
    dict(case_id="../x"), dict(case_id="=1+1"), dict(case_id="con"), dict(turn=True),
    dict(played="false"), dict(mixed=None), dict(interrupted=0), dict(mixed_sha256="a" * 64),
    dict(question_path="outside.wav"), dict(outcome="reply_output_logged"),
])
def test_untrusted_or_ambiguous_rows_rejected(tmp_path, changes):
    root, out = tmp_path / "in", tmp_path / "out"
    root.mkdir()
    row = dict(case_id="a", turn=1, played=False, mixed=False, interrupted=False)
    _save(root, [dict(row, **changes)])
    with pytest.raises(ValueError):
        score_audio_batch(root, out)
    assert not out.exists()


def test_duplicate_rows_flags_and_unsafe_paths(tmp_path, monkeypatch):
    root, out = tmp_path / "in", tmp_path / "out"
    row = _row(root, 1)
    for rows in ([row, row], [row, dict(row, case_id="Demo", turn=2)], [{k:v for k,v in row.items() if k != "played"}]):
        _save(root, rows)
        with pytest.raises(ValueError):
            score_audio_batch(root, out)
    (root / "manifest.json").write_text('[{"played":false,"played":true}]')
    with pytest.raises(ValueError, match="字段重复"):
        score_audio_batch(root, out)
    _save(root, [row])
    with pytest.raises(ValueError, match="目录外"):
        score_audio_batch(root, root / "out")
    original = Path.resolve
    monkeypatch.setattr(Path, "resolve", lambda p: tmp_path / "x" if p.name == "microphone.wav" else original(p))
    with pytest.raises(ValueError, match="链接"):
        score_audio_batch(root, out)
    assert not out.exists() and not (root / "out").exists()
