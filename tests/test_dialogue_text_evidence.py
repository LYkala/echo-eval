import csv
import json

import pytest

from echo_eval.judge import dialogue_quality as quality
from echo_eval.judge.dialogue_replay import ArchivedRows
from echo_eval.judge.dialogue_table import METRICS
from echo_eval.judge.dialogue_independent import text_evidence
from test_dialogue_independent import event, row
from test_dialogue_acoustic import _capture


def capture(root, n, **extra):
    directory = root / str(n)
    directory.mkdir()
    meta = dict(row(), case_id=str(n), outcome="reply_unconfirmed", match_status="no_linked_output",
                tts_first_output=False, recording_end_reason="session_finished")
    meta.update(extra)
    quality.write_atomic(directory / "voice.json", meta)
    quality.write_atomic(directory / "timeline.json", [
        event(1, "识别完全错误"), event(1, "答非所问", "TTS_TEXT", "b"),
    ])
    return directory


def test_caption_with_no_playback_is_scored_independently(tmp_path, monkeypatch):
    capture(tmp_path, 1)
    capture(tmp_path, 2, context_reset_at=1)
    capture(tmp_path, 3, planned_interruption=True)
    capture(tmp_path, 4, reply_interrupted=True)
    capture(tmp_path, 5, attribution={"status": "uncertain"})
    capture(tmp_path, 6, attribution={"reply_source_turns": [2]})
    capture(tmp_path, 7, match_status="ambiguous")
    calls = []
    monkeypatch.setattr(quality, "configured", lambda *_: {})
    monkeypatch.setattr(quality, "score_session", lambda *_: quality.missing("offline"))

    def grade(kind, model, data, old, audio=None):
        assert kind == "text" and audio is None
        calls.append(data)
        return dict(status="scored", score=0)

    monkeypatch.setattr(quality, "evaluate", grade)
    out = tmp_path / "quality"
    summary = quality.score_batch(tmp_path, out, None, "", "")
    assert len(calls) == 2 and calls[0]["answer"] == "答非所问"
    assert calls[1]["standalone"] and calls[1]["history"] == []
    assert summary["independent"]["text"] == dict(eligible=2, scored=2, inferred=2, without_output=2, standalone=1)
    assert summary["text_mean"] == 0 and not summary["first_audio_ms_count"]
    assert summary["interaction"]["success"] == summary["qa"]["success"] == 0
    assert summary["coverage"]["mos"]["scored"] == 0
    with (out / "turns.csv").open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert rows[0]["文本可评"] == "是" and rows[1]["文本评估范围"] == "重建后单轮"
    assert rows[1]["设备交互"] == "待确认" and rows[2]["文本可评"] == "否"
    assert "无本轮首播证据" in (out / "turns.html").read_text(encoding="utf8")


def test_unsafe_late_revision_does_not_restore_old_caption(tmp_path):
    d = capture(tmp_path, 1)
    events = quality.read_json(d / "timeline.json")
    events.append(dict(events[-1], suppressed=True, text="不应计入"))
    quality.write_atomic(d / "timeline.json", events)
    result = quality.score_batch(tmp_path, tmp_path / "quality", None, "", "", replay_mode="offline")
    assert result["independent"]["text"]["eligible"] == 0


def test_reset_grades_three_dimensions_and_allows_insufficient_context(monkeypatch):
    responses = iter([dict(reason="只看单轮", task_completion=3, correctness=4, relevance=5),
                      dict(insufficient_context=True)])
    monkeypatch.setattr(quality, "chat_vision", lambda *a, **kw: json.dumps(next(responses)))
    payload = dict(question="如何操作", answer="先打开应用", history=[], standalone=True)
    graded = quality.request_score({}, "text", payload)
    assert graded["score"] == 80 and "contextual_coherence" not in graded["dimensions"]
    assert quality.request_score({}, "text", payload)["status"] == "skipped"


def test_offline_eligibility_is_not_a_model_score_or_confirmed_playback(tmp_path):
    d = capture(tmp_path, 1, context_reset_at=1)
    meta = quality.read_json(d / "voice.json")
    audio = _capture(d, response="none", silence=3500, mixed=False)
    meta.update({k: v for k, v in audio.items() if k.startswith("speech_")})
    quality.write_atomic(d / "voice.json", meta)
    result = quality.score_batch(tmp_path, tmp_path / "quality", None, "", "", replay_mode="offline")
    stats = result["independent"]
    assert stats["text"]["eligible"] == stats["text"]["standalone"] == 1
    assert stats["text"]["scored"] == 0
    assert stats["recording"]["no_speech"] == 1
    assert result["qa"]["success"] == result["first_audio_ms_count"] == 0


@pytest.mark.parametrize("changes", [
    {"played": False}, {"interrupted_caption": "残句"}, {"reply_basis": "推定·末次非终稿字幕"},
    {"reply": "  "}, {"question": ""},
])
def test_incomplete_text_kept_out_of_content_scores(changes):
    record = dict(played=True, question="天气", reply="晴", qa={"status": "失败"})
    record.update(changes)
    assert not text_evidence(dict(match_status="matched"), record, [])["eligible"]


def test_archived_text_only_counts_when_eligible_and_scope_matches(tmp_path):
    cache = ArchivedRows(tmp_path)
    old = {"参考问句": "问", "已归属回复原文": "答", METRICS[2]: "80"}
    cache.tables = [{("1", 1): old}]
    record = dict(played=True, case_id="1", turn=1, question="问", reply="答")
    record["text_evidence"] = dict(eligible=True, standalone=True)
    assert not cache.for_turn(record)
    old["文本评估范围"] = "重建后单轮"
    assert cache.for_turn(record)["text"]["score"] == 80
    record["text_evidence"]["standalone"] = False
    assert not cache.for_turn(record)
    record["text_evidence"].update(eligible=False, standalone=True)
    assert not cache.for_turn(record) and cache.reused == 1


def test_text_evidence_error_does_not_block_other_metrics(tmp_path, monkeypatch):
    capture(tmp_path, 1)
    capture(tmp_path, 2)
    def broken_once(meta, record, events):
        if record["case_id"] == "1":
            raise ValueError("private details")
        return text_evidence(meta, record, events)
    monkeypatch.setattr(quality, "text_evidence", broken_once)
    out = tmp_path / "quality"
    result = quality.score_batch(tmp_path, out, None, "", "", replay_mode="offline")
    assert result["metric_errors"] == {"text": 1}
    assert result["independent"]["text"]["eligible"] == 1
    assert result["processed_played_rounds"] == 2
    assert "private details" not in (out / "turns.csv").read_text(encoding="utf-8-sig")
