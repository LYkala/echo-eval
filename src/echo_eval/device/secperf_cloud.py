"""Read the cloud stages of one correlated S50 SecPerf utterance."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any


SecPerfEvent = tuple[int, dict[str, str]]
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_UPLOAD_EVENTS = {
    "SCREENSHOT_UPLOAD_OK": "uploaded",
    "SCREENSHOT_UPLOAD_FAILED": "failed",
    "SCREENSHOT_UPLOAD_NOT_STARTED": "not_started",
}
_BUSINESS_REPLIES = {"UserOutput", "TaskStatusReport"}


def _time(ms: int) -> str:
    return (_EPOCH + timedelta(milliseconds=ms)).isoformat()


def _identifier(value: str | None) -> str | None:
    return value if value and value != "-" else None


def _task_assignment(fields: dict[str, str]) -> bool:
    return fields.get("event") == "TX_WRITTEN" and fields.get("messageType") == "TaskAssignment"


def _business_reply(fields: dict[str, str]) -> bool:
    return fields.get("event") == "RX_RECEIVED" and fields.get("messageType") in _BUSINESS_REPLIES


def _summary(session_status: str) -> dict[str, Any]:
    return {
        "session_status": session_status,
        "screenshot_status": "not_observed",
        "request_status": "not_observed",
        "reply_status": "not_observed",
        "execution_status": "not_observed",
    }


def _cloud_execution(
    events: list[SecPerfEvent],
    plan_events: dict[str, list[int]],
    session: str | None,
    request_index: int | None,
    traced: bool,
) -> tuple[str | None, str | None]:
    explicit = [
        plan for plan, indices in plan_events.items()
        if session and {_identifier(events[i][1].get("clientSessionId")) for i in indices} - {None} == {session}
    ]
    if len(explicit) == 1:
        return explicit[0], "session_id"
    if len(plan_events) != 1:
        return None, None
    plan, indices = next(iter(plan_events.items()))
    if any(
        (event_session := _identifier(events[i][1].get("clientSessionId"))) and event_session != session
        for i in indices
    ):
        return None, None
    if traced:
        return plan, "trace"
    if not session or request_index is None:
        return None, None
    start = next((i for i in indices if events[i][1].get("event") == "START"), None)
    if start is None or start <= request_index:
        return None, None
    # Compact logs do not put the session ID on CONTROL. Only associate a
    # single cloud plan with a single completed reply before its START.
    completed = [
        fields for _, fields in events[request_index + 1:start]
        if fields.get("stage") == "CLOUD" and fields.get("event") == "RX_RECEIVED"
        and fields.get("messageType") == "UserOutput" and fields.get("streamStatus") == "Completed"
    ]
    if len(completed) == 1 and completed[0].get("clientSessionId") == session:
        return plan, "window"
    return None, None


def summarize_cloud(
    events: list[SecPerfEvent], *, traced: bool = False, later_replies: tuple[SecPerfEvent, ...] = (),
) -> tuple[dict[str, Any] | None, str | None]:
    """Return evidence and the associated cloud plan, when either is observed."""
    uploads: list[int] = []
    requests: list[int] = []
    unavailable: int | None = None
    plans: dict[str, list[int]] = {}
    for i, (_, fields) in enumerate(events):
        stage, event, plan = fields.get("stage"), fields.get("event"), fields.get("plan", "")
        if stage == "CLOUD":
            if event in _UPLOAD_EVENTS:
                uploads.append(i)
            elif _task_assignment(fields):
                requests.append(i)
            elif event == "SESSION_UNAVAILABLE":
                unavailable = i
        elif stage == "CONTROL" and plan.startswith("cloud_") and event in ("START", "END"):
            plans.setdefault(plan, []).append(i)

    seeds = uploads + requests
    sessions = {
        session for i in seeds if (session := _identifier(events[i][1].get("clientSessionId")))
    }
    if len(sessions) > 1:
        return _summary("ambiguous"), None
    if not sessions and unavailable is not None and not seeds and not (traced and plans):
        return {**_summary("unavailable"), "observed_at": _time(events[unavailable][0])}, None
    if not seeds and not (traced and plans):
        return None, None

    session = next(iter(sessions), None)
    evidence = _summary("matched" if session else "unconfirmed")
    request_index = None
    if session:
        evidence["client_session_id"] = session
        session_requests = [i for i in requests if events[i][1].get("clientSessionId") == session]
        request_index = session_requests[-1] if session_requests else None
        session_uploads = [i for i in uploads if events[i][1].get("clientSessionId") == session]

        attached = None
        matching_upload = None
        if request_index is not None:
            request_ms, request = events[request_index]
            file_reference = request.get("fileUUID")
            attached = _identifier(file_reference)
            matching_upload = next((
                i for i in reversed(session_uploads) if i < request_index and attached
                and events[i][1].get("event") == "SCREENSHOT_UPLOAD_OK"
                and events[i][1].get("fileUUID") == attached
            ), None)
            evidence["request_at"] = _time(request_ms)
            evidence["request_status"] = (
                "sent_with_image" if matching_upload is not None
                else "sent_without_image" if file_reference == "-"
                else "sent_image_unverified"
            )
            if attached:
                evidence["request_file_uuid"] = attached

        if session_uploads:
            preceding_uploads = [i for i in session_uploads if request_index is None or i < request_index]
            upload_index = matching_upload if matching_upload is not None else (
                preceding_uploads[-1] if preceding_uploads else session_uploads[-1]
            )
            upload_ms, upload = events[upload_index]
            status = _UPLOAD_EVENTS[upload["event"]]
            if status == "uploaded" and not _identifier(upload.get("fileUUID")):
                status = "not_observed"
            evidence.update(screenshot_status=status, screenshot_at=_time(upload_ms))
            for field, key in (("reason", "screenshot_reason"), ("fileUUID", "screenshot_file_uuid")):
                if value := _identifier(upload.get(field)):
                    evidence[key] = value
            if upload.get("jpegBytes", "").isdigit():
                evidence["screenshot_bytes"] = int(upload["jpegBytes"])

        after = request_index if request_index is not None else min(session_uploads)
        # Once a unique session is identified, a reply can still be safely
        # attributed after another utterance starts. Untagged plans cannot.
        reply = next((
            (ms, fields) for ms, fields in (*events[after + 1:], *later_replies)
            if ms >= events[after][0] and fields.get("stage") == "CLOUD"
            and fields.get("clientSessionId") == session and _business_reply(fields)
        ), None)
        if reply:
            reply_ms, fields = reply
            evidence.update(
                reply_status="received", reply_at=_time(reply_ms), reply_message_type=fields["messageType"],
            )
            if task_id := _identifier(fields.get("taskId")):
                evidence["reply_task_id"] = task_id

    plan, match = _cloud_execution(events, plans, session, request_index, traced)
    if plan:
        evidence.update(execution_plan=plan, execution_match=match)
        for i in plans[plan]:
            ms, fields = events[i]
            if fields.get("event") == "START":
                evidence.update(execution_status="started", execution_started_at=_time(ms))
                continue
            success = fields.get("success")
            if success in ("true", "false"):
                evidence["execution_status"] = "succeeded" if success == "true" else "failed"
            evidence["execution_finished_at"] = _time(ms)
            actions = fields.get("actions", "").strip("[]")
            if actions:
                evidence["execution_actions"] = [action.strip() for action in actions.split(",") if action.strip()]
    return evidence, plan
