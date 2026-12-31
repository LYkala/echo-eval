"""Additional recording evidence stays outside the device transcript and QA history."""
from __future__ import annotations

import hashlib
import json
import math

from echo_eval.judge import dialogue_transcription

ERRORS = ("error", "configuration_error", "unsupported_audio")
COLUMNS = ("多条首播", "多播首段可评", "后续输出前上限(ms)", "纯录音软起音片段可评",
           "本机转写状态", "独立转写正文", "独立内容状态", "独立内容分（百分制）", "独立转写说明")


def multi_output(meta, events):
    pos = meta.get("question_event_index", 0)
    return (type(pos) is int and pos >= 0 and
            sum(isinstance(e, dict) and e.get("event") == "TTS_FIRST_OUTPUT" for e in events[pos:]) > 1)


def _basis(meta, record, text):
    material = [record["question"], meta.get("expected_answer") or "", text]
    return hashlib.sha256(json.dumps(material, ensure_ascii=True).encode()).hexdigest()


def restore(record, meta, old, clip):
    """Report-only may reuse matching text, never start a recognizer or send a request."""
    saved = old.get("transcription")
    if not isinstance(saved, dict) or saved.get("status") != "transcribed":
        return
    try:
        if (record.get("reply") or saved.get("source") != dialogue_transcription.SOURCE
                or not dialogue_transcription.eligible(meta, record)):
            return
        wav, bounds = clip()
        source = dialogue_transcription.boundaries(record)
        if (any(bounds.get(k) != source.get(k) for k in ("start_ms", "end_ms"))
                or hashlib.sha256(wav).hexdigest() != saved.get("clip_sha256")):
            return
        text = dialogue_transcription.normalized_text(saved.get("text"))
        if not text:
            return
        record["transcription"] = dict(saved, text=text, reused=True)
        item = old.get("transcript_content") or {}
        score = item.get("score")
        valid = item.get("status") == "scored" and type(score) in (int, float) and math.isfinite(score) and 0 <= score <= 100
        if ((valid or item.get("error_code") == "outcome_unknown" or item.get("model_skip") is True)
                and item.get("input_sha256") == _basis(meta, record, text)):
            record["transcript_content"] = item
    except MemoryError:
        raise
    except Exception:
        return


def assess(record, meta, wav, recognizer, grade, old, original):
    """Never feed local text into the device columns, ASR ownership, or model history."""
    if record.get("reply") or not record.get("played") or not wav:
        return
    try:
        tx = dialogue_transcription.transcribe(recognizer, wav, meta, record,
                                              previous=(old.get("transcription"), original.get("transcription")))
        record["transcription"] = tx
        if tx["status"] == "transcribed" and grade:
            score_content(record, meta, grade, old, original)
    except MemoryError:
        raise
    except Exception:
        record["transcription"] = dict(status="error", reason="本机转写异常")


def score_content(record, meta, grade, old, original):
    """Grade a saved local transcript without a second recognition pass."""
    tx = record.get("transcription") or {}
    if tx.get("status") != "transcribed" or tx.get("source") != dialogue_transcription.SOURCE:
        return
    try:
        if not record["question"].strip():
            record["transcript_content"] = dict(status="skipped", reason="缺少参考问句，未提交独立内容评分")
            return
        data = dict(question=record["question"], answer=tx["text"], history=[],
                    standalone=True, answer_source="local_transcription")
        if meta.get("expected_answer"):
            data["expected_answer"] = meta["expected_answer"]
        result = grade(data, (old.get("transcript_content"), original.get("transcript_content")))
        record["transcript_content"] = dict(result, input_sha256=_basis(meta, record, tx["text"]))
    except MemoryError:
        raise
    except Exception:
        record["transcript_content"] = dict(status="error", reason="独立内容评分异常")


def summary(played):
    if not any(r.get("multi_output") or "transcription" in r or r.get("segment_mos", {}).get("soft_attack")
               for r in played):
        return None
    tx = [r["transcription"] for r in played if "transcription" in r]
    contents = [r["transcript_content"] for r in played if "transcript_content" in r]
    scores = [item["score"] for item in contents if item["status"] == "scored"]
    return dict(version=1, played=len(played), multi_output=sum(bool(r.get("multi_output")) for r in played),
                first_phrase=sum(bool(r.get("segment_mos", {}).get("first_phrase")) for r in played),
                soft_attack=sum(bool(r.get("segment_mos", {}).get("soft_attack")) for r in played),
                transcribed=sum(item["status"] == "transcribed" for item in tx),
                transcription_errors=sum(item["status"] in ERRORS for item in tx),
                content_scored=len(scores), content_mean=sum(scores)/len(scores) if scores else None,
                content_errors=sum(item["status"] in ERRORS for item in contents))


def cells(record):
    segment = record.get("segment_mos", {})
    tx = record.get("transcription", {})
    item = record.get("transcript_content", {})
    text = tx.get("text", "")
    if text.lstrip().startswith(("=", "+", "-", "@")):
        text = "'" + text
    return ["是" if record.get("multi_output") else "", "是" if segment.get("first_phrase") else "",
            segment.get("safe_end_ms"), "是" if segment.get("soft_attack") else "", tx.get("status"), text,
            item.get("status"), item.get("score"), tx.get("reason")]


def note(record):
    tx = record.get("transcription", {})
    item = record.get("transcript_content", {})
    notes = []
    if tx.get("text"):
        notes.append("本机独立转写（仅供复核） " + tx["text"])
    elif tx.get("reason"):
        notes.append(tx["reason"])
    if item.get("status") == "scored":
        notes.append(f'独立内容分 {item["score"]}/100')
    elif item.get("status") == "skipped" and item.get("reason"):
        notes.append(item["reason"])
    elif item:
        notes.append("独立内容未出分")
    return " · ".join(notes)
