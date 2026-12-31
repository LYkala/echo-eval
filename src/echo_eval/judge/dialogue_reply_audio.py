"""Per-turn microphone evidence. Observation never confirms a device verdict."""
from __future__ import annotations

from collections import Counter
import hashlib

from echo_eval.judge.dialogue_recording import disrupted, reliable_alignment
from echo_eval.judge.voice_first_sound import HOP_MS, quantile


LABELS = {"whole": "整段可用", "review": "候选待复核", "segment": "仅片段",
          "onset": "仅首音", "quiet": "窗内未检出", "uncertain": "归属或边界不明",
          "unavailable": "录音不可用"}
CAPTURE = {"complete": "采集完成", "failed": "采集失败", "truncated": "可能截断", "unknown": "未记录"}
END = {"confirmed": "设备确认播完", "interrupted": "有打断标记", "unknown": "未确认"}


def activity(levels, start_ms, end_ms=None):
    """Find sustained activity with hysteresis on the original 10 ms RMS scale.

    A pause keeps its own interval. Never bridge distinct phrases for scoring.
    Use only pre-onset samples for calibration, never the reply or its final silence.
    """
    first = start_ms // HOP_MS
    stop = len(levels) if end_ms is None else min(len(levels), (end_ms + HOP_MS - 1) // HOP_MS)
    pre = levels[max(0, first - 35):first]
    if len(pre) < 10 or first >= stop:
        return [], 0
    floor = quantile(pre, .2)
    high, low = max(45, floor * 3.2), max(25, floor * 1.9)
    ranges, current = [], []
    active_ms = 0
    for i in range(first, stop + 1):
        if i < stop and levels[i] >= (low if current else high):
            current.append(i)
        elif current and (i == stop or i - current[-1] >= 8):
            if len(current) >= 5:
                ranges.append((max(start_ms, current[0] * HOP_MS),
                               min(end_ms or stop * HOP_MS, (current[-1] + 1) * HOP_MS)))
                active_ms += len(current) * HOP_MS
            current = []
    return ranges, active_ms


def _risk(meta, record):
    owner = meta.get("attribution") or {}
    if meta.get("capture_status") in ("truncated", "failed"):
        return "采集失败或到达录音上限"
    if meta.get("context_reset_at"):
        return "上下文重置，需核对归属"
    if disrupted(meta) or record.get("interrupted_caption"):
        return "打断、重叠或录音边界异常"
    if meta.get("recording_end_reason") in ("no_progress_timeout", "no_audible_reply_timeout"):
        return "等待超时，可能未录全"
    if (meta.get("match_status") == "ambiguous" or owner.get("status") in ("uncertain", "review")
            or owner.get("mixed_finals") or owner.get("reply_reassigned") or owner.get("reply_source_turns")
            or any(o.get("source_turn", meta.get("turn")) != meta.get("turn")
                   for o in owner.get("outputs", []))):
        return "回复归属不清或跨轮"
    return ""


def _interval(result, levels, start, end):
    result.update(start_ms=start, end_ms=end, span_ms=end-start)
    if not levels or end > len(levels) * HOP_MS:
        return
    ranges, active = activity(levels, start, end)
    if ranges:
        result["active_ms"] = min(active, end-start)
        result["intervals"] = [dict(start_ms=a, end_ms=b) for a, b in ranges[:32]]
        result["interval_count"] = len(ranges)
    # Report only consecutive quiet at the end, not the distance to EOF.
    pre = levels[max(0, start//HOP_MS-35):start//HOP_MS]
    if len(pre) >= 10:
        gate = max(25, quantile(pre, .2) * 1.9)
        quiet = 0
        for level in reversed(levels[(end + HOP_MS-1)//HOP_MS:]):
            if level >= gate:
                break
            quiet += HOP_MS
        result["tail_quiet_ms"] = quiet


def observe(meta, record, levels):
    timing = record.get("timing") or {}
    capture = meta.get("capture_status", "unknown")
    if meta.get("audio_import_issue") or meta.get("outcome") == "capture_error":
        capture = "failed"
    interrupted = meta.get("reply_end") == "interrupted" or (
        meta.get("reply_interrupted") and capture not in ("truncated", "failed"))
    end_state = "interrupted" if interrupted else "unknown"
    if (not interrupted and meta.get("playback_end_confirmed") is True
            and meta.get("evidence_source") != "audio_only"):
        end_state = "confirmed"
    info = dict(version=1, source="microphone.wav", capture_status=capture, reply_end=end_state,
                status="uncertain", reason="未找到可独立归属的语音段")
    if capture == "failed" or timing.get("recording_status") == "unavailable":
        return dict(info, status="unavailable", reason="录音或问句证据不可用")
    risk = _risk(meta, record)
    if risk:
        info.update(risk=risk, reason=risk)
    if timing.get("recording_status") == "no_speech" and not risk:
        return dict(info, status="quiet", reason="仅限本轮观察窗内未检出持续语音")
    if timing.get("first_audio_ms") is not None:
        info.update(status="onset", reason=risk or "已定位首音，尾界未核实")
    start = timing.get("acoustic_onset_ms")
    if type(start) is not int or start < 0 or not levels or start >= len(levels)*HOP_MS:
        return info
    info["start_ms"] = start
    if risk or not reliable_alignment(timing) or (meta.get("noise_mix") and not timing.get("pcm_verified")):
        return info
    end = timing.get("acoustic_end_ms")
    if not (type(end) is int and start < end <= len(levels)*HOP_MS):
        # Isolate the first group only for listening. Never replace a missing
        # end by the final loud sample, or concatenate a distant second voice.
        groups, _ = activity(levels, start)
        if not groups or groups[0][0] > start+100:
            return info
        end = groups[0][1]
        for a, b in groups[1:]:
            if a-end > 450:
                break
            end = b
        if end-start < 180 or len(levels)*HOP_MS-end < 450:
            return info
    _interval(info, levels, start, end)
    if info.get("active_ms", 0) >= 150 or timing.get("acoustic_clip_ready"):
        info.update(status="review", reason="声学候选，仅供回听，不推断完整播报")
    return info


def attach(record, bounds, levels, *, wav=None, segment=False, review=False):
    """Attach a validated cut. Downstream consumers share boundaries and digest."""
    start, end = bounds.get("start_ms"), bounds.get("end_ms")
    if type(start) is not int or type(end) is not int or not 0 <= start < end:
        return
    info = record["reply_audio"]
    for key in ("active_ms", "intervals", "interval_count", "tail_quiet_ms"):
        info.pop(key, None)
    _interval(info, levels, start, end)
    if review:
        status, reason = "review", "独立切片仅复核，未提交转写或评分"
    elif segment or bounds.get("interrupted"):
        status, reason = "segment", "只评实际可分离片段"
    else:
        status, reason = "whole", "整段录音可用，设备播完另行核对"
    info.update(status=status, reason=reason, end_basis=bounds.get("end_basis"))
    digest = hashlib.sha256(wav).hexdigest() if wav else bounds.get("clip_sha256")
    if digest:
        info["clip_sha256"] = digest


def aggregate(records):
    counts = Counter(r["reply_audio"]["status"] for r in records if r.get("reply_audio"))
    if counts:
        return dict(version=1, played=len(records), counts=dict(counts))


COLUMNS = ("录音采集", "设备播完证据", "回复录音", "录音起点(ms)", "录音终点(ms)", "录音跨度(ms)",
           "有声时间估计(ms)", "尾静音估计(ms)", "回复录音说明", "回复录音摘要")


def cells(record):
    info = record.get("reply_audio") or {}
    return (CAPTURE.get(info.get("capture_status")), END.get(info.get("reply_end")),
            LABELS.get(info.get("status")), info.get("start_ms"), info.get("end_ms"), info.get("span_ms"),
            info.get("active_ms"), info.get("tail_quiet_ms"), info.get("reason"), info.get("clip_sha256"))
