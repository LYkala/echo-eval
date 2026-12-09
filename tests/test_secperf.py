from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from echo_eval.device.secperf import summarize_secperf


BASE = datetime(2026, 12, 2, 6, 0, tzinfo=timezone.utc)
BASE_MS = int(BASE.timestamp() * 1000)
BEIJING = timezone(timedelta(hours=8))


def event(ms, trace, stage, name, fields):
    timestamp = (BASE + timedelta(milliseconds=ms)).astimezone(BEIJING).isoformat()
    return f"ts={timestamp} epochMs={BASE_MS + ms} trace={trace} stage={stage} event={name} {fields}"


def entry(ms, trace, text, request_id="adb-asr-fixture"):
    return event(ms, trace, "ASR", "ENTRY", f"text={quote(text)} requestId={request_id}")


def operation(ms, trace, plan, action):
    return [
        event(ms - 1, trace, "CONTROL", "START", f"plan={plan}"),
        event(ms, trace, "ACTION", "START", f"seq=0 action={action}"),
        event(ms + 1, trace, "CONTROL", "END", f"plan={plan} success=true"),
    ]


def text_step(index, text, before, after):
    start = (BASE + timedelta(milliseconds=before)).isoformat()
    return {
        "index": index,
        "text": text,
        "broadcast_started_at": start,
        "broadcast_returned_at": (BASE + timedelta(milliseconds=after)).isoformat(),
        "latency_started_at": start,
    }


def test_same_utterance_uses_its_own_trace_and_ignores_preparation_screenshot():
    raw = "\n".join([
        entry(20, "old", "点击播放"),
        entry(600, "cloud", "点击播放"),
        *operation(800, "cloud", "direct_image", "gui_screenshot"),
        entry(3100, "local", "点击播放"),
        *operation(3200, "local", "turn_click", "gui_click_by_message"),
        *operation(9600, "cloud", "cloud_click", "gui_click_by_point"),
    ])
    steps = [text_step(1, "点击播放", 500, 650), text_step(2, "点击播放", 3000, 3150)]
    summary = summarize_secperf(raw, steps, text_mode=True, enabled=True, window_sec=12)

    rows = summary["utterances"]
    assert [row["trace"] for row in rows] == ["cloud", "local"]
    assert [row["actual_path"] for row in rows] == ["slow", "fast"]
    assert [row["latency_sec"] for row in rows] == [9.1, 0.2]
    assert rows[0]["action_started_at"] == "2026-12-02T06:00:09.600000+00:00"
    assert summary["mean_sec"] == 4.65

    types_only = summarize_secperf(raw, steps, text_mode=True, enabled=False, window_sec=12)
    assert [row["actual_path"] for row in types_only["utterances"]] == ["slow", "fast"]
    assert all(row["latency_sec"] is None for row in types_only["utterances"])


def test_voice_mixed_timezones_and_early_action_retains_signed_delta():
    step = {
        "index": 1, "text": "点第一个视频",
        "play_started_at": "2026-12-02T14:00:00.001+08:00",
        "play_ended_at": "2026-12-02T14:00:00.356345+08:00",
    }
    raw = "\n".join([
        entry(100, "ignored", step["text"]),
        entry(250, "voice", "点第一个视频。", request_id="voice-fixture"),
        *operation(350, "voice", "turn_click", "gui_click_by_message"),
    ])
    summary = summarize_secperf(raw, [step], text_mode=False, enabled=True, window_sec=12)

    row = summary["utterances"][0]
    assert row["start_at"] == "2026-12-02T06:00:00.356345+00:00"
    assert row["actual_path"] == "fast"
    assert row["status"] == "action_before_start"
    assert row["latency_sec"] == -0.006345
    assert summary["mean_sec"] is None
    assert summary["measured"] == 0


def test_missing_and_ambiguous_event_data_does_not_invent_latency_or_path():
    raw = "\n".join([
        entry(200, "pending", "点击播放"),
        *operation(450, "pending", "direct_image", "gui_screenshot"),
        entry(1100, "duplicate1", "返回"),
        entry(1200, "duplicate2", "返回"),
    ])
    steps = [text_step(1, "点击播放", 100, 300), text_step(2, "返回", 1000, 1150)]
    summary = summarize_secperf(raw, steps, text_mode=True, enabled=True, window_sec=12)
    assert [row["status"] for row in summary["utterances"]] == ["no_action", "ambiguous_trace"]
    assert all(row["actual_path"] is row["latency_sec"] is row["action_started_at"] is None for row in summary["utterances"])
    assert summary["no_action"] == 1

    inaccessible = summarize_secperf("", steps, text_mode=True, enabled=True, window_sec=12, read_error="run-as failed")
    assert inaccessible["utterances"][0]["status"] == "log_unavailable"
    assert inaccessible["utterances"][0]["error"] == "run-as failed"


def compact_intent(ms, text_len, actions="[]"):
    return [
        event(ms, "-", "INTENT", "START", f"thread=agent textLen={text_len}"),
        event(ms + 1, "-", "INTENT", "END",
              f"thread=agent matched={'false' if actions == '[]' else 'true'} actions={actions}"),
    ]


def compact_operation(ms, plan, action):
    return [line + " thread=agent" for line in operation(ms, "-", plan, action)]


def compact_cloud(ms, reply_session="session-1"):
    return [
        event(ms, "-", "CLOUD", "SCREENSHOT_UPLOAD_OK", "clientSessionId=session-1 fileUUID=image-1"),
        event(ms + 100, "-", "CLOUD", "TX_WRITTEN",
              "clientSessionId=session-1 fileUUID=image-1 messageType=TaskAssignment"),
        event(ms + 500, "-", "CLOUD", "RX_RECEIVED",
              f"clientSessionId={reply_session} messageType=UserOutput streamStatus=Completed"),
    ]


def test_compact_text_log_matches_fast_and_cloud_actions_when_trace_is_absent():
    raw = "\n".join([
        *compact_intent(150, 4, "[sys_volume_up, sys_volume_down]"),
        *compact_operation(172, "plan_is_123_1", "sys_volume_up"),
        *compact_intent(1050, 4),
        *compact_operation(1070, "plan_123_2", "gui_screenshot"),
        *compact_cloud(1200),
        *compact_operation(1720, "cloud_command", "gui_click_by_point"),
    ])
    steps = [text_step(1, "调高音量", 100, 240), text_step(2, "点击播放", 1000, 1140)]
    summary = summarize_secperf(raw, steps, text_mode=True, enabled=True, window_sec=8)

    fast, slow = summary["utterances"]
    assert summary["start_event"] == "text_broadcast_start"
    assert fast["start_event"] == "text_broadcast_start"
    assert fast["status"] == "measured"
    assert fast["start_at"] == "2026-12-02T06:00:00.100000+00:00"
    assert fast["action_started_at"] == "2026-12-02T06:00:00.172000+00:00"
    assert fast["latency_sec"] == 0.072
    assert slow["status"] == "measured"
    assert slow["action_started_at"] == "2026-12-02T06:00:01.720000+00:00"
    assert slow["latency_sec"] == 0.72
    assert [fast["actual_path"], slow["actual_path"]] == ["fast", "slow"]
    assert [fast["match_source"], slow["match_source"]] == ["intent_window", "intent_window"]
    assert slow["intent_started_at"] == "2026-12-02T06:00:01.050000+00:00"


def test_reprocessing_legacy_text_timeline_preserves_broadcast_bracket():
    step = text_step(1, "调高音量", 100, 240)
    step["latency_started_at"] = step.pop("broadcast_returned_at")
    raw = "\n".join([
        *compact_intent(150, 4, "[sys_volume_up]"),
        *compact_operation(172, "plan_is_123_1", "sys_volume_up"),
    ])

    summary = summarize_secperf(raw, [step], text_mode=True, enabled=True, window_sec=8)

    assert summary["utterances"][0]["latency_sec"] == 0.072
    assert summary["utterances"][0]["status"] == "measured"


def test_compact_log_does_not_use_an_ambiguous_intent_or_an_unrelated_cloud_reply():
    raw = "\n".join([
        *compact_intent(150, 4),
        *compact_operation(164, "plan_123_2", "gui_screenshot"),
        *compact_cloud(175, reply_session="other-session"),
        *compact_operation(690, "cloud_unrelated", "gui_click_by_point"),
        *compact_intent(1040, 4, "[sys_volume_down]"),
        *compact_intent(1050, 4, "[sys_volume_up]"),
        *compact_operation(1070, "plan_is_123_3", "sys_volume_up"),
        *compact_intent(2040, 2, "[sys_volume_up]"),
        *compact_operation(2070, "plan_is_123_4", "sys_volume_up"),
    ])
    steps = [
        text_step(1, "点击播放", 100, 250),
        text_step(2, "调高音量", 1000, 1150),
        text_step(3, "调高音量", 2000, 2150),
    ]
    summary = summarize_secperf(raw, steps, text_mode=True, enabled=True, window_sec=8)

    assert [row["status"] for row in summary["utterances"]] == ["no_action", "ambiguous_trace", "no_trace"]
    assert all(row["action_started_at"] is None for row in summary["utterances"])
