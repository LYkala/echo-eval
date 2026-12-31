"""Isolate a microphone phrase for segment MOS only, without asserting playback completion."""
from __future__ import annotations

import hashlib
import wave
from pathlib import Path

from echo_eval.judge.dialogue_continuation import first_window

from echo_eval.judge.dialogue_evidence import _local_clip
from echo_eval.judge.dialogue_independent import window
from echo_eval.judge.dialogue_recording import disrupted, reliable_alignment
from echo_eval.judge.dialogue_stop import stop_kind
from echo_eval.judge.dialogue_timing import (
    _clean_phrase, _first_reply_onset, _local_reply_allowed, independent_audio,
)
from echo_eval.judge.voice_first_sound import HOP_MS, quantile, read_levels

# Require a substantial, independently bounded phrase. Never truncate a longer
# utterance to fit the budget or append a second phrase to meet the minimum.
MIN_PHRASE_MS = 600
MAX_PHRASE_MS = 30000
QUIET_FRAMES = 600 // HOP_MS


class _Rejected(ValueError):
    """Only these messages are safe for display in the report."""


def _local_window(meta, events, *, allow_first=False):
    """Logs can veto an ambiguous clip, but a transcript and a drain are optional."""
    owner = meta.get("attribution") or {}
    if (disrupted(meta) or not _local_reply_allowed(meta)
            or owner.get("status") == "uncertain" or owner.get("mixed_finals")
            or meta.get("match_status") == "ambiguous" or (meta.get("asr_ownership") or {}).get("inferred")):
        return False
    pos = meta.get("question_event_index", 0 if not events else None)
    if type(pos) is not int or not 0 <= pos <= len(events):
        return False
    rows = events[pos:]
    if any(e.get("event") in ("WAKE_ACCEPTED", "WAKE_DETECTED", "WAKE_REQUESTED", "wake_attempt")
           or e.get("interrupted") or e.get("gap") for e in rows):
        return False
    stops = [e for e in rows if e.get("event") in ("INTERRUPT_REQUESTED", "INTERRUPT_STOPPED")]
    # A verified stop at natural session teardown is not a mid-sentence cut.
    if stops and (len(stops) != 2 or stop_kind(meta, events) != "session_end"):
        return False
    outputs = [e for e in rows if e.get("event") == "TTS_FIRST_OUTPUT"]
    owned = owner.get("outputs") or []
    if not outputs:
        return not (owned or meta.get("tts_first_output") or meta.get("independent_reply"))
    if allow_first and len(stops) == 2 and len(outputs) > 1 and len(owned) == 1:
        return first_window(meta, rows, outputs, window(meta, events))
    if (not meta.get("tts_first_output") or meta.get("match_status") != "matched"
            or not meta.get("turn") or not owned or len(owned) != len(outputs)):
        return False

    def key(e):
        return e.get("session_id"), e.get("record_seq"), e.get("output_epoch")

    keys = {key(o) for o in owned}
    valid = window(meta, events)
    turns = set(owner.get("asr_turns") or [])
    if meta.get("asr_turn"):
        turns.add(meta["asr_turn"])
    request_turn = outputs[0].get("request_turn")
    return (len(keys) == len(outputs) and keys == {key(o) for o in outputs}
            and all(session and seq is not None for session, seq, _ in keys)
            and bool(request_turn) and request_turn in turns
            and all(o in valid and o.get("request_turn") == request_turn for o in outputs))


def _phrase_end(path, timing):
    """Stop at the first quiet boundary, never search past a weak or cut-off candidate."""
    tail = timing["question_tail_ms"]
    onset = timing["acoustic_onset_ms"]
    start = tail + timing.get("question_suffix_ms", 0)
    if "pcm_alignment" in timing:
        start += 50  # Same short decay allowance as the prompt alignment pass.
    if not 0 < tail <= start <= onset - 120:
        return None
    mic, _ = read_levels(path, high_pass="高通复核" in timing.get("audio_source", ""))
    begin = onset // HOP_MS
    if len(mic) - begin < MIN_PHRASE_MS // HOP_MS + QUIET_FRAMES:
        return None
    gate = max(18., quantile(mic, .15) * 4)
    if "pcm_alignment" in timing:
        gate = max(18., min(gate, quantile(mic[start // HOP_MS:], .15) * 4))
    # Check the original waveform again. A later segment cannot substitute for
    # the first speech and a broad noise floor alone cannot define a phrase.
    candidates = []
    verified = _first_reply_onset(path, mic, tail, search_start=start, gate=gate, candidates=candidates)
    if verified != onset:
        # A gradual attack may jitter across the three spectral thresholds.
        # Require the same candidates corroborated by an output or a continuous soft attack.
        gap = mic[start // HOP_MS:begin]
        if (timing.get("onset_candidates_ms") != candidates or len(candidates) != 3
                or None in candidates or min(candidates) != onset or max(candidates) - onset > 100
                or max(gap[-12:]) >= gate
                or any(sum(x >= gate for x in gap[i:i+10]) >= 6 for i in range(len(gap)))):
            return None
    last = begin - 1
    for i in range(begin, len(mic)):
        if mic[i] >= .75 * gate:
            # A near-boundary pause is ambiguous. Do not span it by joining
            # the next voice, or stop early without the full quiet interval.
            if (i - last - 1) * HOP_MS >= 500:
                return None
            last = i
        elif i - last >= QUIET_FRAMES:
            break
    else:
        return None
    end = (last + 1) * HOP_MS
    if not MIN_PHRASE_MS <= end - onset <= MAX_PHRASE_MS:
        return None
    if not _clean_phrase({**timing, "acoustic_end_ms": end}, mic, gate):
        return None
    active = [i for i in range(begin, last + 1) if mic[i] >= gate]
    head_frames = max(3, timing.get("_soft_attack_frames", 0))
    if len(active) < 40 or active[0] - begin > head_frames or last - active[-1] > 10:
        return None
    return end


def segment_clip(directory, meta, timing, events):
    """Return unfiltered WAV bytes and bounds. Never promote segment evidence to a turn."""
    try:
        limits = _local_window(meta, events, allow_first=True)
        if not limits:
            raise _Rejected("录音含打断或本轮输出归属不明")
        if timing.get("recording_status") in ("unavailable", "no_speech"):
            raise _Rejected("本轮缺少可用语音录音")
        directory = Path(directory)
        media = directory / "steps" if (directory / "steps").is_dir() else directory
        # A linked latency may have bypassed acoustic analysis. Use a private
        # result so its new boundaries never affect latency or whole-turn MOS.
        if timing.get("acoustic_onset_ms") is None and timing.get("first_audio_ms") is not None:
            timing = {}
            independent_audio(directory, meta, events, timing)
        basis = "推定·问句后首段语音与连续静音切分"
        if (not events and timing.get("acoustic_onset_ms") is None and timing.get("first_audio_ms") is None
                and not meta.get("context_reset_at") and not meta.get("tts_first_output")
                and not meta.get("audio_in_window") and not meta.get("independent_reply")
                and not (meta.get("attribution") or {}).get("outputs")):
            from echo_eval.judge.dialogue_phrase import soft_attack_candidate
            candidate = soft_attack_candidate(media / "microphone.wav", timing)
            if candidate:
                timing = candidate
                basis = "推定·纯录音首段软起音与连续静音切分"
        if (timing.get("acoustic_onset_ms") is None or timing.get("question_tail_ms") is None
                or not reliable_alignment(timing)):
            raise _Rejected("问句或录音首音缺少可靠定位")
        mixture = meta.get("noise_mix")
        if mixture:
            expected = mixture.get("mixedSha256")
            if (not timing.get("pcm_verified") or not expected
                    or hashlib.sha256((media / "question.wav").read_bytes()).hexdigest() != expected):
                raise _Rejected("无法核实本轮混噪问句")
        end = _phrase_end(media / "microphone.wav", timing)
        if end is None:
            raise _Rejected("首段语音时长异常、边界不清或尾部静音不足")
        if isinstance(limits, tuple):
            earliest, latest, deadline = limits
            if not earliest <= timing["acoustic_onset_ms"] <= latest or end > deadline:
                raise _Rejected("首段语音与首播时间不符或接近后续未标记的输出")
            wav, info = _local_clip(directory, timing["acoustic_onset_ms"], end,
                                    "推定·多次首播，仅取后续未标记输出前的独立首段")
            info.update(first_phrase=True, safe_end_ms=deadline)
            return wav, info
        wav, info = _local_clip(directory, timing["acoustic_onset_ms"], end, basis)
        if "_soft_attack_frames" in timing:
            info["soft_attack"] = True
        return wav, info
    except _Rejected:
        raise
    except (OSError, EOFError, wave.Error, TypeError, KeyError, IndexError, AttributeError, ArithmeticError, ValueError):
        raise ValueError("本轮录音缺失、格式异常或证据不完整") from None
