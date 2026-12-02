"""Correlate S50 SecPerf events with the utterances dispatched by a test case."""
from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import unquote_plus


_FIELD = re.compile(r"(?:^|\s)([A-Za-z]\w*)=(\S+)")
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_ONE_MICROSECOND = timedelta(microseconds=1)


def _read_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return timestamp.astimezone(timezone.utc) if timestamp.tzinfo is not None else None


def _epoch_ms(time: datetime) -> int:
    return ((time - _EPOCH) // _ONE_MICROSECOND) // 1000


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold().strip().rstrip(".。!！?？")
    return re.sub(r"[\s,，、。!！?？]", "", text)


def _target_actions(events: list[tuple[int, dict[str, str]]]) -> list[tuple[int, str, str]]:
    plan = ""
    actions = []
    for epoch_ms, fields in events:
        stage, event = fields.get("stage"), fields.get("event")
        if stage == "CONTROL":
            if event == "START":
                plan = fields.get("plan", "")
            elif event == "END":
                plan = ""
        elif stage == "ACTION" and event == "START":
            action = fields.get("action", "")
            # direct_ screenshots prepare cloud fallback. A screenshot matched
            # as an explicit turn_ operation can itself be the target action.
            if action and (action != "gui_screenshot" or plan.startswith("turn_")):
                actions.append((epoch_ms, action, plan))
    return actions


def summarize_secperf(
    raw: str,
    steps: list[dict[str, Any]],
    *,
    text_mode: bool,
    enabled: bool,
    window_sec: float,
    read_error: str = "",
) -> dict[str, Any]:
    """Set step latency evidence and return the case summary, with UTC instants."""
    before_key = "broadcast_started_at" if text_mode else "play_started_at"
    start_key = "latency_started_at" if text_mode else "play_ended_at"
    inputs = [_read_time(step.get(before_key)) for step in steps]
    floor = _epoch_ms(first) if (first := next((value for value in inputs if value), None)) else 0
    traces: dict[str, list[tuple[int, dict[str, str]]]] = defaultdict(list)
    entries: dict[str, list[tuple[int, str]]] = defaultdict(list)
    for line in raw.splitlines():
        fields = dict(_FIELD.findall(line))
        trace = fields.get("trace")
        if not trace or trace == "-" or not fields.get("epochMs", "").isdigit():
            continue
        epoch_ms = int(fields["epochMs"])
        if epoch_ms < floor:
            continue
        traces[trace].append((epoch_ms, fields))
        if fields.get("stage") == "ASR" and fields.get("event") == "ENTRY":
            request_id = fields.get("requestId", "")
            if not request_id or request_id.startswith("adb-asr-") == text_mode:
                key = _normalize(unquote_plus(fields.get("text", "")))
                entries[key].append((epoch_ms, trace))

    utterances = []
    measured = []
    used_traces = set()
    for i, step in enumerate(steps):
        input_at, start = inputs[i], _read_time(step.get(start_key))
        next_input = inputs[i + 1] if i + 1 < len(inputs) else None
        row: dict[str, Any] = {
            "mode": "secperf",
            "status": "no_trace",
            "start_at": start.isoformat() if start else None,
            "action_started_at": None,
            "latency_sec": None,
            "actual_path": None,
        }
        if read_error:
            row.update(status="log_unavailable", error=read_error)
        elif input_at and start and start >= input_at:
            stop_at = _epoch_ms(start) + int(1000 * max(window_sec, float(step.get("wait_sec") or 0))) + 1
            if next_input:
                stop_at = min(stop_at, _epoch_ms(next_input))
            input_ms = _epoch_ms(input_at)
            candidates = {
                trace for epoch_ms, trace in entries[_normalize(step["text"])]
                if input_ms <= epoch_ms < stop_at and trace not in used_traces
            }
            if len(candidates) == 1:
                trace = candidates.pop()
                used_traces.add(trace)
                # Cloud replies can arrive after the next utterance was sent.
                # The trace, rather than the next input boundary, owns its actions.
                actions = _target_actions(sorted(traces[trace], key=lambda item: item[0]))
                row.update(trace=trace, status="no_action")
                if actions:
                    epoch_ms, action, plan = actions[0]
                    end = _EPOCH + timedelta(milliseconds=epoch_ms)
                    path = "slow" if any(p.startswith("cloud_") for _, _, p in actions) else (
                        "fast" if plan.startswith("turn_") else None
                    )
                    row.update(action_started_at=end.isoformat(), action=action, plan=plan, actual_path=path)
                    elapsed = (end - start).total_seconds()
                    row.update(
                        status=("action_before_start" if elapsed < 0 else "measured") if enabled else "skipped",
                        latency_sec=elapsed if enabled else None,
                    )
                    if enabled and elapsed >= 0:
                        measured.append(elapsed)
            elif candidates:
                row["status"] = "ambiguous_trace"
        else:
            row["status"] = "invalid_clock"

        step["latency"] = row
        utterances.append({"index": step["index"], "text": step["text"], **row})

    return {
        "enabled": enabled,
        "mode": "secperf",
        "start_event": "text_broadcast_return" if text_mode else "voice_playback_end",
        "total": len(utterances),
        "measured": len(measured),
        "no_action": sum(row["status"] == "no_action" for row in utterances),
        "mean_sec": round(sum(measured) / len(measured), 6) if measured else None,
        "utterances": utterances,
    }
