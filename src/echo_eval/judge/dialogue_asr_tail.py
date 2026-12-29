"""Measure the latest ASR final in this question, independently of TTS."""
from math import isfinite

from echo_eval.judge.dialogue_links import device_ms, scope
from echo_eval.runner.dialogue_text import joined_parts, text_events

COLUMNS = ("ASR 尾字时延原值(ms)", "ASR 尾字判定", "ASR 尾字说明", "终稿修订号", "录音时钟误差上限(ms)")


def latest_final(rows):
    """Choose the last revision before checking completeness. Never fall back to stale text."""
    if any(type(e.get(key)) not in (int, str, type(None)) for e in rows for key in
           ("request_id", "generation", "session_id", "run", "turn", "utterance", "revision", "text_id")):
        return None, "终稿标识格式异常"
    rows = text_events(rows)
    if not rows:
        return None, "未见本轮终稿"
    if len({(scope(e), e.get("turn"), e.get("utterance")) for e in rows}) != 1:
        return None, "终稿包含多个发言或会话"
    if any(e.get("revision") is not None for e in rows):
        if any(type(e.get("record_seq")) is not int or e.get("text_id") in (None, "")
               or e.get("utterance") in (None, "") for e in rows):
            return None, "终稿缺少日志序号或文本标识"
        rows = sorted(rows, key=lambda e: e["record_seq"])
        revisions = [str(e.get("revision")) for e in rows]
        if not all(n.isascii() and n.isdecimal() and len(n) <= 12 for n in revisions):
            return None, "终稿修订号不完整"
        numbers = list(map(int, revisions))
        for i, (a, b) in enumerate(zip(rows, rows[1:])):
            if a["record_seq"] == b["record_seq"] and a != b:
                return None, "同序号终稿内容冲突"
            before, after = device_ms(a), device_ms(b)
            if numbers[i] > numbers[i+1] or (before is not None and after is not None and before > after):
                return None, "终稿修订次序或时钟冲突"
        rows = [e for e, n in zip(rows, numbers) if n == numbers[-1]]
    elif len(rows) > 1:
        return None, "多条终稿缺少修订号"
    if len({e.get("text_id") for e in rows}) != 1 or any(
            e.get("complete") is not True or any(e.get(k) for k in
            ("gap", "suppressed", "interrupted", "capture_source", "afterAudioClosed")) for e in rows):
        return None, "最新终稿有冲突或不完整"
    if not (joined_parts(rows) or "").strip():
        return None, "最新终稿缺少完整正文"
    stamps = [device_ms(e) for e in rows]
    if None in stamps:
        return None, "终稿时钟不可用"
    # A multipart final becomes available only once the last distinct part has arrived.
    times = {}
    for e, stamp in zip(rows, stamps):
        part = e.get("part", 1)
        times[part] = min(times.get(part, stamp), stamp)
    return (max(times.values()), rows[0].get("revision")), ""


def measure(meta, events, timing):
    # This optional metric must never change the outcome of a capture or block legacy scoring.
    try:
        return _measure(meta, events, timing)
    except (TypeError, ValueError, KeyError, AttributeError, OverflowError, IndexError):
        return dict(status="缺证据", reason="尾字时延所需的日志字段异常")


def _measure(meta, events, timing):
    def missing(reason):
        return dict(status="缺证据", reason=reason)

    owner = meta.get("attribution") or {}
    turns = owner.get("asr_turns") or []
    if meta.get("question_playback_completed") is not True:
        return missing("问句未完整播放")
    if (owner.get("status") != "window" or owner.get("mixed_finals") or meta.get("asr_ownership")
            or not isinstance(turns, list) or len(turns) != 1 or not turns[0]
            or meta.get("asr_turn") not in (None, turns[0])):
        return missing("缺少唯一的本轮识别发言")
    turn = turns[0]
    index = meta.get("question_event_index")
    start = meta.get("question_device_start_ms")
    wake = meta.get("wake_event") or {}
    if type(index) is not int or not 0 <= index <= len(events) or type(start) is not int:
        return missing("缺少问句采集边界")
    rows = [e for e in events[index:] if e.get("event") == "ASR_FINAL" and e.get("turn") == turn]
    linked = [o.get("session_id") for o in owner.get("outputs") or []
              if o.get("asr_turn") == turn and o.get("session_id") is not None]
    if any(None in scope(e) or "" in scope(e) or any(wake.get(k) != e[k] for k in ("request_id", "generation", "run"))
           or any(session != e.get("session_id") for session in linked)
           or wake.get("session_id") not in (None, e.get("session_id")) for e in rows):
        return missing("终稿与本轮请求不一致")
    final, reason = latest_final(rows)
    if not final:
        return missing(reason)
    stamp, revision = final
    tail = timing.get("question_tail_ms")
    alignment = timing.get("alignment")
    # Waveform peaks and normalized spectral similarity have different scales
    # from the old envelope match. Only use a verified pair of measurements.
    verified = timing.get("pcm_verified") is True and all(
        type(v) in (int, float) and 0 < v <= 1
        for v in (timing.get("pcm_alignment"), timing.get("spectral_alignment")))
    bounds = meta.get("mic_start_device_bounds_ms")
    if (type(tail) not in (int, float) or not isfinite(tail) or tail <= 0
            or (not verified and alignment is not None
                and (type(alignment) not in (int, float) or not .58 <= alignment <= 1))):
        return missing("录音未能定位问句尾音")
    if (not isinstance(bounds, list) or len(bounds) != 2
            or not all(type(x) in (int, float) and isfinite(x) for x in bounds)
            or not 0 <= bounds[1] - bounds[0] <= 1000):
        return missing("录音与设备时钟无法对齐")
    if stamp < start or bounds[0] + tail < start:
        return missing("终稿或尾音早于问句放音")
    delta = stamp - sum(bounds)/2 - tail
    error = (bounds[1] - bounds[0])/2
    data = dict(raw_ms=delta, revision=revision, clock_error_ms=error)
    if delta + error < 0:
        return dict(data, status="提前终稿", reason="终稿早于问句尾音，不计入等待时延")
    if delta - error < 0:
        return dict(data, status="时钟边界", reason="时钟误差范围跨过尾音，不计入等待时延")
    return dict(data, status="有效", reason="")


def aggregate(records, percentile):
    samples = [r["asr_tail"] for r in records if r["played"]]
    values = sorted(s["raw_ms"] for s in samples if s["status"] == "有效")
    return dict(count=len(values), mean=sum(values)/len(values) if values else None,
                p50=percentile(values, .5), p90=percentile(values, .9),
                early=sum(s["status"] == "提前终稿" for s in samples),
                boundary=sum(s["status"] == "时钟边界" for s in samples),
                missing=sum(s["status"] == "缺证据" for s in samples))


def cells(record):
    tail = record["asr_tail"]
    return [tail.get("raw_ms"), tail["status"], tail["reason"], tail.get("revision"), tail.get("clock_error_ms")]
