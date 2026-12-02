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
    return {
        "index": index,
        "text": text,
        "broadcast_started_at": (BASE + timedelta(milliseconds=before)).isoformat(),
        "latency_started_at": (BASE + timedelta(milliseconds=after)).isoformat(),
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
    assert [row["latency_sec"] for row in rows] == [8.95, 0.05]
    assert rows[0]["action_started_at"] == "2026-12-02T06:00:09.600000+00:00"
    assert summary["mean_sec"] == 4.5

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
