"""Distinguish a stop at natural session teardown from a mid-reply interruption."""
from datetime import datetime
from math import isfinite

from echo_eval.judge.dialogue_links import device_ms, scope
from echo_eval.runner.dialogue_text import joined_parts
from echo_eval.runner.voice_followup import logcat_wall_ms

# These are bounds on an ambiguous teardown signal, never proof of playback.
FINISH_SKEW_MS = 500
MIN_IDLE_SECONDS = 5
TRACK_PROGRESS = "S50 音轨播放位置前进"
REVIEW = "已记录本轮首播，停播发生在会话收尾时，播完待复核"


def _at_session_end(meta, events, output, stop):
    close = meta.get("session_close") or {}
    wake = meta.get("wake_event") or {}
    pid = wake.get("device_pid")
    idle = meta.get("idle_at_decision_seconds")
    if (meta.get("recording_end_reason") != "session_finished" or close.get("ok") is not True
            or close.get("status") != "会话已自然结束" or meta.get("device_session_stop")
            or not meta.get("question_playback_completed") or not meta.get("tts_first_output")
            or meta.get("match_status") != "matched" or meta.get("reply_interrupted")
            or meta.get("planned_interruption") or meta.get("barge_output") or meta.get("barge")
            or meta.get("context_reset_at") or type(idle) not in (int, float)
            or not isfinite(idle) or idle < MIN_IDLE_SECONDS
            or type(pid) is not int or stop.get("device_pid") != pid
            or any(wake.get(k) != output.get(k) for k in ("run", "request_id", "generation"))
            or stop.get("origin") != "cloud_playback_stop" or type(stop.get("interrupt_sequence")) is not int):
        return False

    boundary = meta.get("question_event_index")
    if type(boundary) is not int or not 0 <= boundary < len(events):
        return False
    window = events[boundary:]
    finished = [e for e in window if e.get("event") == "round_finished"]
    if len(finished) != 1 or finished[0].get("device_pid") != pid:
        return False
    attempts = [e.get("attempt") for e in events[:boundary] if e.get("event") == "wake_attempt"
                and e.get("device_pid") == pid]
    if output not in window or stop not in window or (attempts and attempts[-1] != finished[0].get("attempt")):
        return False
    requests = []
    last_tts = device_ms(output)
    if last_tts is None:
        return False
    for e in window:
        name = e.get("event", "")
        if (name in ("WAKE_ACCEPTED", "WAKE_DETECTED", "WAKE_REQUESTED", "wake_attempt")
                or e.get("interrupted") or e.get("gap")):
            return False
        if not name.startswith(("ASR_", "TTS_", "INTERRUPT_")):
            continue
        seq = e.get("record_seq")
        if type(seq) is not int or scope(e) != scope(output) or e.get("device_pid", pid) != pid:
            return False
        if seq <= output["record_seq"]:
            continue
        if name.startswith("ASR_") or seq > stop["record_seq"]:
            return False
        if name.startswith("TTS_"):
            stamp = device_ms(e)
            if stamp is None:
                return False
            last_tts = max(last_tts, stamp)
        if name == "INTERRUPT_REQUESTED":
            requests.append(e)
        elif name.startswith("INTERRUPT_") and e is not stop:
            return False
        if name == "TTS_FIRST_OUTPUT" and e.get("request_turn") not in (None, "", output.get("request_turn")):
            return False
    if len(requests) != 1:
        return False
    request = requests[0]
    if (request.get("origin") != stop["origin"] or request.get("interrupt_sequence") != stop["interrupt_sequence"]
            or request["record_seq"] >= stop["record_seq"]):
        return False
    asked, stopped = map(device_ms, (request, stop))
    if (None in (asked, stopped) or asked - last_tts < MIN_IDLE_SECONDS * 1000
            or not 0 <= stopped - asked <= FINISH_SKEW_MS):
        return False
    try:
        zone = datetime.strptime(stop["time"], "%Y-%m-%d %H:%M:%S.%f %z").tzinfo
        end = logcat_wall_ms(finished[0]["log_time"], stopped, zone)
    except (ValueError, TypeError, KeyError, OSError, OverflowError):
        return False
    return abs(end - stopped) <= FINISH_SKEW_MS


def stop_kind(meta, events):
    """Use the last owned output, not an earlier stop from the same session."""
    owner = meta.get("attribution") or {}
    outputs = [o for o in owner.get("outputs", []) if o.get("source_turn") == meta.get("turn")
               and type(o.get("record_seq")) is int]
    if not outputs:
        return None
    last = max(outputs, key=lambda o: o["record_seq"])
    found = [e for e in events if e.get("event") == "TTS_FIRST_OUTPUT" and None not in scope(e)
             and e.get("session_id") == last.get("session_id") and e.get("record_seq") == last["record_seq"]
             and e.get("output_epoch") == last.get("output_epoch")]
    if len(found) != 1:
        return None
    stops = [e for e in events if e.get("event") == "INTERRUPT_STOPPED" and e.get("confirmed") is True
             and scope(e) == scope(found[0]) and type(e.get("record_seq")) is int
             and e["record_seq"] > last["record_seq"]]
    if not stops:
        return None
    if len(stops) == 1 and _at_session_end(meta, events, found[0], stops[0]):
        return "session_end"
    return "interrupted"


def _received_and_started(window, output):
    """A short answer may finish before the first track-position poll."""
    audio = [e for e in window if e.get("event") == "TTS_FIRST_AUDIO"]
    if len(audio) != 1:
        return False
    packet = audio[0]
    start, first = device_ms(packet), device_ms(output)
    return (packet.get("direction") == "RX" and type(packet.get("payload_bytes")) is int
            and packet["payload_bytes"] > 0 and not packet.get("suppressed")
            and type(packet.get("media_sequence")) is int
            and packet["media_sequence"] == output.get("media_sequence")
            and packet["record_seq"] < output["record_seq"]
            and start is not None and first is not None and 0 <= first - start <= 1000)


def review_session_end(meta, events):
    """Record actual output separately from proof that the entire answer played."""
    if meta.get("outcome") != "playback_end_unconfirmed" or stop_kind(meta, events) != "session_end":
        return
    owner = meta.get("attribution") or {}
    turn = meta.get("asr_turn")
    links = owner.get("outputs") or []
    if (not turn or owner.get("status") != "window" or owner.get("asr_turns") != [turn]
            or owner.get("reply_reassigned") or owner.get("mixed_finals") or owner.get("reply_source_turns")
            or (meta.get("asr_ownership") or {}).get("inferred")
            or len(links) != 1 or links[0].get("asr_turn") != turn
            or not meta.get("asr_text") or len(meta.get("playback_player_ids") or []) != 1):
        return
    window = events[meta["question_event_index"]:]
    outputs = [e for e in window if e.get("event") == "TTS_FIRST_OUTPUT"]
    first = outputs[0]
    finals = [e for e in window if e.get("event") == "ASR_FINAL"]
    if (first.get("record_seq") != links[0]["record_seq"] or first.get("request_turn") != turn
            or first.get("utterance") is None or first.get("suppressed")
            or not finals or any(e.get("turn") != turn for e in finals)
            or not any(e.get("complete") and e.get("text") and not e.get("suppressed")
                       and e.get("utterance") == first["utterance"] for e in finals)):
        return
    # A single answer can have a short introduction and a second output epoch.
    # Do not grant another speaker, a new caption, or a later output the same credit.
    subtitles = [e for e in window if e.get("event") == "TTS_TEXT"]
    final = [e for e in subtitles if e.get("complete") is True]
    text = joined_parts(final)
    if (not text or text != meta.get("reply_text") or not final[0].get("turn")
            or any(e.get("suppressed") or e.get("utterance") != first["utterance"]
                   or e.get("turn") != final[0]["turn"] for e in subtitles)
            or len(outputs) > 2 or any(e.get("suppressed") for e in outputs)
            or (len(outputs) == 2 and (
                type(first.get("output_epoch")) is not int or outputs[1].get("output_epoch") != first["output_epoch"] + 1
                or not first["record_seq"] < outputs[1]["record_seq"] < final[0]["record_seq"]))):
        return
    advanced = meta.get("last_progress_source") == TRACK_PROGRESS
    if not advanced and not (len(outputs) == 1 and meta.get("last_progress_source") == "TTS_FIRST_OUTPUT"
                             and meta.get("audio_in_window") and _received_and_started(window, first)):
        return
    # Preserve execution_outcome and window_result for audit. A logged output
    # alone never supplies playback_end_confirmed or a successful QA result.
    meta.update(outcome="reply_output_logged", note=REVIEW)
    proof = meta.get("terminal_drain") or {}
    last = outputs[-1]
    if (advanced and type(last.get("output_epoch")) is int and proof.get("output_seq") == last["record_seq"]
            and proof.get("epoch") == last["output_epoch"] and type(proof.get("stable_ms")) is int
            and proof["stable_ms"] >= MIN_IDLE_SECONDS * 1000 and proof.get("positions")
            and proof.get("last_seq") == max(e["record_seq"] for e in window
                if e.get("event", "").startswith(("ASR_", "TTS_")))):
        meta.update(playback_end_confirmed=True, note="会话自然结束前，已推进的音轨持续排空且无新播报")
