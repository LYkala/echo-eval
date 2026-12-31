import json
import struct
import shutil
import subprocess
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from threading import Event
from types import SimpleNamespace
from xml.etree.ElementTree import fromstring

import pytest

from echo_eval.cases.excel_cases import CaseRound, CaseStep, EvalCase
from echo_eval.capture import module_record
from echo_eval.runner import module_realtime as module
from echo_eval.runner import excel_runner
from echo_eval.stimulus.wake_audio import WakeRecordingUnavailable


def test_recording_samples_ten_seconds_with_a_preroll(tmp_path):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg or not shutil.which("ffprobe"):
        pytest.skip("需安装 FFmpeg 和 FFprobe")
    video = tmp_path / "capture.mp4"
    subprocess.run([
        ffmpeg, "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=10",
        "-t", "12.3", "-c:v", "mpeg4", "-threads", "1", str(video),
    ], capture_output=True, check=True, timeout=20)
    frames, click_end = module_record.extract_post_click_frames(video, tmp_path, post_click_sec=10.3, ffmpeg=ffmpeg)
    assert click_end == pytest.approx(2.0)
    assert [frame.name for frame in frames] == [f"after-{i:02}.jpg" for i in range(1, 11)]
    assert frames[0].read_bytes() != frames[-1].read_bytes()


@pytest.mark.parametrize("use_scrcpy", [True, False])
def test_recorder_waits_for_ready_and_finalizes_before_extracting(monkeypatch, tmp_path, use_scrcpy):
    video = tmp_path / "capture.mp4"
    order = []
    cleaned = []
    state = SimpleNamespace(exit_code=None)
    proc = SimpleNamespace(poll=lambda: state.exit_code)
    config = SimpleNamespace(use_scrcpy=use_scrcpy, scrcpy_extra_args=[], scrcpy_path="", scrcpy_max_size=1280,
                             scrcpy_video_bit_rate="8M", remote_dir="/sdcard")
    def start(*_args, **_kwargs):
        order.append("start")
        return proc

    def ready(*_args):
        order.append("ready")

    def stop(*_args, **_kwargs):
        order.append("stop")
        state.exit_code = 0
        return True

    def write_video(_remote, output):
        output.write_bytes(b"screen")

    def finish_scrcpy(*_args, **_kwargs):
        stop()
        write_video(None, video)

    monkeypatch.setattr(module_record, "start_scrcpy_record", lambda *args, **kwargs: (start(*args, **kwargs), object()))
    monkeypatch.setattr(module_record, "wait_scrcpy_started", ready)
    monkeypatch.setattr(module_record, "wait_scrcpy_record", finish_scrcpy)
    adb = SimpleNamespace(serial="S50", adb_bin="adb", ensure_remote_dir=lambda _: None, screenrecord_start=start,
                          wait_screenrecord_started=ready, screenrecord_stop=stop, screenrecord_wait=lambda *_args, **_kwargs: None,
                          pull=write_video, rm_remote=cleaned.append)
    with module_record.record_module_screen(adb, config, video, "ffmpeg") as recording:
        assert order == ["start", "ready"]
        assert recording.stop_requested is None
        order.append("click")
    assert order == ["start", "ready", "click", "stop"]
    assert recording.stop_requested is not None
    assert video.read_bytes() == b"screen"
    assert [remote.rsplit(".", 1)[-1] for remote in cleaned] == ([] if use_scrcpy else ["mp4", "pid"])


@contextmanager
def mock_recording(_adb, _cfg, video, _ffmpeg):
    recording = SimpleNamespace(backend="scrcpy", stop_requested=None)
    yield recording
    video.write_bytes(b"video")
    recording.stop_requested = 110.25


def video_case(idx, name, vertical=0):
    location = {"package": "com.mgtv.auto", "tab": "热播", "target": name, "vertical": vertical, "format": "video"}
    return EvalCase(f"MOD-{idx:03}", name, steps=[CaseStep(f"点击{name}")], expected=f"播放{name}",
                    object_name="芒果TV", rounds=[CaseRound(1, idx + 1, category="慢路径")], module_view=location)


@pytest.mark.parametrize("returned", [True, False])
def test_video_scores_its_recorded_frames_with_one_back(monkeypatch, tmp_path, returned):
    order = []
    runner = object.__new__(module.ModuleRunner)
    runner.ffmpeg = "ffmpeg"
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
    runner.record_view = lambda path: path.write_bytes(b"navigation")
    def send(utterance, *_args, after_wake, before_dispatch, **_kwargs):
        order.append(("wake", "finished"))
        after_wake()
        before_dispatch()
        order.append(("send", utterance))

    def back(_adb):
        assert (tmp_path / "attempt" / "latency_summary.json").is_file()
        order.append(("adb", "KEYCODE_BACK"))

    runner.send_click = send
    monkeypatch.setattr(module, "module_back", back)

    @contextmanager
    def record(*args):
        order.append(("record", "start"))
        with mock_recording(*args) as recording:
            yield recording
        order.append(("record", "stop"))

    def frames(video, directory, *, post_click_sec, ffmpeg):
        assert video.read_bytes() == b"video"
        assert post_click_sec == pytest.approx(10.25) and ffmpeg == "ffmpeg"
        samples = [directory / f"after-{i:02}.jpg" for i in range(1, 11)]
        for frame in samples:
            frame.write_bytes(b"recorded frame")
        order.append(("frames", len(samples)))
        return samples, 2.125

    def ask(prompt, context, evidence, _scratch):
        if prompt == module.VERIFY_RETURN:
            number = context["attempt"]
            frame = "return-before.png" if number == 0 else f"return-{number:02}.png"
            assert [file.name for file in evidence] == ["00-before.png", frame]
            order.append(("verify_return", number))
            confirmed = number == 1 and returned
            return {"returned": confirmed, "reason": "回到节目列表" if confirmed else "仍在视频播放器"}
        assert prompt == module.JUDGE_VIDEO
        assert [file.name for file in evidence] == ["00-before.png", *(f"after-{i:02}.jpg" for i in range(1, 11))]
        assert evidence[0].read_bytes() == b"recorded baseline"
        assert set(context["device_state"]) == {"before", "after"}
        order.append(("judge", context["case"]["target"]))
        return {"decision": "passed", "reason": "当前播放的是节目一", "actualTitle": "节目一"}

    monkeypatch.setattr(module, "record_module_screen", record)
    monkeypatch.setattr(module, "extract_post_click_frames", frames)
    monkeypatch.setattr(module, "extract_initial_frame", lambda _video, image, _ffmpeg: image.write_bytes(b"recorded baseline"))
    runner.ask = ask
    selected = module.Selection(video_case(1, "节目一"), None, "UITree 已找到", [])
    attempt = tmp_path / "attempt"
    attempt.mkdir()
    state = runner.start_case(selected.case, 1)
    recorded = runner.capture_attempt(selected, attempt, 1, state.progress)
    assert recorded.return_error == (None if returned else "仍在视频播放器")
    result = runner.score_attempt(recorded)
    state.last = recorded, result
    state.attempts = [{"number": 1, "status": result.status, "reason": result.reason}]
    assert runner.publish_case(state) == "passed"
    assert order == [("wake", "finished"), ("record", "start"), ("send", "点击节目一"), ("record", "stop"),
                     ("frames", 10), ("verify_return", 0), ("adb", "KEYCODE_BACK"), ("verify_return", 1),
                     ("judge", "节目一")]
    result = json.loads(next(tmp_path.glob("*_MOD-001/evaluation.json")).read_text(encoding="utf-8"))
    assert result["result_parsed"][0]["actual_title"] == "节目一"
    timeline = json.loads(next(tmp_path.glob("*_MOD-001/timeline.json")).read_text(encoding="utf-8"))
    assert [frame["second"] for frame in timeline["frames"]] == list(range(1, 11))
    assert timeline["frames"][-1]["video_offset_sec"] == 12.125
    assert next(tmp_path.glob("*_MOD-001/capture.mp4")).is_file()
    assert timeline["return"]["status"] == ("returned" if returned else "unconfirmed")
    assert [check["returned"] for check in timeline["return"]["attempts"]] == [returned]
    assert [attempt["status"] for attempt in timeline["attempts"]] == ["passed"]
    latency = json.loads(next(tmp_path.glob("*_MOD-001/latency_summary.json")).read_text(encoding="utf-8"))
    [tail] = latency["asr_tail"]["utterances"]
    [row] = latency["utterances"]
    assert (tail["asr_text"], tail["latency_ms"]) == ("点击节目一", 25)
    assert (row["actual_path"], row["device_control_ms"], row["end_to_end_control_ms"], row["cloud"]["wss_first_output_ms"]) == ("slow", 410, 435, 260)
    assert "gui_click_by_point" in next(tmp_path.glob("*_MOD-001/utterance_logs/step-1.log")).read_text(encoding="utf-8")


@pytest.mark.parametrize("direction,adb_direction", [("向上滑动", "up"), ("向下滑动", "down")])
def test_selects_visible_pending_case_then_uses_requested_adb_scroll(monkeypatch, tmp_path, direction, adb_direction):
    runner = object.__new__(module.ModuleRunner)
    runner.ffmpeg, runner.adb, runner.position_hint = "ffmpeg", object(), 0
    runner.viewport = (1920, 1200)
    first, second = video_case(1, "原待测用例", 1), video_case(2, "当前屏可见用例", 0)
    first.module_view["format"] = second.module_view["format"] = "text"
    visible = {"case": second}
    actions = []
    monkeypatch.setattr(module, "foreground_package", lambda *_args: "com.mgtv.auto")
    monkeypatch.setattr(module, "screen_thumbnail", lambda data, _ffmpeg: data)
    monkeypatch.setattr(module, "same_screen", lambda first, second: first == second)
    monkeypatch.setattr(module, "time", SimpleNamespace(sleep=lambda _: None))
    runner.record_view = lambda path: path.write_bytes(b"\0" * 16 + struct.pack(">II", 1280, 800) + visible["case"].case_id.encode())
    runner.view_clicks = lambda *_args: frozenset({visible["case"].case_id})

    def swipe(adb, width, height, swipe_direction):
        assert adb is runner.adb and (width, height) == (1920, 1200)
        actions.append(swipe_direction)
        visible["case"] = first

    def ask(prompt, data, evidence, _scratch):
        assert prompt == module.SELECT_CASE
        case_id = evidence[0].read_bytes()[24:].decode()
        offered = {item["id"] for item in data["candidates"]}
        return {"caseId": case_id if case_id in offered else None, "direction": direction, "reason": "按当前截图选择"}

    monkeypatch.setattr(module, "module_swipe", swipe)
    runner.ask = ask
    assert runner.select_case([first, second], tmp_path).case is second
    assert not actions
    selected = runner.select_case([first], tmp_path)
    assert selected.case is first
    assert actions == [adb_direction]
    assert selected.navigation[0]["file"] == "navigation-01.png"


@pytest.mark.parametrize("position,expected_direction", [(0, "up"), (2, "down")])
def test_video_location_uses_current_app_tree_and_scrolls(monkeypatch, tmp_path, position, expected_direction):
    runner = object.__new__(module.ModuleRunner)
    runner.adb = object()
    runner.viewport = (1920, 1200)
    runner.position_hint = position
    runner.record_view = runner.ask = lambda *_args: pytest.fail("视频定位不取画面也不调用模型")
    app = "com.mgtv.auto"
    target, already_visible = video_case(1, "成家", 1), video_case(2, "成家立业")
    trees = iter([
        fromstring(f'<hierarchy><node package="{app}" text="成家立业" bounds="[0,250][300,450]"/>'
                   f'<node package="{app}" text="成家" visible-to-user="false" bounds="[0,500][300,700]"/>'
                   f'<node package="{app}" text="成家" bounds="[0,1300][300,1500]"/>'
                   '<node package="com.assistant" text="成家" bounds="[0,500][300,700]"/></hierarchy>'),
        fromstring(f'<hierarchy><node package="{app}" clickable="true" bounds="[0,250][300,450]">'
                   f'<node package="{app}" clickable="false" content-desc="《成家》，立即播放"'
                   ' bounds="[0,400][300,450]"/></node></hierarchy>'),
    ])
    actions = []

    def tree(_adb, package, *, compressed):
        assert package == app and not compressed
        return next(trees)

    monkeypatch.setattr(module, "foreground_package", lambda *_args: app)
    monkeypatch.setattr(module, "read_tree", tree)
    monkeypatch.setattr(module, "module_swipe", lambda _adb, _width, _height, direction: actions.append(direction))
    selected = runner.select_case([target, already_visible], tmp_path)
    assert selected.case is target and selected.screenshot is None
    assert "UITree" in selected.reason
    assert actions == [expected_direction]
    assert selected.navigation[0]["source"] == "uitree" and selected.navigation[0]["changed"]


def test_video_location_tries_both_directions_before_reporting_missing(monkeypatch, tmp_path):
    runner = object.__new__(module.ModuleRunner)
    runner.adb, runner.viewport, runner.position_hint = object(), (1920, 1200), 0
    app = "com.mgtv.auto"
    tree = fromstring(f'<hierarchy><node package="{app}" text="其他视频" bounds="[0,250][300,450]"/></hierarchy>')
    directions = []
    monkeypatch.setattr(module, "foreground_package", lambda *_args: app)
    monkeypatch.setattr(module, "read_tree", lambda *_args, **_kwargs: tree)
    monkeypatch.setattr(module, "module_swipe", lambda _adb, _width, _height, direction: directions.append(direction))
    with pytest.raises(module.ModuleScanError, match="UITree 中仍未找到视频「成家」"):
        runner.select_case([video_case(1, "成家")], tmp_path)
    assert directions == ["up", "up", "down", "down"]


def test_unconfirmed_return_exhausts_retries(monkeypatch, tmp_path):
    runner = object.__new__(module.ModuleRunner)
    runner.adb = object()
    calls = []
    monkeypatch.setattr(module, "module_back", lambda _adb: calls.append("KEYCODE_BACK"))
    runner.record_view = lambda file: file.write_bytes(b"preview")
    runner.ask = lambda *_args: {"returned": False, "reason": "停留在播放器"}
    monkeypatch.setattr(module, "foreground_package", lambda *_args: "com.mgtv.auto")
    monkeypatch.setattr(module, "time", SimpleNamespace(sleep=lambda _: None))
    result = runner.confirm_return({}, "com.mgtv.auto", tmp_path / "before.png", tmp_path, lambda **_args: None)
    assert calls == ["KEYCODE_BACK"] * 3
    assert len(result["attempts"]) == 3 and result["status"] == "unconfirmed"
    assert result["error"] == "停留在播放器"


def test_return_does_not_send_back_when_device_is_already_on_home(monkeypatch, tmp_path):
    runner = object.__new__(module.ModuleRunner)
    runner.adb = object()
    monkeypatch.setattr(module, "foreground_package", lambda *_args: "com.example.launcher")
    monkeypatch.setattr(module, "module_back", lambda *_args: pytest.fail("桌面上不能发送返回键"))
    result = runner.confirm_return({}, "com.mgtv.auto", tmp_path / "before.png", tmp_path, lambda **_args: None, max_attempts=1)
    assert result["status"] == "unconfirmed"
    assert result["attempts"] == []
    assert "已离开目标应用" in result["error"]


@pytest.mark.parametrize("last_status", ["passed", "failed"])
def test_failed_click_retries_twice_with_fresh_target_and_one_final_result(monkeypatch, tmp_path, last_status):
    runner = object.__new__(module.ModuleRunner)
    runner.ffmpeg = "ffmpeg"
    runner.cfg = SimpleNamespace(capture=SimpleNamespace(local_root=lambda: tmp_path),
                                 run=SimpleNamespace(use_text_interface=False), latency=SimpleNamespace(enabled=False))
    runner.adb = object()
    case = video_case(1, "节目一")
    decisions, dispatched, located, backs, states = [], [], [], [], []
    monkeypatch.setattr(module, "foreground_package", lambda *_args: "com.mgtv.auto")
    monkeypatch.setattr(module, "read_video_session", lambda *_args: {})
    monkeypatch.setattr(module, "time", SimpleNamespace(sleep=lambda _: None, monotonic=lambda: 100.0))
    monkeypatch.setattr(module, "update_case", lambda **fields: states.append(fields))
    monkeypatch.setattr(module, "module_back", lambda *_args: backs.append("back"))

    def locate(cases, scratch):
        assert cases == [case]
        located.append(case.case_id)
        image = scratch / "current.png"
        image.write_text(f"screen-{len(located)}", encoding="utf-8")
        return module.Selection(case, image, "确认可见", [])

    def send(utterance, _steps, *, case_id, after_wake, before_dispatch):
        after_wake()
        before_dispatch()
        dispatched.append((case_id, utterance))

    def capture(path):
        path.write_text(f"attempt-{len(dispatched)}", encoding="utf-8")

    def frames(_video, directory, **_kwargs):
        samples = [directory / f"after-{second:02}.jpg" for second in range(1, 11)]
        for sample in samples:
            capture(sample)
        return samples, 1.0

    def ask(prompt, context, _evidence, _scratch):
        if prompt == module.VERIFY_RETURN:
            assert context["attempt"] in (0, 1)
            on_list = context["attempt"] == 1 or len(dispatched) < 3 or last_status != "passed"
            return {"returned": on_list, "reason": "当前界面是目标列表" if on_list else "仍在视频播放器"}
        assert prompt == module.JUDGE_VIDEO
        decision = last_status if len(dispatched) == 3 else "failed"
        decisions.append(decision)
        return {"decision": decision, "reason": f"判定依据 {len(dispatched)}", "actualTitle": "节目一"}

    runner.record_view, runner.ask, runner.send_click, runner.select_case = capture, ask, send, locate
    runner.open_module = lambda _case: None
    monkeypatch.setattr(module, "record_module_screen", mock_recording)
    monkeypatch.setattr(module, "extract_post_click_frames", frames)
    monkeypatch.setattr(module, "extract_initial_frame", lambda _video, image, _ffmpeg: capture(image))
    assert module.run_case_queue(runner, [case], tmp_path) == [last_status]
    assert dispatched == [(case.case_id, "点击节目一")] * 3
    assert located == [case.case_id] * 3
    assert backs == (["back"] if last_status == "passed" else [])
    assert [row["status"] for row in states if row.get("status") in {"passed", "failed", "error"}] == [last_status]
    folder, = tmp_path.glob("*_MOD-001")
    timeline = json.loads((folder / "timeline.json").read_text(encoding="utf-8"))
    assert [attempt["status"] for attempt in timeline["attempts"]] == decisions
    assert (folder / "frames" / "after-01.jpg").read_text(encoding="utf-8") == "attempt-3"


@pytest.mark.parametrize("stage", ["select", "execute", "return"])
def test_module_continues_after_a_case_error(monkeypatch, tmp_path, stage):
    first, second, third = [video_case(index, f"节目{index}") for index in range(1, 4)]
    cfg = SimpleNamespace(adb=SimpleNamespace(resolved_serial="mock", adb_path=""),
                          capture=SimpleNamespace(local_root=lambda: tmp_path / "captures"),
                          run=SimpleNamespace(step_wait_sec=1))
    opened, selected, ran, updates, finished = [], [], [], [], []
    timeout = module.AdbTimeoutError("录屏超时")

    def select(cases, scratch):
        selected.append(cases[0])
        if stage == "select" and cases[0] is second:
            raise timeout
        return module.Selection(cases[0], scratch / "current.png", "已确认当前目标", [])

    def capture(selection, folder, _number, _progress):
        ran.append((selection.case, selection.case.case_id))
        returned = {"status": "returned"}
        if selection.case is second:
            if stage == "execute":
                raise timeout
            if stage == "return":
                returned = {"status": "unconfirmed", "error": "仍在播放器"}
        return module.RecordedAttempt(folder, {"return": returned}, True, {}, [], True)

    mock_runner = SimpleNamespace(open_module=opened.append, select_case=select, capture_attempt=capture,
                                  start_case=lambda case, index: module.CaseRun(case, index, tmp_path),
                                  score_attempt=lambda _: module.CaseVerdict("passed", "片名正确"),
                                  publish_case=lambda state: state.last[1].status, cleanup=SimpleNamespace(path=None))
    monkeypatch.setattr(module, "load_config", lambda _path: cfg)
    monkeypatch.setattr(module, "load_cases", lambda *_args, **_kwargs: [first, second, third])
    monkeypatch.setattr(module, "AdbClient", lambda *_args: SimpleNamespace(device_state=lambda: SimpleNamespace(ok=True)))
    monkeypatch.setattr(module, "ModuleRunner", lambda *_args: mock_runner)
    monkeypatch.setattr(module, "update_case", lambda **fields: updates.append(fields))
    monkeypatch.setattr(module, "finish_batch", lambda: finished.append(True))
    assert module.run_module_realtime("test.csv", None, None) == (0 if stage == "return" else 1)
    assert opened == [first, third] and selected == [first, second, third]
    assert [case for case, _ in ran] == ([first, third] if stage == "select" else [first, second, third])
    assert finished == [True]
    if stage == "return":
        assert not [row for row in updates if row.get("status") == "error"]
    else:
        error, = [row for row in updates if row.get("status") == "error"]
        assert (error["case_id"], error["status"], error["error"]) == (second.case_id, "error", str(timeout))


def test_scoring_does_not_block_next_case_and_retries_after_the_first_pass(monkeypatch, tmp_path):
    first, second = video_case(1, "节目一"), video_case(2, "节目二")
    scoring_first = Event()
    next_case_started = Event()
    executed, published = [], {}
    monkeypatch.setattr(module, "update_case", lambda **_fields: None)

    def capture(selection, folder, number, _progress):
        if selection.case is second:
            assert scoring_first.wait(timeout=3)
            next_case_started.set()
        executed.append((selection.case.case_id, number))
        return module.RecordedAttempt(folder, {"return": {"status": "returned"}}, True,
                                      {"case": selection.case.case_id, "number": number}, [], True)

    def score(recorded):
        if recorded.request == {"case": first.case_id, "number": 1}:
            scoring_first.set()
            assert next_case_started.wait(timeout=3), "首条评分结束前应开始下一条"
            return module.CaseVerdict("failed", "节目不匹配")
        return module.CaseVerdict("passed", "片名正确")

    def publish(state):
        published[state.case.case_id] = [attempt["status"] for attempt in state.attempts]
        return state.last[1].status

    runner = SimpleNamespace(open_module=lambda _case: None,
        select_case=lambda cases, scratch: module.Selection(cases[0], scratch / "unused.png", "已定位", []),
        start_case=lambda case, index: module.CaseRun(case, index, tmp_path), capture_attempt=capture,
        score_attempt=score, publish_case=publish)
    assert module.run_case_queue(runner, [first, second], tmp_path) == ["passed", "passed"]
    assert executed == [(first.case_id, 1), (second.case_id, 1), (first.case_id, 2)]
    assert published == {first.case_id: ["failed", "passed"], second.case_id: ["passed"]}


@pytest.mark.parametrize("recovers", [True, False])
def test_navigation_recording_timeout_retries_without_device_input(monkeypatch, tmp_path, recovers):
    runner = object.__new__(module.ModuleRunner)
    runner.adb = object()
    runner.cfg = SimpleNamespace(capture=object())
    runner.ffmpeg = "ffmpeg"
    image = tmp_path / "navigation-00.png"
    captures = []

    def capture(_adb, _cfg, path, _ffmpeg):
        captures.append(path)
        if len(captures) == 1 or not recovers:
            raise module.AdbTimeoutError("录屏超时")
        path.write_bytes(b"PNG")

    monkeypatch.setattr(module, "record_view_frame", capture)
    monkeypatch.setattr(module, "time", SimpleNamespace(sleep=lambda _: None))
    if recovers:
        runner.record_view(image)
        assert image.read_bytes() == b"PNG"
    else:
        with pytest.raises(module.AdbTimeoutError, match="navigation-00.png 重试后仍超时"):
            runner.record_view(image)
    assert captures == [image, image]


def test_player_without_actual_title_does_not_pass():
    passed, _, _ = module.review_result({"decision": "passed", "reason": "看到了播放器"}, video=True)
    assert not passed


@pytest.mark.parametrize("text_mode", [False, True])
def test_click_dispatch_follows_wake_in_both_modes(monkeypatch, tmp_path, text_mode):
    runner = object.__new__(module.ModuleRunner)
    runner.ffmpeg, runner.wake_cache = "ffmpeg", None
    runner.cfg = SimpleNamespace(run=SimpleNamespace(use_text_interface=text_mode, wake_wait_sec=2),
        tts=SimpleNamespace(backend="sapi", voice="", rate=0, fallback_sapi=False, prefer_library=False, library_dir=""))
    order = []
    def synthesize(*_args, **_kwargs):
        assert not text_mode
        return SimpleNamespace(backend="sapi", path="click.wav")

    runner.adb = SimpleNamespace(send_sec_control_text=lambda text: order.append(text))
    monkeypatch.setattr(module, "synthesize_with_library", synthesize)
    monkeypatch.setattr(module, "_prepare_wake_attempts", lambda *_args, **_kwargs: [{"wav": "wake.wav"}])
    monkeypatch.setattr(module, "play_audio_file", lambda filename, **_kwargs: order.append(filename))
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: clock.now, sleep=lambda seconds: order.append(seconds)))

    def start_video():
        order.append("开始录屏")
        clock.now += 0.5

    runner.send_click("点击影片", tmp_path, case_id="MOD-001", after_wake=start_video,
                      before_dispatch=lambda: order.append("读取 S50 时间"))
    assert order == ["wake.wav", "开始录屏", 1.5, "读取 S50 时间", "点击影片" if text_mode else "click.wav"]


def test_click_attempts_can_reuse_synthesized_wake_audio(monkeypatch, tmp_path):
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


def test_text_click_is_not_dispatched_when_wake_cannot_be_synthesized(monkeypatch, tmp_path):
    runner = object.__new__(module.ModuleRunner)
    runner.cfg = SimpleNamespace(run=SimpleNamespace(use_text_interface=True))
    runner.wake_cache = None
    monkeypatch.setattr(module, "_prepare_wake_attempts", lambda *_args, **_kwargs: [{"backend": "sapi_fallback_beep"}])
    monkeypatch.setattr(module, "play_audio_file", lambda *_args, **_kwargs: pytest.fail("提示音不能作为唤醒词"))
    with pytest.raises(module.ModuleScanError, match="唤醒词合成失败"):
        runner.send_click("点击影片", tmp_path, case_id="MOD-001", after_wake=lambda: pytest.fail("不能开始录屏"),
                          before_dispatch=lambda: pytest.fail("不能下发点击"))
