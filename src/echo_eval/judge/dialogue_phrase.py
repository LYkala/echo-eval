"""Find an audio-only soft attack for the first phrase, never for latency."""
from __future__ import annotations

from echo_eval.judge.dialogue_recording import clip_candidate, reliable_alignment
from echo_eval.judge.dialogue_timing import clear_speech_start
from echo_eval.judge.voice_first_sound import HOP_MS, quantile, read_levels


def soft_attack_candidate(path, timing):
    """Reapply the isolated-utterance tests to just the first quiet-bounded prefix.

    A later voice may invalidate the whole reply, but cannot extend, replace or
    corroborate the first phrase. The caller still checks its raw PCM boundaries.
    """
    tail = timing.get("question_tail_ms")
    if (timing.get("recording_status") != "uncertain" or not reliable_alignment(timing)
            or not tail or (timing.get("observed_ms") or 0) < 1380):
        return None
    start = tail + timing.get("question_suffix_ms", 0)
    if "pcm_alignment" in timing:
        start += 50
    levels, _ = read_levels(path)
    after = levels[start // HOP_MS:]
    if len(after) < 1380 // HOP_MS:
        return None
    floor = quantile(levels, .15)
    if "pcm_alignment" in timing:
        floor = min(floor, quantile(after, .15))
    gate = max(18., 4 * floor)
    candidates = []
    clear_speech_start(path, levels, start, candidates=candidates, gate=gate)
    if len(candidates) != 3 or None in candidates:
        return None
    low, mid, high = candidates
    if not low <= mid <= high or not 20 < high - low <= 100:
        return None
    begin = low // HOP_MS
    gap = levels[start // HOP_MS:begin]
    if (len(gap) < 18 or quantile(gap, .15) < 1
            or min(levels[begin:high // HOP_MS + 1]) < .75 * gate):
        return None
    last = begin - 1
    for i in range(begin, len(levels)):
        if levels[i] >= .75 * gate:
            last = i
        elif i - last >= 600 // HOP_MS:
            break
    else:
        return None
    if quantile(levels[last+1:i+1], .15) < 1:
        return None
    # The soft attack itself must not make steady fan noise look modulated.
    body = [x for x in levels[high // HOP_MS:min(last + 1, high // HOP_MS + 70)] if x >= gate]
    if len(body) < 35 or quantile(body, .9) < 2 * max(gate, quantile(body, .1)):
        return None
    candidate = clip_candidate(levels[:i+1], start, tail, gate, candidates)
    if candidate:
        return dict(timing, **candidate, onset_candidates_ms=candidates,
                    _soft_attack_frames=(mid - low) // HOP_MS)
    return None
