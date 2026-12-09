"""Correlate S50 SecPerf events with the utterances dispatched by a test case."""
from __future__ import annotations

import re
import unicodedata
from bisect import bisect_left
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import unquote_plus


_FIELD = re.compile(r"(?:^|\s)([A-Za-z]\w*)=(\[[^\]]*\]|\S+)")
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_ONE_MICROSECOND = timedelta(microseconds=1)
_LOCAL_PLANS = ("turn_", "plan_is_")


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
            # Preparation screenshots use separate plans. A screenshot matched
            # by a local intent rule can itself be the target action.
            if action and (action != "gui_screenshot" or plan.startswith(_LOCAL_PLANS)):
                actions.append((epoch_ms, action, plan))
    return actions


def _is_intent_start(fields: dict[str, str]) -> bool:
    return fields.get("stage") == "INTENT" and fields.get("event") == "START"


def _has_cloud_reply(events: list[tuple[int, dict[str, str]]], action_ms: int) -> bool:
    cloud = [fields for ms, fields in events if ms < action_ms and fields.get("stage") == "CLOUD"]
    assignments = [
        i for i, fields in enumerate(cloud)
        if fields.get("event") == "TX_WRITTEN" and fields.get("messageType") == "TaskAssignment"
    ]
    if len(assignments) != 1:
        return False
    i = assignments[0]
    session = cloud[i].get("clientSessionId")
    screenshot = cloud[i].get("fileUUID")
    if not session or session == "-" or not screenshot or screenshot == "-":
        return False
    uploaded = any(
        fields.get("event") == "SCREENSHOT_UPLOAD_OK"
        and fields.get("clientSessionId") == session and fields.get("fileUUID") == screenshot
        for fields in cloud[:i]
    )
    replies = [
        fields for fields in cloud[i + 1:]
        if fields.get("event") == "RX_RECEIVED" and fields.get("messageType") == "UserOutput"
        and fields.get("streamStatus") == "Completed"
    ]
    return uploaded and len(replies) == 1 and replies[0].get("clientSessionId") == session


def _match_compact_step(
    events: list[tuple[int, dict[str, str]]], intent_deadline: int, text: str,
) -> tuple[dict[str, Any], list[tuple[int, str, str]]]:
    intent_indices = [
        i for i, (ms, fields) in enumerate(events)
        if ms < intent_deadline and _is_intent_start(fields)
    ]
    if len(intent_indices) > 1:
        return {"status": "ambiguous_trace"}, []
    if not intent_indices:
        return {}, []
    intent_index = intent_indices[0]
    intent_ms, intent = events[intent_index]
    # Android's String.length() counts UTF-16 code units.
    if intent.get("textLen") != str(len(text.encode("utf-16-le")) // 2):
        return {}, []

    result = {
        "status": "no_action",
        "match_source": "intent_window",
        "intent_started_at": (_EPOCH + timedelta(milliseconds=intent_ms)).isoformat(),
    }
    # A later intent can start outside the text broadcast bracket but within
    # this observation window. Its actions must never fill this utterance.
    next_intent = next(
        (i for i in range(intent_index + 1, len(events)) if _is_intent_start(events[i][1])),
        len(events),
    )
    following = events[intent_index + 1:next_intent]
    control_thread = intent.get("thread")
    local_events = [(ms, fields) for ms, fields in following if fields.get("thread") == control_thread]
    intent_end = next(
        (i for i, (_, fields) in enumerate(local_events)
         if fields.get("stage") == "INTENT" and fields.get("event") == "END"),
        None,
    )
    if intent_end is None:
        return result, []
    resolved = local_events[intent_end][1]
    resolved_actions = {action.strip() for action in resolved.get("actions", "").strip("[]").split(",")}
    actions = _target_actions(local_events[intent_end + 1:])
    cloud = next((action for action in actions if action[2].startswith("cloud_")), None)
    verified_cloud = cloud if cloud and _has_cloud_reply(following, cloud[0]) else None
    # A single utterance can execute a local command and then use the cloud
    # for its remaining intent. Keep the log order of the accepted actions.
    return result, [
        action for action in actions
        if action == verified_cloud or (
            action[2].startswith(_LOCAL_PLANS)
            and resolved.get("matched") == "true" and action[1] in resolved_actions
        )
    ]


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
    start_event = "text_broadcast_start" if text_mode else "voice_playback_end"
    inputs = [_read_time(step.get(before_key)) for step in steps]
    floor = _epoch_ms(first) if (first := next((value for value in inputs if value), None)) else 0
    traces: dict[str, list[tuple[int, dict[str, str]]]] = defaultdict(list)
    entries: dict[str, list[tuple[int, str]]] = defaultdict(list)
    compact_events: list[tuple[int, dict[str, str]]] = []
    for line in raw.splitlines():
        fields = dict(_FIELD.findall(line))
        if not fields.get("epochMs", "").isdigit():
            continue
        epoch_ms = int(fields["epochMs"])
        if epoch_ms < floor:
            continue
        trace = fields.get("trace")
        if not trace or trace == "-":
            if fields.get("stage") in {"INTENT", "CONTROL", "ACTION", "CLOUD"}:
                compact_events.append((epoch_ms, fields))
            continue
        traces[trace].append((epoch_ms, fields))
        if fields.get("stage") == "ASR" and fields.get("event") == "ENTRY":
            request_id = fields.get("requestId", "")
            if not request_id or request_id.startswith("adb-asr-") == text_mode:
                key = _normalize(unquote_plus(fields.get("text", "")))
                entries[key].append((epoch_ms, trace))

    compact_events.sort(key=lambda item: item[0])
    compact_times = [ms for ms, _ in compact_events]
    utterances = []
    measured = []
    used_traces = set()
    for i, step in enumerate(steps):
        input_at = inputs[i]
        if text_mode:
            start = input_at
            # Keep the end of the broadcast as the log-correlation bracket and
            # observation-window origin. Older timelines stored it as the start.
            observation_start = _read_time(step.get("broadcast_returned_at") or step.get("latency_started_at"))
        else:
            start = observation_start = _read_time(step.get("play_ended_at"))
        next_input = inputs[i + 1] if i + 1 < len(inputs) else None
        row: dict[str, Any] = {
            "mode": "secperf",
            "status": "no_trace",
            "start_event": start_event,
            "start_at": start.isoformat() if start else None,
            "action_started_at": None,
            "latency_sec": None,
            "actual_path": None,
        }
        if read_error:
            row.update(status="log_unavailable", error=read_error)
        elif input_at and start and observation_start and observation_start >= input_at:
            observation_ms = _epoch_ms(observation_start)
            stop_at = observation_ms + int(1000 * max(window_sec, float(step.get("wait_sec") or 0))) + 1
            if next_input:
                stop_at = min(stop_at, _epoch_ms(next_input))
            input_ms = _epoch_ms(input_at)
            candidates = {
                trace for epoch_ms, trace in entries[_normalize(step["text"])]
                if input_ms <= epoch_ms < stop_at and trace not in used_traces
            }
            actions = []
            if len(candidates) == 1:
                trace = candidates.pop()
                used_traces.add(trace)
                # Cloud replies can arrive after the next utterance was sent.
                # The trace, rather than the next input boundary, owns its actions.
                actions = _target_actions(sorted(traces[trace], key=lambda item: item[0]))
                row.update(trace=trace, status="no_action")
            elif candidates:
                row["status"] = "ambiguous_trace"
            elif compact_events:
                first = bisect_left(compact_times, input_ms)
                last = bisect_left(compact_times, stop_at)
                bracket_end = observation_ms + 1 if text_mode else stop_at
                evidence, actions = _match_compact_step(compact_events[first:last], bracket_end, step["text"])
                row.update(evidence)

            if actions:
                epoch_ms, action, plan = actions[0]
                end = _EPOCH + timedelta(milliseconds=epoch_ms)
                path = "slow" if any(p.startswith("cloud_") for _, _, p in actions) else (
                    "fast" if plan.startswith(_LOCAL_PLANS) else None
                )
                row.update(action_started_at=end.isoformat(), action=action, plan=plan, actual_path=path)
                elapsed = (end - start).total_seconds()
                row.update(
                    status=("action_before_start" if elapsed < 0 else "measured") if enabled else "skipped",
                    latency_sec=elapsed if enabled else None,
                )
                if enabled and elapsed >= 0:
                    measured.append(elapsed)
        else:
            row["status"] = "invalid_clock"

        step["latency"] = row
        utterances.append({"index": step["index"], "text": step["text"], **row})

    return {
        "enabled": enabled,
        "mode": "secperf",
        "start_event": start_event,
        "total": len(utterances),
        "measured": len(measured),
        "no_action": sum(row["status"] == "no_action" for row in utterances),
        "mean_sec": round(sum(measured) / len(measured), 6) if measured else None,
        "utterances": utterances,
    }
