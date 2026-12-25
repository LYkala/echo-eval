"""Window-level observations, deliberately independent of formal scoring and playback control."""
from math import isfinite
import os

from echo_eval.runner.dialogue_text import compact, text_events
from echo_eval.runner.voice_clock import device_event_ms


COLUMNS = ("ASR日志状态", "窗口用户发言数", "疑似拆句", "关联首播的发言数",
           "窗口首次输出相对预计尾字(ms)", "明确关联输出相对预计尾字(ms)", "疑似提前播报")
MISSING = "仅有ASR摘要，缺少原文"
PARTIAL = "部分终稿仅有摘要"
TIMING_SETUP_ENV = "ECHO_EVAL_TIMING_SETUP_RESULT"
WARNING = "有 ASR 终稿摘要但缺少完整原文，暂时无法计算字准率。请核对 AISF_VOICE_TIMING 调试输出和 ASR 文件。"


def tail_ms(meta):
    start = meta.get("question_device_start_ms")
    try:
        offset = float(meta.get("speech_offset_ms"))
    except (TypeError, ValueError, OverflowError):
        return None
    if type(start) is int and isfinite(offset) and offset > 0:
        return start + round(offset)
    return None


def observe(meta, events):
    """Count distinct user turns, never the number of partials, revisions or output epochs."""
    wake = meta.get("wake_event") or {}
    start = meta.get("question_device_start_ms")
    tail = tail_ms(meta)
    finals = {}
    outputs = []
    for e in text_events(events):
        if e.get("event") not in ("ASR_FINAL", "TTS_FIRST_OUTPUT"):
            continue
        scope = tuple(e.get(k) for k in ("run", "generation", "request_id", "session_id"))
        if (None in scope or "" in scope or not (wake.get("request_id") or wake.get("run"))
                or any(wake.get(k) is not None and wake[k] != e.get(k)
                       for k in ("run", "generation", "request_id", "session_id"))):
            continue
        ms = device_event_ms(e)
        if ms is not None and type(start) is int and ms < start:
            continue
        if e["event"] == "TTS_FIRST_OUTPUT":
            if ms is not None:
                outputs.append((ms, scope + (e.get("request_turn"),)))
            continue
        turn = e.get("turn")
        if (not turn or e.get("complete") is not True or str(turn).startswith("u-bc-")
                or any(e.get(k) for k in ("suppressed", "gap", "interrupted", "afterAudioClosed"))
                or not (e.get("text") or compact(e) and e["text_length"] > 0)):
            continue
        finals.setdefault(scope + (turn,), []).append((ms, e))
    linked = [(ms, key) for ms, key in outputs
              if any(ts is not None and ts <= ms for ts, _ in finals.get(key, ()))]
    def relative(rows):
        return min(ms for ms, _ in rows) - tail if rows and tail is not None else None

    has_text = any(e.get("text") for group in finals.values() for _, e in group)
    header = any(compact(e) for group in finals.values() for _, e in group)
    if not finals:
        state = "未见有效终稿"
    elif header and not has_text:
        state = MISSING
    elif header:
        state = PARTIAL
    else:
        state = "有正文记录"
    result = dict(asr_log=state, user_turns=len(finals), linked_turns=len({k for _, k in linked}),
                  first_output_delta_ms=relative(outputs), linked_output_delta_ms=relative(linked))
    setup = os.environ.get(TIMING_SETUP_ENV)
    if setup in ("enabled", "already_enabled", "unavailable"):
        result["timing_log_setup"] = setup
    return result


def values(row):
    data = row.get("window_diagnostics")
    if not data:
        return [None] * len(COLUMNS)
    delta = data["first_output_delta_ms"]
    state = data["asr_log"]
    if state == MISSING and row.get("asr_text"):
        state = "窗口仅有摘要，复核已取得正文"
    split = None if not data["user_turns"] else "是" if data["user_turns"] > 1 else "否"
    return [state, data["user_turns"], split,
            data["linked_turns"], delta, data["linked_output_delta_ms"],
            None if delta is None else "是" if delta < 0 else "否"]


def summary(records):
    rows = [r for case in records for r in case.get("rounds", [case])
            if r.get("question_playback_completed") and r.get("window_diagnostics")]
    data = [r["window_diagnostics"] for r in rows]
    return dict(observed=len(data), split_windows=sum(d["user_turns"] > 1 for d in data),
                early_output_windows=sum((d["first_output_delta_ms"] or 0) < 0 for d in data),
                linked_early_windows=sum((d["linked_output_delta_ms"] or 0) < 0 for d in data),
                compact_without_text=sum(r["window_diagnostics"]["asr_log"] in (MISSING, PARTIAL)
                                         and not r.get("asr_text") for r in rows))
