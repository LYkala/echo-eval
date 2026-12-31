"""Resolve per-turn acoustic latencies on the recorded microphone and device axes."""
from __future__ import annotations

import hashlib
import math
from functools import lru_cache
from struct import Struct
import wave

from echo_eval.runner.voice_clock import device_event_ms

from echo_eval.judge.dialogue_evidence import read_json
from echo_eval.judge.dialogue_onset import voiced_head
from echo_eval.judge.dialogue_recording import classify_quiet_window, clip_candidate, disrupted, reliable_alignment
from echo_eval.judge.dialogue_waveform import acoustic_lag
from echo_eval.judge.voice_first_sound import (
    align_question, descriptor, microphone_tail, quantile, read_levels, recording_token, speech_bounds,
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
    decision = meta.get("asr_ownership") or {}
    if decision.get("inferred"):
        from echo_eval.judge.dialogue_independent import owned_text_events
        events = owned_text_events(meta,events)
        turns = {decision["evidence"]["turn"]}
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
        stamp = device_event_ms(e)
        if stamp is None:
            continue
        if stamp >= earliest_ms:
            candidates.append((round(stamp), ("ASR_FIRST_TEXT","ASR_TEXT","ASR_FINAL").index(kind), kind))
    return min(candidates) if candidates else None


def clear_speech_start(path, levels, start_ms, *, candidates=None, gate=None):
    """Reject short impulses and narrow-band sounds before the first clear phrase."""
    if gate is None:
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
                # A single tone around 1 kHz leaks into both bands through
                # the analysis window. Reject its concentrated main lobe.
                cache[i] = (min(sum(bins[:8]), sum(bins[8:])) > .04*max(1.,total)
                            and sum(sorted(bins)[-3:]) < .95*total)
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
        if candidates is not None:
            candidates.extend(values)
        return values[1] if None not in values and max(values)-min(values) <= 20 else None


def numeric(value):
    return type(value) in (int,float) and math.isfinite(value)


def material_mark(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def aligned_tail(ref,mic,first,last,lag,projected_ms,result):
    try:
        return microphone_tail(mic, projected_ms)
    except ValueError:
        # The PC2 capture driver gates quiet tails; its measured drop can
        # precede the reference tail. Verify both ends of the question first.
        reverse, _ = align_question(ref[::-1], mic[::-1], len(ref)-last, len(ref)-first)
        reverse_lag = (len(mic)-len(ref))*10-reverse
        if abs(reverse_lag-lag) > 50:
            raise
        projected = last+round(reverse_lag/10)
        left,right = max(first+lag//10,projected-65), min(len(mic),projected+16)
        noise=max(18.,quantile(mic,.15)*4)
        sustained = [i for i in range(left+4,right) if mic[i]>=noise and
                     sum(x>=noise for x in mic[i-4:i+1])>=3]
        if not sustained or right-sustained[-1]<13:
            raise
        last_voice=sustained[-1]
        if any(x>=noise*4 for x in mic[last_voice+4:right]):
            raise
        result["tail_source"] = "独立首尾对齐后录音进入静音"
        return (last_voice+1)*10


def _local_reply_allowed(meta):
    owner = meta.get("attribution") or {}
    # A truly empty recognition does not preclude sound on the microphone.
    # A transcript or linked output attached to an "empty" turn conflicts.
    if meta.get("match_status") == "empty_asr" and (
            meta.get("asr_text") or meta.get("tts_first_output")
            or meta.get("independent_reply") or owner.get("outputs")):
        return False
    return (meta.get("question_playback_completed")
            and meta.get("match_exclusion") not in ("previous_turn_only", "mixed_final")
            and not owner.get("reply_reassigned") and not owner.get("reply_source_turns")
            and all(o.get("source_turn") == meta.get("turn") for o in owner.get("outputs", [])))


def _reply_search_start(result, ref, lag, tail, confidence, output_delta_ms):
    """Ignore a short, audible reference suffix only when playback starts safely later."""
    if result.get("mark_source") != "Qwen 强制对齐" or confidence < .65:
        return tail
    # Bound the exclusion by the last sustained source sound, not file
    # duration. Appending silence must neither hide speech nor change eligibility.
    try:
        _, last = speech_bounds(ref)
    except ValueError:
        return tail
    end = lag + 10*last
    if (not 0 < end-tail <= 350 or not numeric(output_delta_ms)
            or output_delta_ms < end-tail+250):
        return tail
    suffix = ref[max(0, (tail-lag)//10):last]
    gate = max(18., quantile(ref, .95)*.025)
    if sum(v >= gate for v in suffix) < 3:
        return tail
    result["question_suffix_ms"] = end-tail
    return end


def _first_reply_onset(path, mic, tail, *, candidates=None, search_start=None, gate=None):
    """Search from the recorded tail, never from a projected device timestamp."""
    start = tail if search_start is None else search_start
    onset = clear_speech_start(path, mic, start, candidates=candidates, gate=gate)
    if onset is None or onset <= start or not 180 <= onset - tail <= 20000:
        return None
    if gate is None:
        gate = max(18., quantile(mic, .15)*4)
    gap = mic[(tail if search_start is None else search_start)//10:onset//10]
    # Reject overlap and earlier sustained sounds instead of picking a later phrase.
    if max(gap[-12:]) >= gate or any(
            sum(x >= gate for x in gap[i:i+10]) >= 6 for i in range(len(gap))):
        return None
    return onset


def _reply_window(result, ref, mic, lag, last, tail, confidence, hint):
    gate = max(18., quantile(mic,.15)*4)
    if "pcm_alignment" not in result:
        return _reply_search_start(result, ref, lag, tail, confidence, hint), gate
    # Speech annotations exclude trailing interference. Ignore only the
    # sustained sound of the aligned file and decay, keeping speech time zero.
    start = max(tail, lag+last*10)
    if start > tail:
        result["question_suffix_ms"] = start-tail
    start += 50
    after = mic[start//10:]
    if len(after) < 20:
        raise ValueError("问句结束后录音不足")
    return start, max(18., min(gate, quantile(after,.15)*4))


def _supported_onset(mic, tail, candidates, output_delta_ms, *, search_start=None):
    """Corroborate a gradual speech attack without substituting a log time."""
    if len(candidates) != 3 or not numeric(output_delta_ms):
        return None
    low, mid, high = candidates
    if mid is None:
        return None
    near = [v for v in (low, high) if v is not None and abs(v-mid) <= 100]
    if not near:
        return None
    onset = min(mid, *near)
    if search_start is not None and onset <= search_start:
        return None
    delta = onset-tail
    # The device's first output precedes acoustic playback. A late phrase
    # or earlier environmental sound must not be promoted to first response.
    if not 180 <= delta <= 20000 or not -250 <= delta-output_delta_ms <= 1500:
        return None
    gap = mic[(tail if search_start is None else search_start)//10:onset//10]
    gate = max(18., quantile(mic, .15)*4)
    if (sum(x >= gate for x in gap[-12:]) > 2
            or any(sum(x >= gate for x in gap[i:i+10]) >= 6 for i in range(len(gap)))):
        return None
    return onset


def _linked_tail(mic, active, onset, gate):
    """Separate short, low-level noise from the last phrase of an idle player."""
    groups = []
    for i in active:
        if not groups or i-groups[-1][-1] > 8:
            groups.append([])
        groups[-1].append(i)
    phrases = [g for g in groups if len(g) >= 12 or
               (len(g) >= 4 and max(mic[i] for i in g) >= 2.5*gate)]
    if (sum(map(len, phrases)) < 30 or phrases[0][0]*10-onset > 120
            or any(b[0]-a[-1] > 150 for a,b in zip(phrases, phrases[1:]))):
        return None
    last = phrases[-1][-1]
    # Retain soft final syllables, without extending the window repeatedly.
    end = max(i for i in active if i <= last+35) + 1
    if len(mic)-end < 20 or sum(x >= gate for x in mic[end:end+20]) > 3:
        return None
    return end*10


def question_bounds(meta, ref, duration, first, last, lag):
    """One reference timeline for capture and scoring. Do not re-trim forced alignment."""
    onset = material_mark(meta.get("speech_onset_ms"))
    offset = material_mark(meta.get("speech_offset_ms"))
    valid = onset is not None and offset is not None and 0 <= onset < offset <= duration
    if valid:
        source = "Qwen 强制对齐" if meta.get("speech_annotation_method") == "qwen_forced_aligner" else "素材标注"
        return round(lag + onset), round(lag + offset), source
    gate = max(18., quantile(ref, .95) * .025)
    sustained = next((i*10 for i, v in enumerate(ref) if v >= gate and
                      sum(x >= gate for x in ref[i:i+10]) >= 8), None)
    start = onset if onset is not None and 0 <= onset < duration and offset is None else sustained
    stop = offset if offset is not None and 0 < offset <= duration and onset is None else last*10
    return (None if start is None else round(lag+start)), round(lag+stop), "录音对齐估算"


def reference_tail(mic, ref, first, last, lag, projected, result):
    if result.get("mark_source") in ("Qwen 强制对齐", "素材标注"):
        if not 0 < projected < len(mic)*10:
            raise ValueError("标注尾音在录音范围外")
        return projected
    return aligned_tail(ref,mic,first,last,lag,projected,result)


def measure_owned_audio(directory, meta, *, pcm_lag=acoustic_lag):
    """Measure the question on its recording; an attributed S50 event can arrive in a later file."""
    result = {}
    if not meta.get("asr_text") or meta.get("match_status") in ("ambiguous", "empty_asr"):
        return result
    bounds = meta.get("mic_start_device_bounds_ms")
    if not (isinstance(bounds, list) and len(bounds) == 2 and all(numeric(t) for t in bounds)
            and 0 <= bounds[1] - bounds[0] <= 1000):
        return result
    media = directory/"steps" if (directory/"steps").is_dir() else directory
    try:
        ref, duration = read_levels(media/"question.wav")
        mic, _ = read_levels(media/"microphone.wav")
        first, last = speech_bounds(ref)
        lag, confidence = _recording_lag(media, meta, ref, mic, first, last, result, pcm_lag)
    except (OSError, ValueError, EOFError, wave.Error):
        return result
    head, projected, source = question_bounds(meta, ref, duration, first, last, lag)
    result["mark_source"] = source
    result.update(version=2, question_onset_ms=head, alignment=confidence, device_clock_interval_ms=bounds[1]-bounds[0])
    def measure(name, stamp, frame):
        lo, hi = round(stamp-bounds[1]-frame), round(stamp-bounds[0]-frame)
        if lo >= 0:
            result[name] = round((lo+hi)/2)
            result[name+"_range"] = [lo,hi]
    attribution = meta.get("attribution") or {}
    text = attribution.get("first_asr_observed") or {}
    if head is not None and numeric(text.get("device_ms")):
        measure("asr_observed_ms", text["device_ms"], head)
        result["asr_event"] = text["event"]
    outputs = sorted((e for e in attribution.get("outputs", []) if numeric(e.get("output_ms"))),
                     key=lambda e: e["output_ms"])
    if not outputs:
        return result
    e = outputs[0]
    stamp = e["output_ms"]
    if head is not None:
        measure("tts_from_question_ms", stamp, head)
    try:
        tail = reference_tail(mic,ref,first,last,lag,projected,result)
    except ValueError:
        return result
    result["question_tail_ms"] = tail
    measure("first_output_from_tail_ms", stamp, tail)
    if not _local_reply_allowed(meta):
        return result
    try:
        start, gate = _reply_window(result, ref, mic, lag, last, tail, confidence, result.get("first_output_from_tail_ms"))
        onset = _first_reply_onset(media/"microphone.wav", mic, tail, search_start=start, gate=gate)
        if onset is not None:
            result.update(first_audio_ms=onset-tail, reply_onset_ms=onset)
    except (EOFError, ValueError, OSError, wave.Error):
        pass
    return result


def _linked_timing(directory, meta, events, pcm_lag):
    result = {"first_audio_ms":None, "asr_first_ms":None, "asr_event":None}
    if meta.get("match_status")=="empty_asr":
        return result
    metrics = meta.get("voice_metrics") or {}
    if meta.get("match_status") and metrics.get("version") != 2:
        metrics = measure_owned_audio(directory,meta,pcm_lag=pcm_lag)
    if metrics:
        # Legacy capture estimates may start mid-utterance after a clock jump.
        # Recompute the acoustic latency from the recording even on report replay.
        result.update(asr_first_ms=metrics.get("asr_observed_ms"),
                      asr_event=metrics.get("asr_event"), asr_range_ms=metrics.get("asr_observed_ms_range"))
    owner = meta.get("attribution") or {}
    inferred = (meta.get("asr_ownership") or {}).get("inferred")
    if inferred:
        result.update(asr_first_ms=None,asr_event=None,asr_range_ms=None)
    if owner.get("reply_reassigned") or owner.get("reply_source_turns") or (not inferred and owner.get("status") == "uncertain"):
        return result
    if not meta.get("question_playback_completed"):
        return result
    archive = directory / "timing_measurement.json"
    try:
        if not inferred and archive.is_file():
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
    # For a mixed prompt, project ASR against the verified waveform below.
    # A strong envelope alone may follow the interference instead of speech.
    if result.get("source") == "离线波形回算" or meta.get("noise_mix"):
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
    calibrated = isinstance(bounds, list) and len(bounds) == 2 and all(numeric(x) for x in bounds) and 0 <= bounds[1] - bounds[0] <= 1000
    if calibrated:
        head, _, source = question_bounds(meta, ref, duration, first, last, lag)
        result.update(question_onset_ms=head, mark_source=source)
        _measure_first_text(meta, events, result)
    return result


def _measure_first_text(meta, events, result):
    # Both callers verify the microphone clock interval before projecting an ASR time.
    head = result.get("question_onset_ms")
    bounds = meta["mic_start_device_bounds_ms"]
    first_asr = first_text(meta, events, bounds[0]+head) if head is not None else None
    if first_asr:
        low = first_asr[0] - (bounds[1]+head)
        high = first_asr[0] - (bounds[0]+head)
        if low >= 0:
            result.update(asr_first_ms=round((low+high)/2), asr_event=first_asr[2],
                          asr_range_ms=[round(low),round(high)])


def _settled_followup(meta, window, rows, response_hash):
    state = meta.get("followup_device_state") or {}
    if (meta.get("recording_end_reason") != "follow_up_ready"
            or not state.get("playback_estimated") or state.get("playback") != "IDLE"
            or not numeric(state.get("reply_quiet_seconds")) or state["reply_quiet_seconds"] < 5
            or state.get("cloudBotVoice") != "false"):
        return False
    def count(key):
        value = state.get(key)
        return int(value) if isinstance(value, str) and value.isdecimal() else 0
    if count("playedFrames") <= 0 or not count("observedMedia") >= count("acceptedMedia") > 0:
        return False
    link = meta["attribution"]["outputs"][-1]
    if (state.get("epoch") != str(link["output_epoch"]) or state.get("responseHash") != response_hash
            or state.get("generation") != str(rows[-1]["generation"])
            or not numeric(state.get("device_ms")) or state["device_ms"] < link["output_ms"]):
        return False
    return not any(e.get("event") in ("INTERRUPT_REQUESTED", "INTERRUPT_STOPPED", "ASR_FINAL")
                   and (type(e.get("record_seq")) is not int or e["record_seq"] > rows[0]["record_seq"])
                   for e in window)


def _followup_drain(meta, events, quiet_ms):
    """Keep the existing subtitle-verified path for QA and MOS."""
    from echo_eval.judge.dialogue_links import verified_response
    if quiet_ms < 2000 or meta.get("recording_end_reason") != "follow_up_ready":
        return False
    window = events[meta.get("question_event_index") or 0:]
    rows = verified_response(meta, window)
    return bool(rows) and _settled_followup(meta, window, rows, meta["attribution"]["outputs"][-1]["response_hash"])


def _player_review(meta, events):
    """A player-only match is diagnostic. It cannot authorize subtitle recovery or grading."""
    from echo_eval.judge.dialogue_links import device_ms, direct_player_output, scope
    state = meta.get("followup_device_state") or {}
    start = meta.get("question_event_index")
    if (meta.get("recording_end_reason") != "follow_up_ready" or type(start) is not int or start < 0
            or state.get("lifecycle") != "ACTIVE" or state.get("admitted") != "true"
            or state.get("responsePending") != "false" or state.get("mediaWait") != "NOT_WAITING"):
        return {}
    window = events[start:]
    output = direct_player_output(meta, window)
    if not output or not _settled_followup(meta, window, [output], meta["tts_output_association"]["response_hash"]):
        return {}
    # A stop that predates this output cannot demonstrate that it was interrupted.
    # Keep it for review and withhold the playback estimate for this mixed window.
    stops = [e for e in window if e.get("event") in ("INTERRUPT_REQUESTED", "INTERRUPT_STOPPED")]
    if stops or any(e.get("interrupted") for e in window):
        first = device_ms(output)
        before = [ms for e in stops if e["event"] == "INTERRUPT_STOPPED" and e.get("confirmed") is True
                  and scope(e) == scope(output) and e["record_seq"] < output["record_seq"]
                  and (ms := device_ms(e)) is not None and meta["question_device_start_ms"] <= ms < first]
        return {"pre_output_stop_ms": first - max(before)} if before else {}
    return {"player_drained": True}


def _recording_lag(media, meta, ref, mic, first, last, result, pcm_lag):
    """Prefer the actual played waveform in noise, with a clock-free fallback."""
    mixture = meta.get("noise_mix")
    if mixture:
        if not isinstance(mixture, dict):
            raise ValueError("混噪元数据异常")
        expected = mixture.get("mixedSha256")
        if expected and hashlib.sha256((media/"question.wav").read_bytes()).hexdigest() != expected:
            raise ValueError("保存的问句与本轮混噪播放文件不符")
    try:
        lag, confidence = align_question(ref, mic, first, last)
    except ValueError:
        lag, confidence = None, 0
    if mixture or lag is None:
        # Unlike a calibrated-clock candidate, both independent anchors must
        # have a unique match over the whole recording.
        position, peak, spectral = pcm_lag(media, first, last)
        if not .09 <= peak <= 1:
            raise ValueError("问句在现场录音中的波形相关过弱")
        if not .25 <= spectral <= 1:
            raise ValueError("问句频谱变化不匹配，可能仅对齐到相同背景音")
        if lag is not None and confidence >= .75 and abs(position-lag) > 80:
            raise ValueError("问句波形与包络位置冲突")
        result.update(pcm_verified=True, pcm_alignment=round(peak,4), spectral_alignment=round(spectral,4))
        # ASR-tail eligibility historically checks the envelope score. Keep
        # it only when the two time bases agree, and report the PCM peak
        # separately for the stricter audio-only clip decision.
        return position, confidence if lag is not None and abs(position-lag)<=40 else result["pcm_alignment"]
    return lag, confidence


def _clean_phrase(result, mic, gate):
    start, end = result.get("acoustic_onset_ms"), result.get("acoustic_end_ms")
    if start is None or end is None or end-start < 350 or len(mic)*10-end < 600:
        return False
    active = [i for i in range(start//10,end//10) if mic[i] >= gate]
    # A short trailing click can change the boundary even after a full
    # sentence. Require sustained activity near both ends.
    if (not reliable_alignment(result) or len(active) < 30 or active[-1]-active[-6] > 15
            or any(b-a > 100 for a,b in zip(active,active[1:]))):
        return False
    levels = [mic[i] for i in active]
    return quantile(levels,.9) >= 2*max(gate, quantile(levels,.1))


def _isolated_reply(meta, events, result, mic, gate):
    """An audio-only clip is a measurement, never a QA or completion verdict."""
    pos = meta.get("question_event_index")
    if type(pos) is int and 0 <= pos <= len(events):
        events = events[pos:]
    if (disrupted(meta) or meta.get("context_reset_at") or meta.get("tts_first_output")
            or (meta.get("attribution") or {}).get("outputs")
            or any(e.get("event") in ("TTS_FIRST_OUTPUT","INTERRUPT_REQUESTED","INTERRUPT_STOPPED") for e in events)):
        return False
    return _clean_phrase(result, mic, gate)


def independent_audio(directory, meta, events, result, *, high_pass=False, pcm_lag=acoustic_lag):
    """Use logs to reject conflicting ownership, not to place the acoustic onset."""
    from echo_eval.judge.dialogue_independent import window
    review = meta.get("attribution") or {}
    if (not _local_reply_allowed(meta) or review.get("status") == "uncertain"
            or review.get("mixed_finals") or meta.get("match_status") == "ambiguous"):
        result["acoustic_reason"] = "问句未播完或本轮归属不明确"
        return
    rows = window(meta, events)
    owners = set(review.get("asr_turns",[]))
    if meta.get("asr_turn"):
        owners.add(meta["asr_turn"])
    outputs = [e for e in rows if e.get("event")=="TTS_FIRST_OUTPUT"]
    # A poor, discarded transcript can leave the sole response unlinked.
    # It may corroborate audible sound only, never a transcript or MOS clip.
    finals = [e for e in rows if e.get("event")=="ASR_FINAL" and e.get("complete") and e.get("text")]
    single = (not owners and not review.get("outputs") and meta.get("match_status")=="no_asr"
              and len(outputs)==len(finals)==1 and finals[0].get("turn")
              and finals[0]["turn"]==outputs[0].get("request_turn"))
    if not single and any(e.get("request_turn") and e["request_turn"] not in owners for e in outputs):
        result["acoustic_reason"] = "录音窗口含其他请求的回复"
        return
    if any(e.get("event")=="ASR_FINAL" and normalized(e.get("text") or "") in WAKE_FORMS+CONFIRMED_WAKE_TRANSCRIPTS
           for e in rows):
        result["acoustic_reason"] = "窗口内再次唤醒"
        return
    if outputs and not single and not meta.get("tts_first_output") and not meta.get("independent_reply"):
        result["acoustic_reason"] = "窗口内的首播事件无法归属"
        return
    media = directory/"steps" if (directory/"steps").is_dir() else directory
    ref, duration = read_levels(media/"question.wav")
    mic, mic_duration = read_levels(media/"microphone.wav", high_pass=high_pass)
    first,last = speech_bounds(ref)
    lag, confidence = _recording_lag(media, meta, ref, mic, first, last, result, pcm_lag)
    head, projected, source = question_bounds(meta,ref,duration,first,last,lag)
    result.update(mark_source=source, question_onset_ms=head)
    tail = reference_tail(mic,ref,first,last,lag,projected,result)
    result.update(question_tail_ms=tail, alignment=confidence,
                  observed_ms=max(0, int(mic_duration) - max(tail, lag + last * 10)))
    candidates = []
    def token(e):
        return e.get("session_id"), e.get("record_seq"), e.get("output_epoch")
    owned = {token(o) for o in review.get("outputs", [])}
    linked = (meta.get("match_status") == "matched" and meta.get("tts_first_output")
              and outputs and token(outputs[0]) in owned and (confidence >= .65 or "pcm_alignment" in result)
              and all(s and seq is not None for s,seq,_ in owned))
    source = "推定·录音独立定位"
    if result.get("pcm_verified"):
        source = "推定·问句首尾波形独立定位"
    hint = (meta.get("voice_metrics") or {}).get("first_output_from_tail_ms") if linked else None
    bounds = meta.get("mic_start_device_bounds_ms")
    played = meta.get("question_device_start_ms")
    stamp = device_event_ms(outputs[0]) if linked or single else None
    # Only a clock consistent with actual playback may veto an independent
    # onset. A clipped first answer cannot be replaced by the second one.
    checked = (stamp is not None and isinstance(bounds,list) and len(bounds)==2
               and all(numeric(v) for v in bounds) and 0 <= bounds[1]-bounds[0] <= 1000)
    calibrated = checked and numeric(played) and abs(lag+sum(bounds)/2-played) <= 500
    if calibrated or (high_pass and checked):
        hint = round(stamp - sum(bounds)/2 - tail)
        if calibrated and hint < 0 and len(outputs)>1:
            result["acoustic_reason"] = "首次输出与问句重叠，后续输出不能替代首音"
            return
    elif high_pass:
        return
    start, gate = _reply_window(result, ref, mic, lag, last, tail, confidence, hint)
    # The annotated speech tail can precede the actual end of a mixed prompt.
    # Never count trailing playback as a quiet observation or an isolated reply.
    observed_start = max(start, lag + last * 10)
    result["observed_ms"] = max(0, int(mic_duration) - observed_start)
    unsupported = not meta.get("tts_first_output") and not meta.get("independent_reply")
    filtered = False
    if (not high_pass and (unsupported or calibrated) and gate >= 100
            and (result.get("pcm_verified") or confidence >= .65)):
        # Low-frequency rumble can hide a quieter first phrase or extend the
        # clip. Keep the prompt location, raw spectra and original audio.
        levels, _ = read_levels(media/"microphone.wav", high_pass=True)
        _, lower = _reply_window(result, ref, levels, lag, last, tail, confidence, hint)
        if lower <= gate/2:
            mic, gate = levels, lower
            filtered = True
    onset = _first_reply_onset(media/"microphone.wav", mic, tail, candidates=candidates, search_start=start, gate=gate)
    recording_only = (unsupported and not events and not review.get("outputs") and not meta.get("audio_in_window")
                      and not meta.get("context_reset_at") and not meta.get("planned_interruption")
                      and not meta.get("barge") and not meta.get("barge_output")
                      and (not meta.get("reply_interrupted") or meta.get("evidence_source") == "audio_only")
                      and meta.get("recording_end_reason") not in ("interrupted_reply_ready","playback_timeout"))
    corroborated = False
    if (onset is None and recording_only and not filtered and gate >= 100 and confidence < .65
            and not result.get("pcm_verified") and not meta.get("noise_mix")
            and not clip_candidate(mic, observed_start, tail, gate, candidates)):
        # A weak envelope alone cannot authorize filtering. Check both ends
        # against the actual PCM, preserving the original question time axis.
        try:
            position, peak, spectral = pcm_lag(media, first, last)
        except ValueError:
            position = None
        if position is not None and abs(position-lag) <= 20 and .09 <= peak <= 1 and .35 <= spectral <= 1:
            levels, _ = read_levels(media/"microphone.wav", high_pass=True)
            retry = dict(result, pcm_verified=True, pcm_alignment=round(peak,4), spectral_alignment=round(spectral,4))
            offset, lower = _reply_window(retry, ref, levels, lag, last, tail, confidence, None)
            if lower <= gate/2:
                found = _first_reply_onset(media/"microphone.wav", levels, tail, search_start=offset, gate=lower)
                if found is not None and voiced_head(media/"microphone.wav", levels, lower, offset, found):
                    result.update(retry)
                    start, onset, mic, gate, filtered = offset, found, levels, lower, True
                    corroborated = True
    if onset is None and linked:
        onset = _supported_onset(mic, tail, candidates, hint, search_start=start)
        if onset is not None:
            source = "推定·本轮首播佐证录音起音"
            result["onset_candidates_ms"] = candidates
    if onset is None:
        result["acoustic_reason"] = "无持续回复、存在重叠或首音边界不稳定"
        candidate = clip_candidate(mic, observed_start, tail, gate, candidates) if unsupported else None
        if candidate and _isolated_reply(meta, events, {**result, **candidate}, mic, gate):
            result.update(candidate, acoustic_clip_ready=True, recording_status="speech",
                          recording_reason="已分离录音语音段，起音边界不稳定，仅供音质评估",
                          acoustic_reason="起音边界不稳定，不计首音时延")
            return
        has_output = (outputs or meta.get("tts_first_output") or review.get("outputs")
                      or meta.get("audio_in_window") or any(e.get("event") == "TTS_FIRST_OUTPUT" for e in events))
        classify_quiet_window(result, meta, mic, observed_start, gate, candidates, has_output=has_output)
        return
    if unsupported:
        # A broadband fan can pass the frequency test. For unsupported
        # onsets require speech-like modulation in the first phrase itself.
        phrase = [v for v in mic[onset//10:onset//10+70] if v >= gate]
        if (len(phrase) < 12 or quantile(phrase,.9) < 1.45*quantile(phrase,.1)
                or (filtered and (len(phrase)<18 or quantile(phrase,.9)<2*gate))
                or ("pcm_alignment" in result and onset-start < 100)):
            result["acoustic_reason"] = "声音过于平稳、过短或与播放尾音重叠"
            return
        source = "推定·问句波形与包络双重验证" if corroborated else "推定·问句后首段可分离语音"
    active = [i for i in range(onset//10,len(mic)) if mic[i]>=gate]
    if calibrated and onset-tail < hint-250:
        result["acoustic_reason"] = "检测到的声音明显早于同轮首播，不能确认归属"
        return
    if unsupported and any(b-a>150 and a-onset//10<50 for a,b in zip(active,active[1:])):
        # Never splice a later response onto a short initial sound. A strongly
        # modulated, voiced first phrase can establish only the first onset.
        if (recording_only and (reliable_alignment(result) or confidence >= .65)
                and voiced_head(media/"microphone.wav", mic, gate, start, onset)):
            result.update(first_audio_ms=onset-tail, acoustic_onset_ms=onset,
                          audio_source="推定·短语音首音复核" + ("（80 Hz 高通复核）" if filtered else ""),
                          recording_status="uncertain", recording_risk="multiple",
                          recording_reason="首段有声语音可定位，后续声音归属不明",
                          acoustic_reason="短语音仅计首音，不拼接后续声音")
            return
        result["acoustic_reason"] = "短促声音与后续回复相隔过久，无法确认首音"
        return
    if high_pass or filtered:
        if (high_pass or calibrated) and not -250 <= onset-tail-hint <= 1500:
            result["acoustic_reason"] = "高通复核的首音与输出时间不一致"
            return
        source += "（80 Hz 高通复核）"
    result.pop("acoustic_reason", None)
    result.update(first_audio_ms=onset-tail, audio_source=source)
    result.update(acoustic_onset_ms=onset,question_tail_ms=tail,alignment=confidence)
    if not disrupted(meta):
        result.update(recording_status="speech", recording_reason="已检出问句后的持续语音候选")
    if onset >= tail:
        result.update(_player_review(meta, events))
    if (len(active)>=25 and len(mic)-active[-1]>=50
            and all(b-a<=150 for a,b in zip(active,active[1:]))):
        result["acoustic_end_ms"] = (active[-1]+1)*10
        if _isolated_reply(meta, events, result, mic, gate):
            result["acoustic_clip_ready"] = True
    else:
        result["acoustic_reason"] = "首音已定位，回复尾界缺少静音或存在多段歧义"
        if unsupported and any(b-a > 150 for a,b in zip(active,active[1:])):
            result.update(recording_status="uncertain", recording_risk="multiple",
                          recording_reason="录音含多段分离的声音，回复归属不明")
    if linked:
        # MOS needs a clean tail too. Do not use a second, unlinked output.
        if (owned == {token(o) for o in outputs}
                and (meta.get("playback_end_confirmed")
                     or (meta.get("followup_device_state") or {}).get("playback") == "IDLE")):
            end = _linked_tail(mic, active, onset, gate)
            stamps = [o.get("output_ms") for o in review["outputs"]]
            bounds = meta.get("mic_start_device_bounds_ms")
            # One confirmed local output can corroborate a clean recording
            # without a calibrated clock. Never infer player drain this way.
            if (not bounds and len(outputs)==1 and len(stamps)==1
                    and end is not None and end==result.get("acoustic_end_ms")
                    and meta.get("playback_end_confirmed") and not meta.get("reply_interrupted")
                    and not meta.get("planned_interruption") and not meta.get("context_reset_at")
                    and not meta.get("barge_output") and _clean_phrase(result, mic, gate)):
                result["linked_clip_end_ms"] = end
                result.pop("acoustic_reason", None)
            if (end is not None and isinstance(bounds, list) and len(bounds)==2
                    and all(numeric(x) for x in bounds+stamps) and 0 <= bounds[1]-bounds[0] <= 1000
                    and end >= max(stamps)-bounds[1]-100):
                result["linked_clip_end_ms"] = end
                result.pop("acoustic_reason", None)
                # Measure from the verified phrase end only for a single near-gate
                # 10 ms tick followed by at least 200 ms of quiet. Keep the last
                # active frame for stronger, repeated or possibly cut-off sounds.
                quiet_ms = (len(mic)-active[-1]-1)*10
                trailing = [i for i in active if i*10 >= end]
                if len(trailing) == 1 and mic[trailing[0]] <= 1.25*gate and quiet_ms >= 200:
                    quiet_ms = len(mic)*10-end
                if _followup_drain(meta, events, quiet_ms):
                    result["local_drain_quiet_ms"] = quiet_ms
                elif quiet_ms >= 2000 and result.get("player_drained"):
                    result["player_drain_quiet_ms"] = quiet_ms


def device_intervals(meta, events):
    """Verify the SDK's reported intervals on its own clock, independent of the PC microphone."""
    from echo_eval.judge.dialogue_independent import window
    from echo_eval.judge.dialogue_links import device_ms, scope
    owner = meta.get("attribution") or {}
    # An unanswered question still has an independently measurable uplink.
    status = meta.get("match_status")
    if (status not in ("matched", "no_linked_output") or owner.get("status") == "uncertain"
            or owner.get("mixed_finals") or owner.get("reply_reassigned") or owner.get("reply_source_turns")
            or (meta.get("asr_ownership") or {}).get("inferred")):
        return {}
    turns = set(owner.get("asr_turns") or [])
    if meta.get("asr_turn"):
        turns.add(meta["asr_turn"])
    if len(turns) != 1:
        return {}
    turn = turns.pop()
    rows = window(meta, events)
    finals = [e for e in rows if e.get("event") == "ASR_FINAL" and e.get("turn") == turn
              and e.get("complete") and not e.get("capture_source") and e.get("text")]
    if not finals or any(device_ms(e) is None for e in finals):
        return {}
    first = min(finals, key=device_ms)
    key = scope(first)
    if not turn or not first.get("session_id") or not first.get("request_id") or any(scope(e) != key for e in finals):
        return {}
    result = {}

    def verify(name, start, end, basis):
        elapsed = end.get("latency_ms")
        a, b = device_ms(start), device_ms(end)
        if (end.get("basis") == basis and end.get("status") == "measured" and numeric(elapsed)
                and a is not None and b is not None and 0 <= elapsed and b >= a and abs(b-a-elapsed) <= 1):
            result[name] = round(elapsed, 1)

    sent = [e for e in events if e.get("event") == "AUDIO_FIRST_SENT" and scope(e) == key]
    texts = [e for e in rows if e.get("event") == "ASR_FIRST_TEXT" and e.get("turn") == turn and scope(e) == key]
    if (len(sent) == len(texts) == 1 and None not in key
            and not any(sent[0].get(k) for k in ("gap", "suppressed", "interrupted"))):
        verify("sdk_asr_ms", sent[0], texts[0], "first_audio_sent_to_first_asr_text")
    if status != "matched":
        return result
    outputs = [e for e in rows if e.get("event") == "TTS_FIRST_OUTPUT" and e.get("request_turn") == turn
               and scope(e) == key]
    if len(outputs) == 1:
        verify("sdk_output_ms", first, outputs[0], "asr_final_to_first_output")
    return result


def _waveform_review(directory, meta, events, result):
    """Keep cross-checks outside the scored timing fields and QA decisions."""
    from echo_eval.judge import dialogue_asr_tail, dialogue_qa, dialogue_waveform
    owner = meta.get("attribution") or {}
    outputs = owner.get("outputs") or []
    need_marks = result.get("question_tail_ms") is None
    need_sound = (result.get("first_audio_ms") is None and meta.get("match_status") == "matched"
                  and meta.get("tts_first_output") and len(outputs) == 1)
    if (not (need_marks or need_sound) or not _local_reply_allowed(meta) or meta.get("noise_mix")
            or not meta.get("asr_text") or meta.get("asr_ownership")
            or meta.get("match_status") not in ("matched", "no_linked_output")
            or owner.get("status") == "uncertain" or owner.get("mixed_finals")
            or not meta.get("speech_offset_ms") or meta.get("speech_onset_ms") is None):
        return
    media = directory/"steps" if (directory/"steps").is_dir() else directory
    candidate = dialogue_waveform.locate(media, meta)
    if not need_marks:
        if abs(candidate["question_tail_ms"] - result["question_tail_ms"]) > 30:
            return
        candidate["question_tail_ms"] = result["question_tail_ms"]
    if result.get("asr_first_ms") is None:
        _measure_first_text(meta, events, candidate)
        if candidate.get("asr_event") == "ASR_FINAL":
            candidate.pop("asr_first_ms", None)
    if need_marks:
        tail = dialogue_asr_tail.measure(meta, events, candidate)
        candidate["tail_status"] = tail["status"]
        if tail["status"] == "有效":
            candidate["asr_tail_ms"] = tail["raw_ms"]
    result["waveform_review"] = candidate
    if not need_sound:
        return
    # Do not isolate one segment when another voice may be audible.
    pos = meta.get("question_event_index")
    if type(pos) is not int or pos < 0:
        return
    observed = [e for e in events[pos:] if e.get("event") == "TTS_FIRST_OUTPUT"]
    if len(observed) != 1 or any(observed[0].get(k) for k in ("interrupted", "gap", "suppressed")):
        return
    dialogue_qa.segments(meta, events, candidate)
    delta = candidate.get("tail_to_output_ms")
    if not need_marks:
        candidate.pop("tail_to_output_ms", None)
        candidate.pop("tail_to_final_ms", None)
    if delta is None or delta < 0:
        return
    tail = candidate["question_tail_ms"]
    path = media/"microphone.wav"
    for high_pass in (False, True):
        levels, _ = read_levels(path, high_pass=high_pass)
        onset = _first_reply_onset(path, levels, tail)
        if onset is None or not 0 <= onset-tail-delta <= 1200:
            continue
        candidate.update(first_audio_ms=onset-tail, acoustic_onset_ms=onset,
                         output_to_audio_ms=onset-tail-delta, high_pass=high_pass)
        # A candidate alone cannot unlock MOS. Check that the only owned output
        # was played through and the recording has its own clear end boundary.
        if (meta.get("playback_end_confirmed") and not meta.get("reply_interrupted")
                and not meta.get("planned_interruption") and not meta.get("context_reset_at")
                and not meta.get("barge_output")):
            gate = max(18., quantile(levels, .15)*4)
            active = [i for i in range(onset//10,len(levels)) if levels[i] >= gate]
            end = _linked_tail(levels, active, onset, gate)
            if end and len(levels)*10-end >= 500:
                candidate["linked_clip_end_ms"] = end
        break


def turn_timing(directory, meta, events):
    # ASR, raw and high-pass checks share the exact same PCM for this turn.
    # Never cache paths across replays: a recording may have been replaced.
    pcm_lag = lru_cache(maxsize=1)(acoustic_lag)
    result = _linked_timing(directory,meta,events,pcm_lag)
    result.update(device_intervals(meta, events))
    offsets = {e["clock_offset_ms"] for e in events if type(e.get("clock_offset_ms")) is int}
    if len(offsets) == 1:
        result["clock_offset_ms"] = offsets.pop()
    if result.get("first_audio_ms") is not None:
        result.setdefault("audio_source",result.get("source") or "日志辅助录音定位")
        result.update(recording_status="speech", recording_reason="已有人工听标或校验通过的录音首音")
    # Preserve a human mark or a digest-verified offline measurement only.
    if result.get("first_audio_ms") is None:
        try:
            independent_audio(directory,meta,events,result,pcm_lag=pcm_lag)
        except (OSError,EOFError,wave.Error):
            result["acoustic_reason"] = "问句或现场录音缺失或格式异常"
            result["recording_status"] = "unavailable"
        except ValueError as exc:
            result["acoustic_reason"] = str(exc)
        bounds = meta.get("mic_start_device_bounds_ms")
        if (result.get("pcm_alignment") and meta.get("match_status") not in ("empty_asr","no_asr")
                and result.get("asr_first_ms") is None
                and isinstance(bounds, list) and len(bounds) == 2 and all(numeric(t) for t in bounds)
                and 0 <= bounds[1]-bounds[0] <= 1000):
            _measure_first_text(meta, events, result)
    if (result.get("first_audio_ms") is None and meta.get("match_status") == "matched"
            and meta.get("tts_first_output") and (meta.get("attribution") or {}).get("outputs")
            and (meta.get("attribution") or {}).get("status") != "uncertain"
            and not (meta.get("asr_ownership") or {}).get("inferred")):
        retry = {}
        try:
            independent_audio(directory, meta, events, retry, high_pass=True,pcm_lag=pcm_lag)
        except (OSError, ValueError, EOFError, wave.Error):
            pass
        if retry.get("first_audio_ms") is not None:
            result.pop("acoustic_reason", None)
            result.pop("recording_risk", None)
            result.update(retry)
            if result.get("asr_first_ms") is None:
                _measure_first_text(meta, events, result)
                if result.get("asr_first_ms") is not None:
                    result["asr_high_pass"] = True
    try:
        _waveform_review(directory, meta, events, result)
    except (OSError, ValueError, EOFError, wave.Error, TypeError, KeyError, OverflowError):
        # A missing or unsupported recording must not discard event timings.
        pass
    result.setdefault("observed_ms", None)
    result.setdefault("recording_status", "uncertain" if meta.get("question_playback_completed") else "unavailable")
    result.setdefault("recording_reason", "录音窗口可能受打断或截断影响" if disrupted(meta)
                      else result.get("acoustic_reason") or "本轮缺少可核实的录音边界")
    return result
