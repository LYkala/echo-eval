import json
from concurrent.futures import Future
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from echo_eval.cases.excel_cases import CaseRound, CaseStep, EvalCase
from echo_eval.runner import module_realtime as module
from echo_eval.runner import excel_runner
from echo_eval.stimulus.wake_audio import WakeRecordingUnavailable


def test_video_samples_start_on_each_second(monkeypatch, tmp_path):
    class ImmediateExecutor:
        def __init__(self, **_options):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def submit(self, call, argument):
            future = Future()
            future.set_result(call(argument))
            return future

    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: clock.now,
        sleep=lambda seconds: setattr(clock, "now", clock.now + seconds)))
    monkeypatch.setattr(module, "ThreadPoolExecutor", ImmediateExecutor)

    def screencap(path):
        path.write_bytes(b"frame")
        clock.now += 0.28

    frames = module.collect_screens(screencap, tmp_path, clock.now, module.VIDEO_SECONDS)
    assert [frame.requested_ms for frame in frames] == [1000, 2000, 3000, 4000, 5000, 6000]
    assert [frame.file for frame in frames] == [f"after-{i:02}.png" for i in range(1, 7)]


def video_case(idx, name, vertical=0):
    location = {"package": "com.mgtv.auto", "tab": "热播", "target": name, "vertical": vertical, "format": "video"}
    return EvalCase(f"MOD-{idx:03}", name, steps=[CaseStep(f"点击{name}")], expected=f"播放{name}",
                    object_name="芒果TV", rounds=[CaseRound(1, idx + 1, category="慢路径")], module_view=location)


def test_realtime_video_judges_before_back_and_retries_until_confirmed(monkeypatch, tmp_path):
    order = []
    runner = object.__new__(module.ModuleRunner)
    runner.cfg = SimpleNamespace(capture=SimpleNamespace(local_root=lambda: tmp_path),
                                 run=SimpleNamespace(use_text_interface=False),
                                 latency=SimpleNamespace(enabled=True, window_sec=8))
    epoch = datetime(2026, 12, 28, tzinfo=timezone.utc)
    clock = iter(epoch + timedelta(milliseconds=offset) for offset in (100, 275))

    def event(ms, trace, stage, name, fields):
        return f"SecPerf : epochMs={int(epoch.timestamp()) * 1000 + ms} trace={trace} stage={stage} event={name} {fields}"

    log = "\n".join([
        event(300, "asr-1", "ASR", "FINAL", 'turn=u-1 textLen=5 text="点击节目一"'),
        event(310, "u-1", "TURN", "ASR_FINAL", "request=voice-1 textLen=5"),
        event(340, "u-1", "FEEDBACK", "RECEIVED", "outcome=CLOUD_SUBMITTED clientSessionId=s1 success=true"),
        event(390, "-", "CLOUD", "TX_WRITTEN", "messageType=TaskAssignment clientSessionId=s1"),
        event(650, "-", "CLOUD", "RX_RECEIVED", "messageType=UserOutput clientSessionId=s1"),
        event(710, "u-1", "CONTROL", "ACTION_START", "source=CLOUD action=gui_click_by_point clientSessionId=s1"),
    ])
    runner.adb = SimpleNamespace(device_system_time=lambda: next(clock), read_voice_timing_log=lambda: "",
                                 read_secperf_logcat=lambda: log, read_secperf_log=lambda: "")
    monkeypatch.setattr(module, "read_video_session", lambda *_args: {"status": "playing"})
    monkeypatch.setattr(module, "foreground_package", lambda *_args: "com.mgtv.auto")
    monkeypatch.setattr(module, "time", SimpleNamespace(sleep=lambda _: None, monotonic=lambda: 100.0))
    monkeypatch.setattr(module, "update_case", lambda **_fields: None)
    runner.capture = lambda path: path.write_bytes(b"png")
    def send(utterance, *_args, before_dispatch=None, **_kwargs):
        if before_dispatch is not None:
            before_dispatch()
        if utterance == module.BACK:
            assert list(tmp_path.glob("*_MOD-001/latency_summary.json"))
        order.append(("send", utterance))

    runner.send = send

    def frames(capture, directory, _started, seconds):
        assert seconds == (1, 2, 3, 4, 5, 6)
        samples = [module.Sample(i, i * 1000, i * 1000 + 200, f"after-{i:02}.png") for i in seconds]
        for frame in samples:
            capture(directory / frame.file)
        order.append(("frames", len(samples)))
        return samples

    def ask(prompt, context, evidence, _scratch):
        if prompt == module.VERIFY_RETURN:
            number = context["attempt"]
            assert [file.name for file in evidence] == ["00-before.png", f"return-{number:02}.png"]
            order.append(("verify_return", number))
            return {"returned": number > 1, "reason": "回到节目列表" if number > 1 else "仍在视频播放器"}
        assert prompt == module.JUDGE_VIDEO
        assert [file.name for file in evidence] == ["00-before.png", *(f"after-{i:02}.png" for i in range(1, 7))]
        assert set(context["device_state"]) == {"before", "after"}
        order.append(("judge", context["case"]["target"]))
        return {"decision": "failed", "reason": "当前播放的节目不同", "actualTitle": "其他节目"}

    monkeypatch.setattr(module, "collect_screens", frames)
    runner.ask = ask
    screenshot = tmp_path / "current.png"
    runner.capture(screenshot)
    selected = module.Selection(video_case(1, "节目一"), screenshot, "当前可见", [])
    assert runner.run_case(selected, 1) == ("failed", None)
    assert order == [("send", "点击节目一"), ("frames", 6), ("judge", "节目一"),
                     ("send", "返回上一级"), ("verify_return", 1), ("send", "返回上一级"), ("verify_return", 2)]
    result = json.loads(next(tmp_path.glob("*_MOD-001/evaluation.json")).read_text(encoding="utf-8"))
    assert result["result_parsed"][0]["actual_title"] == "其他节目"
    timeline = json.loads(next(tmp_path.glob("*_MOD-001/timeline.json")).read_text(encoding="utf-8"))
    assert timeline["return"]["status"] == "returned"
    assert [check["returned"] for check in timeline["return"]["attempts"]] == [False, True]
    latency = json.loads(next(tmp_path.glob("*_MOD-001/latency_summary.json")).read_text(encoding="utf-8"))
    [tail] = latency["asr_tail"]["utterances"]
    [row] = latency["utterances"]
    assert (tail["asr_text"], tail["latency_ms"]) == ("点击节目一", 25)
    assert (row["actual_path"], row["device_control_ms"], row["end_to_end_control_ms"], row["cloud"]["wss_first_output_ms"]) == ("slow", 410, 435, 260)
    assert "gui_click_by_point" in next(tmp_path.glob("*_MOD-001/utterance_logs/step-1.log")).read_text(encoding="utf-8")


@pytest.mark.parametrize("direction", ["向上滑动", "向下滑动"])
def test_selects_visible_pending_case_then_uses_requested_voice_scroll(monkeypatch, tmp_path, direction):
    runner = object.__new__(module.ModuleRunner)
    runner.ffmpeg, runner.adb, runner.position_hint = "ffmpeg", object(), 0
    first, second = video_case(1, "原待测用例", 1), video_case(2, "当前屏可见用例", 0)
    visible = {"case": second}
    actions = []
    monkeypatch.setattr(module, "foreground_package", lambda *_args: "com.mgtv.auto")
    monkeypatch.setattr(module, "screen_thumbnail", lambda data, _ffmpeg: data)
    monkeypatch.setattr(module, "same_screen", lambda first, second: first == second)
    monkeypatch.setattr(module, "time", SimpleNamespace(sleep=lambda _: None))
    runner.capture = lambda path: path.write_text(visible["case"].case_id, encoding="utf-8")
    runner.view_clicks = lambda *_args: frozenset({visible["case"].case_id})

    def send(utterance, *_args, **_kwargs):
        actions.append(utterance)
        visible["case"] = first

    def ask(prompt, data, evidence, _scratch):
        assert prompt == module.SELECT_CASE
        case_id = evidence[0].read_text(encoding="utf-8")
        offered = {item["id"] for item in data["candidates"]}
        return {"caseId": case_id if case_id in offered else None, "direction": direction, "reason": "按当前截图选择"}

    runner.send, runner.ask = send, ask
    assert runner.select_case([first, second], tmp_path).case is second
    assert not actions
    selected = runner.select_case([first], tmp_path)
    assert selected.case is first
    assert actions == [direction]
    assert selected.navigation[0]["file"] == "navigation-01.png"


def test_unconfirmed_return_exhausts_retries(monkeypatch, tmp_path):
    runner = object.__new__(module.ModuleRunner)
    runner.adb = object()
    calls = []
    runner.send = lambda utterance, *_args, **_kwargs: calls.append(utterance)
    runner.capture = lambda file: file.write_bytes(b"preview")
    runner.ask = lambda *_args: {"returned": False, "reason": "停留在播放器"}
    monkeypatch.setattr(module, "foreground_package", lambda *_args: "com.mgtv.auto")
    monkeypatch.setattr(module, "time", SimpleNamespace(sleep=lambda _: None))
    result = runner.confirm_return({}, "com.mgtv.auto", tmp_path / "before.png", tmp_path, tmp_path, lambda **_args: None)
    assert calls == ["返回上一级"] * 3
    assert len(result["attempts"]) == 3 and result["status"] == "unconfirmed"
    assert result["error"] == "停留在播放器"


def test_module_keeps_remaining_cases_pending_if_return_cannot_be_confirmed(monkeypatch, tmp_path):
    first, second = video_case(1, "节目一"), video_case(2, "节目二")
    cfg = SimpleNamespace(adb=SimpleNamespace(resolved_serial="mock", adb_path=""),
                          capture=SimpleNamespace(local_root=lambda: tmp_path / "captures"),
                          run=SimpleNamespace(step_wait_sec=1))
    opened, selected = [], []

    def select(cases, scratch):
        selected.append(cases[:])
        return module.Selection(cases[0], scratch / "current.png", "已确认当前目标", [])

    mock_runner = SimpleNamespace(open_module=opened.append, select_case=select,
                                  run_case=lambda *_args: ("passed", "仍在播放器"))
    monkeypatch.setattr(module, "load_config", lambda _path: cfg)
    monkeypatch.setattr(module, "load_cases", lambda *_args, **_kwargs: [first, second])
    monkeypatch.setattr(module, "AdbClient", lambda *_args: SimpleNamespace(device_state=lambda: SimpleNamespace(ok=True)))
    monkeypatch.setattr(module, "ModuleRunner", lambda *_args: mock_runner)
    monkeypatch.setattr(module, "finish_batch", lambda: pytest.fail("剩余用例不应被标成已完成"))
    with pytest.raises(module.ModuleScanError, match="剩余用例未执行"):
        module.run_module_realtime("test.csv", None, None)
    assert opened == [first] and selected == [[first, second]]


def test_player_without_actual_title_does_not_pass():
    passed, _, _ = module.review_result({"decision": "passed", "reason": "看到了播放器"}, video=True)
    assert not passed


def test_voice_measurement_starts_after_wake_at_click_playback(monkeypatch, tmp_path):
    runner = object.__new__(module.ModuleRunner)
    runner.ffmpeg, runner.wake_cache = "ffmpeg", None
    runner.cfg = SimpleNamespace(run=SimpleNamespace(use_text_interface=False, wake_enabled=True, wake_wait_sec=2),
        tts=SimpleNamespace(backend="sapi", voice="", rate=0, fallback_sapi=False, prefer_library=False, library_dir=""))
    order = []
    monkeypatch.setattr(module, "synthesize_with_library", lambda *_args, **_kwargs: SimpleNamespace(backend="sapi", path="click.wav"))
    monkeypatch.setattr(module, "_prepare_wake_attempts", lambda *_args, **_kwargs: [{"wav": "wake.wav"}])
    monkeypatch.setattr(module, "play_audio_file", lambda filename, **_kwargs: order.append(filename))
    monkeypatch.setattr(module, "time", SimpleNamespace(sleep=lambda seconds: order.append(seconds)))
    runner.send("点击影片", tmp_path / "step_01.wav", case_id="MOD-001", steps_dir=tmp_path,
                before_dispatch=lambda: order.append("读取 S50 时间"))
    assert order == ["wake.wav", 2, "读取 S50 时间", "click.wav"]


def test_click_and_back_can_wake_using_same_synthesized_audio(monkeypatch, tmp_path):
    def no_recording(_path):
        raise WakeRecordingUnavailable("自测没有上传唤醒录音")

    calls = []

    def synthesize(text, path, **_options):
        calls.append(text)
        path.write_bytes(b"wake wave")
        return SimpleNamespace(path=str(path), duration_sec=1.2, backend="sapi", voice="zh-CN")

    monkeypatch.setattr(excel_runner, "select_wake_audio", no_recording)
    monkeypatch.setattr(excel_runner, "synthesize_with_library", synthesize)
    config = SimpleNamespace(run=SimpleNamespace(wake_text="小翼管家"), capture=SimpleNamespace(ffmpeg_path=""),
                             tts=SimpleNamespace(backend="sapi", voice="zh-CN", rate=0, fallback_sapi=False,
                                                 prefer_library=False, library_dir=""))
    cache = excel_runner._WakeAudioCache()
    first, = excel_runner._prepare_wake_attempts(config, tmp_path, cache, attempts=1)
    second, = excel_runner._prepare_wake_attempts(config, tmp_path, cache, attempts=1)
    assert first == second
    assert calls == ["小翼管家"]
