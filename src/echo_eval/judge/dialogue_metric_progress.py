"""Independent, report-only counters. Never expose submitted data or error strings."""
from __future__ import annotations

import math


TURN_METRICS = ("asr", "first_audio_ms", "text", "mos", "segment_mos", "transcription", "transcript_content")
MODELS = ("text", "mos", "segment_mos", "transcript_content", "e2e_mos")
ERRORS = ("error", "unsupported_audio", "configuration_error")
VALUE_FIELDS = {"asr": "accuracy", "first_audio_ms": "first_audio_ms"}


def _fields(value):
    return value if isinstance(value, dict) else {}


def _nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def _transcribed(item):
    return item.get("status") == "transcribed" and _nonempty(item.get("text"))


def _valid_number(key, value):
    if type(value) not in (int, float) or (type(value) is float and not math.isfinite(value)):
        return False
    if key == "asr":
        # Accuracy is 1 - edit distance / reference size. Insertions can make it negative.
        return value <= 1
    if key == "first_audio_ms":
        return value >= 0
    if key in ("text", "transcript_content"):
        return 0 <= value <= 100
    return 1 <= value <= 5


def _eligible(row, key, item):
    """Input readiness is independent of whether the operator enabled a model."""
    if key == "text":
        return _fields(row.get("text_evidence")).get("eligible") is True
    if key == "mos":
        audio = _fields(row.get("reply_audio"))
        if audio.get("status") == "review":
            return False
        return row.get("mos_eligible", audio.get("status") == "whole") is True
    if key == "transcription":
        return row.get("transcription_eligible") is True
    if key == "transcript_content":
        return _transcribed(_fields(row.get("transcription"))) and _nonempty(row.get("question"))
    return item.get("eligible") is True


def _skip_reason(row, key, eligible):
    if key == "transcription":
        if row.get("reply"):
            return "existing_reply"
        if eligible and _fields(row.get("transcription")).get("status") == "skipped":
            return "missing_transcription"
    if key == "transcript_content" and not _transcribed(_fields(row.get("transcription"))):
        return "missing_transcription"
    if key in ("text", "transcript_content", "asr") and not _nonempty(row.get("question")):
        return "missing_question"
    if key == "segment_mos" and _eligible(row, "mos", {}):
        return "whole_reply"
    if key in ("first_audio_ms", "mos", "segment_mos", "transcription"):
        if _fields(row.get("timing")).get("recording_status") == "no_speech":
            return "no_speech"
    return "not_requested" if eligible else "missing_evidence"


def _count(counts, row, key):
    item = _fields(row.get("timing" if key == "first_audio_ms" else key))
    options = _fields(row.get("metric_options"))
    enabled = options.get(key, options.get("mos") if key in ("segment_mos", "e2e_mos") else None)
    status = item.get("status")
    value = item.get(VALUE_FIELDS.get(key, "score"))
    if key == "first_audio_ms" and value is not None:
        status = "scored"
    cached = row.get("metric_reused")
    reused = (item.get("reused") is True or item.get("reused_from_report") is True
              or (isinstance(cached, (tuple, list)) and key in cached))
    unknown = key in MODELS and item.get("error_code") == "outcome_unknown"
    attempts = item.get("attempts")
    # Retries are a single submitted item. A saved score can retain old attempts.
    submitted = (key in MODELS and not reused and (not unknown or item.get("request_sent") is True)
                 and type(attempts) is int and attempts > 0)
    counts["total"] += 1
    counts["submitted"] += int(submitted)
    eligible = (submitted or unknown or status in ("configuration_error", "unsupported_audio")
                or _eligible(row, key, item))
    if not unknown and status == ("transcribed" if key == "transcription" else "scored"):
        valid = _transcribed(item) if key == "transcription" else _valid_number(key, value)
        if valid:
            counts["eligible"] += 1
            counts["scored"] += 1
            counts["zero"] += int(key != "transcription" and value == 0)
            counts["reused"] += int(reused)
            return
        state, reason = "failed", "invalid_result"
    elif unknown or status in ERRORS:
        state, reason = "failed", "outcome_unknown" if unknown else status
    elif status == "pending":
        state = reason = "pending"
    elif status == "disabled" or (enabled is False and not submitted):
        state = reason = "disabled"
    else:
        state = "skipped"
        reason = "missing_evidence" if submitted else _skip_reason(row, key, eligible)
    counts["eligible"] += int(eligible)
    counts[state] += 1
    counts["reasons"][reason] = counts["reasons"].get(reason, 0) + 1


def aggregate(records) -> dict | None:
    """Count each played turn once per metric and each available session once.

    scored + failed + pending + disabled + skipped = total. Zero and reused are
    subsets of scored. Eligible and submitted are separate evidence counters.
    """
    if any(not isinstance(row, dict) or type(row.get("played")) is not bool for row in records):
        return None  # Historical reports without a playback decision have no denominator.
    played = [row for row in records if row["played"]]
    if not played:
        return None
    metrics = {key: dict(total=0, eligible=0, submitted=0, scored=0, zero=0, failed=0, skipped=0,
                         reused=0, pending=0, disabled=0, reasons={})
               for key in (*TURN_METRICS, "e2e_mos")}
    for row in played:
        for key in TURN_METRICS:
            _count(metrics[key], row, key)
    # The session result lives on the first row even when that turn was unplayed.
    cases = {str(row["case_id"]) for row in played if row.get("case_id") is not None}
    for row in records:
        if "e2e_mos" in row and (row["played"] or str(row.get("case_id")) in cases):
            _count(metrics["e2e_mos"], row, "e2e_mos")
    return dict(version=1, played=len(played), metrics=metrics)
