"""Resolve per-turn acoustic latencies on the recorded microphone and device axes."""
from __future__ import annotations

import hashlib
import math
from datetime import datetime
from struct import Struct
import wave

from echo_eval.judge.dialogue_evidence import read_json
from echo_eval.judge.voice_first_sound import (
    align_question, descriptor, microphone_tail, quantile, read_levels, recording_token, reply_guide, speech_bounds,
)
from echo_eval.runner.dialogue_voice import CONFIRMED_WAKE_TRANSCRIPTS, WAKE_FORMS, normalized, request_scope


def evidence_digest(directory):
    media = directory / "steps" if (directory / "steps").is_dir() else directory
    digest = hashlib.sha256()
    for file in (directory / "voice.json", directory / "timeline.json", media / "question.wav", media / "microphone.wav"):
        with file.open("rb") as stream:
            for block in iter(lambda: stream.read(262144), b""):
                digest.update(block)
        digest.update(b"\0")
    return digest.hexdigest()


def first_text(meta, events, earliest_ms):
    index = meta.get("question_event_index")
    if type(index) is not int or not 0 <= index <= len(events):
        return None
    wake = meta.get("wake_event")
    # A delayed event in this window may belong to an earlier utterance.
    # The capture code has already assigned ASR segments to the current request.
    expected = normalized(meta.get("expected_text") or "")
    wake_words = set(WAKE_FORMS + CONFIRMED_WAKE_TRANSCRIPTS) - {expected}
    turns = {s["turn"] for s in meta.get("asr_segments", []) if s.get("turn")
             and s.get("scope") == "本次请求" and s.get("before_question") is False
             and normalized(s.get("text") or "") not in wake_words}
    if meta.get("asr_turn"):
        turns.add(meta["asr_turn"])
    candidates = []
    for e in events[index:]:
        kind = e.get("event")
        if kind not in ("ASR_FIRST_TEXT", "ASR_TEXT", "ASR_FINAL") or e.get("suppressed"):
            continue
        body = normalized(e.get("text") or "")
        if request_scope(e, wake) != "本次请求" or not body or body in wake_words:
            continue
        if turns and e.get("turn") not in turns:
            continue
        try:
            stamp = datetime.strptime(e["time"], "%Y-%m-%d %H:%M:%S.%f %z").timestamp()*1000
        except (KeyError, ValueError, TypeError):
            continue
        if stamp >= earliest_ms:
            candidates.append((round(stamp), ("ASR_FIRST_TEXT","ASR_TEXT","ASR_FINAL").index(kind), kind))
    return min(candidates) if candidates else None


def clear_speech_start(path, levels, start_ms):
    """Reject short impulses and narrow-band sounds before the first clear phrase."""
    gate = max(18., quantile(levels, .15)*4)
    with wave.open(str(path), "rb") as wav:
        rate = wav.getframerate()
        if wav.getsampwidth() != 2 or wav.getnchannels() != 1 or rate % 100:
            return None
        size = rate//100
        window = [.5-.5*math.cos(2*math.pi*i/(size-1)) for i in range(size)]
        # A 10 ms frame has 100 Hz bins. Only candidate heads require spectra.
        coeff = [2*math.cos(2*math.pi*k/size) for k in range(2, min(40, size//2))]
        unpack = Struct(f"<{size}h").unpack
        cache = {}

        def voiced(i):
            if i not in cache:
                wav.setpos(i*size)
                data = wav.readframes(size)
                if len(data) != size*2:
                    return False
                samples = [v*w for v,w in zip(unpack(data), window)]
                nyquist = sum(samples[::2]) - sum(samples[1::2]) if size % 2 == 0 else 0
                total = (size*sum(x*x for x in samples) + sum(samples)**2 + nyquist**2) / 2
                bins = []
                for c in coeff:
                    u = v = 0.
                    for x in samples:
                        u, v = x+c*u-v, u
                    bins.append(u*u+v*v-c*u*v)
                cache[i] = min(sum(bins[:8]), sum(bins[8:])) > .04*max(1.,total)
            return cache[i]

        def find(factor):
            group = []
            def clear():
                head = [i for i in group if i < group[0]+25]
                return len(head) >= 12 and sum(voiced(i) for i in head) >= 3
            for i in range(max(0, start_ms//10), len(levels)):
                if levels[i] < gate*factor:
                    continue
                if group and i-group[-1] > 8:
                    if clear():
                        return group[0]*10
                    group = []
                group.append(i)
                if len(group) >= 12 and i-group[0] <= 24 and clear():
                    return group[0]*10
            if group and clear():
                return group[0]*10
            return None

        values = [find(f) for f in (.75,1,1.5)]
        return values[1] if None not in values and max(values)-min(values) <= 20 else None


def numeric(value):
    return type(value) in (int,float) and math.isfinite(value)


def material_mark(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def turn_timing(directory, meta, events):
    result = {"first_audio_ms":None, "asr_first_ms":None, "asr_event":None}
    if not meta.get("question_playback_completed"):
        return result
    archive = directory / "timing_measurement.json"
    try:
        if archive.is_file():
            saved = read_json(archive)
            if (saved.get("source") == "离线波形回算"
                    and all(saved.get(k) is None or numeric(saved[k]) for k in ("asr_first_ms", "first_audio_ms"))
                    and saved["case_id"] == meta.get("case_id") and saved["turn"] == meta.get("turn")
                    and saved["sha256"] == evidence_digest(directory)):
                result.update({k:saved.get(k) for k in (*result, "source", "asr_range_ms")})
    except (KeyError, OSError, ValueError):
        pass

    # A listening mark confirmed against this exact recording supersedes automation.
    review = directory/"first_sound_review.json"
    try:
        if review.is_file() and meta.get("tts_first_output"):
            mark = read_json(review)
            if (numeric(mark.get("latency_ms")) and
                    mark.get("recording", {}).get("token") == recording_token(directory, descriptor(directory))):
                result.update(first_audio_ms=mark["latency_ms"], audio_source="人工听标")
    except (KeyError, OSError, ValueError, EOFError, wave.Error):
        pass
    if result.get("source") == "离线波形回算":
        return result

    media = directory/"steps" if (directory/"steps").is_dir() else directory
    try:
        ref, duration = read_levels(media/"question.wav")
        mic, _ = read_levels(media/"microphone.wav")
        first, last = speech_bounds(ref)
        lag, _ = align_question(ref, mic, first, last)
    except (OSError, ValueError, EOFError, wave.Error):
        return result
    bounds = meta.get("mic_start_device_bounds_ms")
    calibrated = isinstance(bounds, list) and len(bounds) == 2 and all(numeric(x) for x in bounds) and bounds[0] <= bounds[1]
    if calibrated:
        onset = material_mark(meta.get("speech_onset_ms"))
        if not numeric(onset) or not 0 <= onset < duration:
            # Choose the first sustained input; isolated clicks precede some materials.
            gate = max(18., quantile(ref,.95)*.025)
            onset = next((i*10 for i,v in enumerate(ref) if v >= gate and
                          sum(x >= gate for x in ref[i:i+10]) >= 8), None)
        first_asr = first_text(meta, events, bounds[0]+lag+onset) if onset is not None else None
        if first_asr:
            low = first_asr[0] - (bounds[1]+lag+onset)
            high = first_asr[0] - (bounds[0]+lag+onset)
            if low >= 0:
                result.update(asr_first_ms=round((low+high)/2), asr_event=first_asr[2],
                              asr_range_ms=[round(low),round(high)])
    if result["first_audio_ms"] is not None or not meta.get("tts_first_output") or not meta.get("audio_in_window"):
        return result
    try:
        offset = material_mark(meta.get("speech_offset_ms"))
        tail = microphone_tail(mic, lag + (offset if numeric(offset) and 0 < offset <= duration else min(last*10, duration)))
        # Isolate this reply using its device event or the recorded observation of its playback.
        index = meta.get("question_event_index")
        if type(index) is not int or not 0 <= index < len(events):
            return result
        stamps = [e for e in events[index:] if e.get("event") == "TTS_FIRST_OUTPUT" and not e.get("suppressed") and e.get("request_turn")
                  and e["request_turn"] == meta.get("asr_turn") and request_scope(e, meta.get("wake_event")) == "本次请求"]
        if not stamps:
            return result
        if calibrated:
            at = datetime.strptime(stamps[0]["time"], "%Y-%m-%d %H:%M:%S.%f %z").timestamp()*1000
            start = int(at-bounds[1]-10)
        else:
            start = int(lag + reply_guide(meta["actions"]) - 2200)
        onset = clear_speech_start(media/"microphone.wav", mic, max(start,tail))
        gate = max(18.,quantile(mic,.15)*4)
        if onset is not None and any(max(mic[i:i+12]) < gate for i in range(tail//10+1, onset//10-11)):
            result.update(first_audio_ms=onset-tail, audio_source="清晰回复声学估算")
    except (OSError, KeyError, ValueError, EOFError, wave.Error):
        pass
    return result
