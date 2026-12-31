"""Describe only what the microphone captured, never a device or QA verdict."""
from __future__ import annotations

from echo_eval.judge.voice_first_sound import HOP_MS, quantile


# Short listening windows cannot distinguish a quiet turn from a late reply.
MIN_OBSERVATION_MS = 3000


def reliable_alignment(result):
    if "pcm_alignment" in result:
        return result.get("pcm_verified") and result.get("spectral_alignment", 0) >= .35
    return result.get("alignment", 0) >= .75


def disrupted(meta):
    return (meta.get("planned_interruption") or meta.get("reply_interrupted")
            or meta.get("barge") or meta.get("barge_output")
            or meta.get("recording_end_reason") in ("interrupted_reply_ready", "playback_timeout")
            or meta.get("outcome") in ("capture_error", "interrupted", "boundary_unconfirmed", "wake_unconfirmed"))


def classify_quiet_window(result, meta, levels, start, gate, candidates, *, has_output):
    """A missed onset alone is not evidence of silence.

    Require an independently located, audible question, a low stable noise floor
    and no even weak onset, abrupt gain loss, click or competing playback.
    Levels are 10 ms RMS on the microphone axis, not the original stimulus.
    """
    if (has_output or disrupted(meta) or not reliable_alignment(result)
            or any(c is not None for c in candidates)):
        return
    if result["observed_ms"] < MIN_OBSERVATION_MS:
        result["recording_reason"] = "问句后有效录音不足 3 秒，无法排除延迟回复"
        return
    head, tail = result.get("question_onset_ms"), result["question_tail_ms"]
    if head is None or not 0 <= head < tail <= start:
        return
    prompt = levels[head // HOP_MS:tail // HOP_MS]
    after = levels[(start + HOP_MS - 1) // HOP_MS:]
    if len(prompt) < 12 or not after:
        return
    floor, ambient = quantile(after, .15), quantile(after, .95)
    # A digital dropout can look quieter than any real room. Also reject flat
    # high-level interference and a weak response masked by background noise.
    if floor < 1:
        result["recording_risk"] = "dropout"
        result["recording_reason"] = "问句后存在长段数字静音，无法排除录音中断"
        return
    if (ambient > 820 or ambient > 2.8 * floor or max(after) >= gate
            or quantile(prompt, .95) < max(120, 4 * ambient)):
        result["recording_risk"] = "interference"
        result["recording_reason"] = "录音有干扰、瞬态声或问句对比度不足，无法确认回复"
        return
    result.update(recording_status="no_speech", recording_reason="问句后观察窗内未检出持续回复声")


def clip_candidate(levels, start, tail, gate, candidates):
    """Permit a clean isolated utterance even when onset jitter precludes latency.

    All three spectral searches must find the same modulated phrase. Include the
    soft attack and reject earlier activity or disjoint later segments. The
    caller still checks attribution, end quality and interruption evidence.
    """
    if len(candidates) != 3 or None in candidates:
        return None
    onset, latest = min(candidates), max(candidates)
    if not 20 < latest - onset <= 100 or onset - start < 180 or latest - tail > 20000:
        return None
    begin = onset // HOP_MS
    if any(x >= gate for x in levels[start // HOP_MS:begin]):
        return None
    active = [i for i in range(begin, len(levels)) if levels[i] >= .75 * gate]
    if (len(active) < 35 or len(levels) - active[-1] < 61
            or any(b - a > 60 for a, b in zip(active, active[1:]))):
        return None
    phrase = [levels[i] for i in active if i < begin + 70]
    if len(phrase) < 18 or quantile(phrase, .9) < 2 * max(gate, quantile(phrase, .1)):
        return None
    return dict(acoustic_onset_ms=onset, acoustic_end_ms=(active[-1] + 1) * HOP_MS)
