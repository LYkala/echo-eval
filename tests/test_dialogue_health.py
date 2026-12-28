"""No hardware or network: playback evidence, escalation and pinned app control."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from echo_eval.runner import dialogue_health as health


def sample(i, reason="IDLE_TIMEOUT"):
    return dict(turn=i, wake_confirmed=True, question_playback_completed=True,
                recording_end_reason="session_finished", device_session_stop=dict(reason=reason),
                wake_event=dict(event="WAKE_ACCEPTED", request_id=str(i), device_pid=77,
                                run="test", generation=i),
                window_diagnostics=dict(timing_log_setup="enabled", user_turns=0))


def events(row, *names):
    return [dict(row["wake_event"], event=name) for name in names]


@pytest.mark.parametrize("plan", [None, dict(policy="second", turns=[], delayMs=3000, windowMs=2000)])
def test_guarded_recovery_is_only_for_unattended_adb_tasks(plan):
    base = dict(unattended=True, wake_mode="adb", barge=plan)
    assert health.enabled(SimpleNamespace(**base))
    for override in (dict(unattended=False), dict(wake_mode="voice"), dict(voiceprint_dir="v")):
        assert not health.enabled(SimpleNamespace(**(base | override)))


def test_barge_case_can_verify_recovery_but_cannot_trigger_escalation():
    r = sample(1)
    assert health.signal(r, events(r, "AUDIO_FIRST_SENT"), barge=True) is None
    r.update(asr_text="识别", recording_end_reason="no_progress_timeout")
    r["window_diagnostics"]["user_turns"] = 1
    assert health.signal(r, events(r, "ASR_FINAL"), barge=True) is None
    assert health.signal(r, events(r, "ASR_FINAL", "TTS_TEXT"), barge=True) is None
    r["tts_first_output"] = True
    output = events(r, "ASR_FINAL", "TTS_FIRST_OUTPUT")
    assert health.signal(r, output, barge=True) == health.HEALTHY
    assert health.signal(dict(r, barge_output=output[-1]), output, barge=True) is None


def test_silence_requires_owned_audio_and_working_logs():
    r = sample(1)
    uplink = events(r, "AUDIO_FIRST_SENT")
    assert health.signal(r, uplink) == health.SILENT
    assert not health.signal(r, [])
    assert not health.signal(r, [dict(uplink[0], request_id="old")])
    assert not health.signal(r, uplink + events(r, "ASR_TEXT"))
    assert not health.signal(r, uplink + events(r, "ASR_FINAL"))
    for key, value in [("wake_confirmed", False), ("question_playback_completed", False),
                       ("window_diagnostics", {}), ("planned_interruption", 2), ("asr_text", "插话")]:
        assert not health.signal(dict(r, **{key: value}), uplink)


def test_silence_across_distinct_sessions_and_recovery_verification():
    log, case = Mock(), SimpleNamespace(case_id="14")
    state = health.BatchHealth(log)
    def miss(i, reason="IDLE_TIMEOUT"):
        r = sample(i, reason)
        r["health_signal"] = health.signal(r, events(r, "AUDIO_FIRST_SENT"))
        state.observe(case, r)
    for _ in range(4):
        miss(1)
    assert not state.pending
    miss(2, "USER")
    miss(3, None)
    miss(4)
    assert not state.pending
    miss(5)
    assert state.pending == 2
    state.begin(case, 2, 77)
    for i in range(6, 9):
        miss(i)
    assert state.pending == 3
    state.begin(case, 3, 77)
    state.observe(case, dict(sample(9), health_signal=health.HEALTHY, asr_text="恢复", tts_first_output=True))
    assert not state.level and not state.pending and state.restarts == 1
    assert [c.args[1] for c in log.log.call_args_list].count("health_check") == 2


def test_no_output_with_captions_is_not_stalled():
    r = dict(sample(1), recording_end_reason="no_progress_timeout", asr_text="问题")
    r["window_diagnostics"]["user_turns"] = 1
    assert health.signal(r, events(r, "ASR_FINAL", "TTS_TEXT")) == health.CAPTION
    assert health.signal(r, events(r, "ASR_FINAL", "TTS_FIRST_AUDIO")) == health.CAPTION
    r["health_signal"] = health.signal(r, events(r, "ASR_FINAL"))
    assert r["health_signal"] == health.STALLED
    assert health.stalled_pair([r, dict(r, turn=2)])
    assert not health.stalled_pair([r, dict(r, wake_event=sample(2)["wake_event"])])
    assert not health.stalled_pair([r, dict(r, reply_text="晚到字幕")])


def test_no_loop_after_app_restart_or_batch_limit():
    state = health.BatchHealth(Mock())
    case = SimpleNamespace(case_id="450")
    state.begin(case, 3, 77)
    state.request(case, state.level + 1, "仍无连接")
    assert state.stop and not state.pending
    state = health.BatchHealth(Mock())
    state.restarts = 3
    state.request(case, 3, "需要重启")
    assert state.stop and not state.pending


@pytest.mark.parametrize("site,level,op", [("CN-B", 2, "stopservice"), ("EG", 3, "force-stop")])
def test_restarts_only_the_assistant_and_reuses_site_start(site, level, op):
    device = Mock()
    device.pid.return_value = "77"
    device.start.return_value = "78"
    assert health.restart(device, site, 77, level) == 78
    device.guard.assert_called_once()
    device.start.assert_called_once_with(site)
    command = device.shell.call_args.args[0]
    assert op in command and "com.huawei.aisf.voiceassistant" in command and "pidof" in command
    assert "reboot" not in command and "pm clear" not in command


def test_wrong_device_and_changed_process_do_not_restart():
    device = Mock(serial="device", identity="original")
    device.bridge.select.return_value.identity = "different"
    with pytest.raises(RuntimeError, match="标识"):
        health.check_device(device, Mock(serial="device"))
    device.pid.return_value = "78"
    with pytest.raises(RuntimeError, match="进程"):
        health.restart(device, "CN-B", 77, 3)
    device.shell.assert_not_called()


def test_stop_before_restart(monkeypatch):
    device = Mock()
    device.pid.return_value = "77"
    monkeypatch.setattr(health, "check_stop", Mock(side_effect=KeyboardInterrupt))
    with pytest.raises(KeyboardInterrupt):
        health.restart(device, "CN-B", 77, 3)
    device.shell.assert_not_called()


def test_actual_continuous_cut_stays_protected_even_with_zero_delay():
    row = dict(sample(1), recording_end_reason="no_progress_timeout", asr_text="问题")
    row["window_diagnostics"]["user_turns"] = 1
    row["health_signal"] = health.signal(row, events(row,"ASR_FINAL"))
    assert row["health_signal"] == health.STALLED
    cut = dict(row, turn=2, barge_delay_actual_ms=0)
    assert health.signal(cut, events(cut,"ASR_FINAL")) is None
    assert not health.stalled_pair([row, cut])
    assert not health.stalled_pair([dict(row, barge_output={"turn": "b"}), row])


def caption(i, **changes):
    row = dict(sample(i), asr_text="问题", question_event_index=0, health_signal=health.CAPTION)
    row.update(changes)
    timeline = [dict(e, session_id="s", complete=True, text="正文", interrupted=False)
                for e in events(row, "ASR_FINAL", "TTS_TEXT")]
    row["complete_caption_without_output"] = health.complete_caption_without_output(row, timeline)
    return row, timeline


def test_caption_warning_crosses_segments_but_does_not_escalate_or_repeat():
    log, case = Mock(), SimpleNamespace(case_id="14")
    state = health.BatchHealth(log)
    first, _ = caption(1)
    state.observe(case, first)
    state.observe(case, dict(rounds=[first, dict(first, turn=2)]))
    assert all(c.args[1] != "caption_warning" for c in log.log.call_args_list)
    state.observe(case, dict(rounds=[caption(3)[0], caption(4)[0]]))
    state.observe(case, dict(sample(5), health_signal=health.HEALTHY, tts_first_output=True, asr_text="好"))
    state.observe(case, caption(6)[0])
    state.observe(SimpleNamespace(case_id="418"), caption(1)[0])
    assert [c.kwargs["turn"] for c in log.log.call_args_list if c.args[1] == "caption_warning"] == [3, 1]
    assert not state.pending and not state.stop and not state.restarts


def test_only_complete_same_session_text_with_no_audio_qualifies():
    row, (final, subtitle) = caption(1)
    assert row["complete_caption_without_output"]
    parts = [dict(subtitle, parts=2, part=n) for n in [1, 2]]
    assert health.complete_caption_without_output(row, [final, *parts])
    for invalid in ([final], [subtitle], [final, parts[0]], [final, dict(subtitle, session_id="old")],
                    [final, dict(subtitle, run="other")], [final, dict(subtitle, interrupted=True)],
                    [final, dict(subtitle, text_id=[])], [final, dict(subtitle, gap=True)],
                    [final, subtitle, dict(event="TTS_FIRST_AUDIO")],
                    [final, subtitle, dict(event="TTS_FIRST_OUTPUT")]):
        assert not health.complete_caption_without_output(row, invalid)
    for overrides in (dict(question_event_index=1), dict(barge_delay_actual_ms=0), dict(window_diagnostics={}),
                      dict(recording_end_reason="playback_timeout"), dict(planned_interruption=2)):
        assert not caption(1, **overrides)[0]["complete_caption_without_output"]


def test_caption_warning_resets_on_unknown_evidence_or_changed_process():
    for middle in [caption(2, window_diagnostics={})[0], caption(2, barge_delay_actual_ms=0)[0],
                   caption(2, wake_event=dict(sample(2)["wake_event"], device_pid=99))[0],
                   caption(2, wake_event=dict(sample(2)["wake_event"], run="other"))[0]]:
        log = Mock()
        state = health.BatchHealth(log)
        state.observe(SimpleNamespace(case_id="14"), dict(rounds=[caption(1)[0], middle, caption(3)[0]]))
        assert all(c.args[1] != "caption_warning" for c in log.log.call_args_list)
