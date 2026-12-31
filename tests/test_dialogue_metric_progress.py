"""Synthetic per-item accounting, independent of hardware and model providers."""
from copy import deepcopy
import json

import pytest

from echo_eval.judge.dialogue_metric_progress import aggregate


def row(**fields):
    return {"case_id": "a", "played": True, "question": "question", **fields}


def counts(*records):
    before = deepcopy(records)
    result = aggregate(records)
    assert records == before
    assert result["version"] == 1
    assert result["played"] == sum(r["played"] for r in records)
    metrics = result["metrics"]
    assert set(metrics) == {"asr", "first_audio_ms", "text", "mos", "segment_mos",
                            "transcription", "transcript_content", "e2e_mos"}
    for key, item in metrics.items():
        if key != "e2e_mos":
            assert item["total"] == result["played"]
        assert sum(item[s] for s in ("scored", "failed", "disabled", "pending", "skipped")) == item["total"]
        assert sum(item["reasons"].values()) == item["total"] - item["scored"]
        assert item["zero"] <= item["scored"] <= item["eligible"] <= item["total"]
        assert item["reused"] <= item["scored"]
        assert item["submitted"] <= item["eligible"]
    return metrics


def test_legacy_or_no_played_turns_do_not_invent_a_denominator():
    assert aggregate([]) is None
    assert aggregate([row(played=False)]) is None
    assert aggregate([row(), {"turn": 2}]) is None


def test_zeroes_are_results_and_never_promote_qa_or_device_transcripts():
    metrics = counts(row(qa={"status": "失败"}, timing={"first_audio_ms": 0},
                         asr={"status": "scored", "accuracy": 0},
                         text={"status": "skipped"}, transcription={"status": "transcribed", "text": "ok"},
                         transcript_content={"status": "scored", "score": 0, "attempts": 3},
                         mos={"status": "error", "attempts": 2}))
    for key in ("asr", "first_audio_ms", "transcript_content"):
        assert metrics[key]["scored"] == metrics[key]["zero"] == 1
    assert metrics["transcript_content"]["submitted"] == 1
    assert metrics["text"]["scored"] == 0
    assert metrics["transcription"]["scored"] == 1
    assert metrics["mos"]["failed"] == metrics["mos"]["submitted"] == 1
    assert all(metrics[key]["submitted"] == 0 for key in ("asr", "first_audio_ms", "transcription"))


def test_cached_and_archived_results_do_not_repeat_historical_attempts():
    old = dict(status="scored", score=4, attempts=3)
    metrics = counts(row(metric_reused=["text", "mos"], text=dict(old, score=0), mos=old,
                         e2e_mos=dict(old, reused=True), metric_options={"mos": False}),
                     row(case_id="b", segment_mos=dict(old, reused_from_report=True),
                         transcription=dict(status="transcribed", text="reply", reused=True),
                         transcript_content=dict(old, reused=True)))
    for key in ("text", "mos", "e2e_mos", "segment_mos", "transcription", "transcript_content"):
        assert metrics[key]["reused"] == metrics[key]["scored"] == 1
        assert metrics[key]["submitted"] == 0
    assert metrics["text"]["zero"] == 1


def test_input_eligibility_and_operator_switches_are_independent():
    options = dict(mos=False, text=False, transcription=False, transcript_content=False)
    metrics = counts(row(metric_options=options, text_evidence={"eligible": True},
                         reply_audio={"status": "whole"}, mos_eligible=True, transcription_eligible=True),
                     row(metric_options=options, reply_audio={"status": "whole"}, mos_eligible=False),
                     row(metric_options=options, reply_audio={"status": "review"}),
                     row(metric_options=options, segment_mos={"status": "skipped", "eligible": True}))
    for key in ("text", "mos", "transcription", "segment_mos"):
        assert metrics[key]["eligible"] == 1
        assert metrics[key]["reasons"] == {"disabled": 4}
        assert metrics[key]["disabled"] == 4
        assert metrics[key]["failed"] == metrics[key]["submitted"] == 0


def test_e2e_counts_sessions_even_when_the_first_row_is_unplayed():
    metrics = counts(row(played=False, e2e_mos=dict(status="scored", score=3.5, attempts=1)),
                     row(turn=2), row(turn=3), row(case_id="b", e2e_mos=dict(status="skipped"),
                     metric_options={"mos": True, "e2e_mos": False}),
                     row(case_id="c", played=False, e2e_mos=dict(status="error")))
    assert metrics["e2e_mos"]["total"] == 2
    assert metrics["e2e_mos"]["disabled"] == 1
    assert metrics["e2e_mos"]["scored"] == metrics["e2e_mos"]["submitted"] == 1
    assert metrics["e2e_mos"]["failed"] == 0


def test_reasons_are_controlled_and_unknown_receipt_is_not_a_new_request():
    secret = "sensitive request and credentials"
    metrics = counts(row(question=secret, text=dict(status="error", error_code="outcome_unknown", attempts=2),
                         transcription=dict(status="configuration_error", reason=secret),
                         mos=dict(status="unsupported_audio", reason=secret), asr=dict(status=secret)),
                     row(text=dict(status="pending"), mos=dict(status="error", error_code=secret),
                         transcription=dict(status="transcribed", text=secret),
                         transcript_content=dict(status="skipped", attempts=1)))
    assert secret not in json.dumps(metrics)
    assert metrics["text"]["reasons"] == {"pending": 1, "outcome_unknown": 1}
    assert metrics["text"]["failed"] == metrics["text"]["pending"] == 1
    assert metrics["text"]["submitted"] == 0
    assert metrics["mos"]["reasons"] == {"unsupported_audio": 1, "error": 1}
    assert metrics["transcription"]["reasons"] == {"configuration_error": 1}
    assert metrics["transcript_content"]["skipped"] == 2
    assert metrics["transcript_content"]["submitted"] == 1


@pytest.mark.parametrize("score", [True, None, "", float("nan"), float("inf"), -1, 101])
def test_reject_malformed_scores_without_affecting_other_sources(score):
    metrics = counts(row(asr=dict(status="scored", accuracy=-0.2),
                         text=dict(status="scored", score=score), timing={"first_audio_ms": 82}))
    assert metrics["text"]["reasons"] == {"invalid_result": 1}
    assert metrics["asr"]["scored"] == metrics["first_audio_ms"]["scored"] == 1


def test_partial_evidence_never_creates_a_grade():
    metrics = counts(row(timing={"recording_status": "no_speech"}, transcription=dict(status="transcribed", text=" ")),
                     row(timing={"first_audio_ms": 45}, reply="device", mos=dict(status="scored", score=0)),
                     row(question="", transcription=dict(status="transcribed", text="answer"),
                         reply_audio={"status": "whole"}))
    assert metrics["first_audio_ms"]["reasons"]["no_speech"] == 1
    assert metrics["mos"]["reasons"]["invalid_result"] == 1
    assert metrics["segment_mos"]["reasons"]["whole_reply"] == 1
    assert metrics["transcription"]["reasons"] == {"existing_reply": 1, "invalid_result": 1}
    assert metrics["transcript_content"]["reasons"] == {"missing_question": 1, "missing_transcription": 2}
