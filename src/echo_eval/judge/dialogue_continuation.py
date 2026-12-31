"""Bound a first phrase before a later, unlabelled playback cycle.

This does not assign any unlabelled event to the response. Only the first,
already-owned cycle can supply audio; never use it to infer completion.
"""
from __future__ import annotations

from math import isfinite

from echo_eval.judge.dialogue_links import device_ms, scope


def first_window(meta, rows, outputs, valid):
    """Return conservative microphone-time limits, or None for a conflict."""
    owner = meta.get("attribution") or {}
    owned = owner.get("outputs") or []
    if (len(outputs) < 2 or len(owned) != 1 or meta.get("context_reset_at")
            or owner.get("status") != "window" or not meta.get("turn")
            or meta.get("match_status") != "matched" or not meta.get("tts_first_output")):
        return None
    link, first = owned[0], outputs[0]
    turn = first.get("request_turn")
    if (not turn or turn != link.get("asr_turn") or turn not in (owner.get("asr_turns") or [])
            or link.get("source_turn") != meta["turn"] or None in scope(first)
            or any(first.get(k) != link.get(k) for k in ("session_id", "record_seq", "output_epoch"))):
        return None
    # Several revisions can precede playback. Check the exact linked revision,
    # not the latest transcript on the device.
    finals = [e for e in valid if e.get("event") == "ASR_FINAL" and scope(e) == scope(first)
              and e.get("turn") == turn and e.get("complete") and e.get("text")
              and e.get("record_seq") == link.get("asr_record_seq") and not e.get("capture_source")]
    if len(finals) != 1 or type(finals[0].get("record_seq")) is not int:
        return None
    seq, epoch, stamp = finals[0]["record_seq"], -1, device_ms(finals[0])
    if stamp is None or rows.index(finals[0]) >= rows.index(first):
        return None
    for i, event in enumerate(outputs):
        if (event not in valid or scope(event) != scope(first) or event.get("capture_source")
                or type(event.get("output_epoch")) is not int or event["output_epoch"] <= epoch
                or type(event.get("record_seq")) is not int or event["record_seq"] <= seq
                or (i and (event.get("request_turn") not in (None, "")
                            or event.get("reason") != "asr_final_not_observed"))):
            return None
        ms = device_ms(event)
        if ms is None or ms <= stamp:
            return None
        epoch, seq, stamp = event["output_epoch"], event["record_seq"], ms
    # Also reject a new audio stream or recognition hidden among progress rows.
    if any(e.get("event", "").startswith("ASR_") or e.get("event") == "TTS_FIRST_AUDIO"
           or e.get("afterAudioClosed") or e.get("suppressed") for e in rows[rows.index(first)+1:]):
        return None
    bounds = meta.get("mic_start_device_bounds_ms")
    if (not isinstance(bounds, list) or len(bounds) != 2
            or not all(type(x) in (int, float) and isfinite(x) for x in bounds)
            or not 0 <= bounds[1] - bounds[0] <= 250 or device_ms(first) != link.get("output_ms")):
        return None
    # Validate the onset against the whole clock interval. Never trim speech
    # to meet the limit. Keep the end clear of the earliest possible next cycle.
    return (device_ms(first) - bounds[0] - 250, device_ms(first) - bounds[1] + 1500,
            int(device_ms(outputs[1]) - bounds[1] - 120))
