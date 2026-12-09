from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock
import sys
import json
import pytest
from pathlib import Path

from echo_eval import cloud_agent
from echo_eval.cloud_agent import case_rows
from echo_eval.runner import cloud_voice
from echo_eval.runner import dialogue_voice
from echo_eval.judge import dialogue_quality, model_settings


@pytest.mark.parametrize("mode", ["adb", "voice"])
def test_worker_wakes_once_before_two_questions(tmp_path, monkeypatch, mode):
    from unittest.mock import MagicMock

    played = []
    sound = SimpleNamespace(SND_FILENAME=1, SND_NODEFAULT=2,
                            PlaySound=lambda file, flags: played.append(Path(file).name))
    monkeypatch.setitem(sys.modules, "winsound", sound)
    wav = tmp_path / "sample.wav"
    wav.write_bytes(b"fake")
    args = SimpleNamespace(wake_mode=mode, wake=wav, audio_dir=tmp_path, observe=1, wake_timeout=1)
    rows = [SimpleNamespace(input_text="question", turn=n, metadata={}) for n in (1, 2)]
    case = SimpleNamespace(case_id="145", rounds=rows)
    stream = MagicMock()
    stream.items = []
    stream.mark.return_value = 0
    stream.detected_key.return_value = None
    stream.wait_voice_wake.return_value = dict(event="WAKE_ACCEPTED", request_id="fresh", device_pid=23)
    receipt = "INSTRUMENTATION_RESULT: command=wake\nINSTRUMENTATION_RESULT: outcome=OPENED\n" \
              "INSTRUMENTATION_RESULT: connected=true\nINSTRUMENTATION_RESULT: pid=23\nINSTRUMENTATION_CODE: -1"
    adb = stream.adb
    adb.serial = "test"
    adb.shell.side_effect = lambda cmd, **kw: SimpleNamespace(
        stdout="23" if cmd.startswith("pidof ") else receipt, stderr="", returncode=0)
    monkeypatch.setattr(dialogue_voice.progress, "update_case", Mock())
    monkeypatch.setattr(dialogue_voice, "log_cursor", Mock(return_value=(0, None)))
    monkeypatch.setattr(dialogue_voice, "audio_file", Mock(return_value=wav))
    monkeypatch.setattr(dialogue_voice, "CaseTimingStream", Mock(return_value=stream))
    monkeypatch.setattr(dialogue_voice, "WindowsMicrophone", lambda _: nullcontext(SimpleNamespace(levels=[])))
    monkeypatch.setattr(dialogue_voice, "ensure_wake_service", Mock(return_value=dict(pid=23, already_running=True)))
    monkeypatch.setattr(dialogue_voice, "read_players", Mock(return_value=[]))
    monkeypatch.setattr(dialogue_voice, "wait_for_reply", Mock(return_value=("follow_up_ready", [])))
    monkeypatch.setattr(dialogue_voice, "analyze_first_sound", Mock())
    wake = None
    seen = set()
    for row in rows:
        result = dialogue_voice.capture_case(args, case, 1, tmp_path / str(row.turn), seen, True,
                                             row=row, inherited_wake=wake, session_adb=adb, close_at_end=False,
                                             wait_after_missing_asr=False)
        assert result["question_playback_completed"]
        wake = result["wake_event"]
    assert result["inherited_session"]
    stream.wait_voice_wake.assert_called_once()
    commands = [c.args[0] for c in adb.shell.call_args_list if "adbVoice wake" in c.args[0]]
    assert len(commands) == int(mode == "adb")
    assert played == (["wake.wav"] if mode == "voice" else []) + ["question.wav", "question.wav"]


def test_direct_adb_wake_requires_new_admission():
    stream = Mock()
    stream.adb.shell.return_value = SimpleNamespace(returncode=0, stderr="", stdout=(
        "INSTRUMENTATION_RESULT: command=wake\nINSTRUMENTATION_RESULT: outcome=OPENED\n"
        "INSTRUMENTATION_RESULT: connected=true\nINSTRUMENTATION_RESULT: pid=23\nINSTRUMENTATION_CODE: -1"))
    stream.wait_voice_wake.return_value = None
    result = {}
    assert dialogue_voice.adb_dialogue_wake(stream, 7, set(), 23, result, Mock()) is None
    assert not result["adb_wake"]["ok"]
    assert "WAKE_ACCEPTED" in result["adb_wake"]["error"]


def test_rerun_scope_uses_original_voice_manifest(tmp_path):
    from zipfile import ZipFile
    from echo_eval.cases.cloud_voice_dataset import case_ids

    path = tmp_path / "dataset.zip"
    with ZipFile(path, "w") as out:
        out.writestr("nested/CASES.csv", "id,turn,expected_text\n79,1,first\n3,1,next\n79,2,follow-up\n12,1,last\n")
    assert case_ids(path) == ["79", "3", "12"]
    assert case_ids(path, "12,79") == ["79", "12"]
    with ZipFile(path, "a") as out:
        out.writestr("other/cases.csv", "id,turn,expected_text\n1,1,other\n")
    with pytest.raises(ValueError, match="cases.csv"):
        case_ids(path)


def test_audio_settings_mask_and_preserve_key(tmp_path, monkeypatch):
    path = tmp_path / "models.json"
    path.write_text('{"models":{}}', encoding="utf8")
    monkeypatch.setenv("VL_EVAL_CONFIG", str(path))
    entry = model_settings.public_model_settings()["models"]["audio_mos"]
    with pytest.raises(model_settings.ModelSettingsValidationError):
        model_settings.save_model_settings("audio_mos", entry)
    public = model_settings.save_model_settings("audio_mos", dict(entry, api_key="audio-test-key"))
    masked = public["models"]["audio_mos"]
    assert masked["api_key"] == "********"
    model_settings.save_model_settings("audio_mos", dict(masked, model_id="new-model"))
    assert dialogue_quality.configured(path, "audio_mos")["api_key"] == "audio-test-key"
    with pytest.raises(model_settings.ModelSettingsValidationError):
        model_settings.save_model_settings("audio_mos", dict(masked, base_url="https://example.org/audio"))


@pytest.mark.parametrize("cloud_audio", [True, False])
def test_worker_selects_cloud_audio_only_when_configured(tmp_path, monkeypatch, cloud_audio):
    client = Mock()
    client.post.return_value = {}
    job = dict(id="job_test", extension=".zip", claimId="test", taskType="dialogue-voice", backend="vl")
    if cloud_audio:
        job["audioMosModel"] = "configured-model"
    monkeypatch.setattr(cloud_agent, "dataset_dir", lambda *a: tmp_path)
    monkeypatch.delenv("ECHO_EVAL_AUDIO_PROFILE", raising=False)
    launch = Mock()
    monkeypatch.setattr(cloud_agent.subprocess, "Popen", launch)
    cloud_agent.start_worker(client, job, tmp_path, cloud_agent.REPO_ROOT/"configs/device.yaml.example",
                             tmp_path/"marker.json", ("http://127.0.0.1:18181/v1", "short-lived-token"))
    env = launch.call_args.kwargs["env"]
    profiles = json.loads(Path(env["VL_EVAL_CONFIG"]).read_text("utf8"))["models"]
    assert "vl_eval" in profiles
    if cloud_audio:
        assert env["ECHO_EVAL_AUDIO_PROFILE"] == "audio_mos"
        assert profiles["audio_mos"]["model_id"] == "configured-model"
        assert profiles["audio_mos"]["api_key"] == "short-lived-token"
        assert profiles["audio_mos"]["base_url"].endswith("/v1/audio-mos")
    else:
        assert "audio_mos" not in profiles and "ECHO_EVAL_AUDIO_PROFILE" not in env


def test_dialogue_text_reads_saved_web_profile(tmp_path, monkeypatch):
    path = tmp_path / "test-model.json"
    path.write_text(json.dumps({"models": {"vl_eval": {}}}), encoding="utf8")
    monkeypatch.setenv("VL_EVAL_CONFIG", str(path))
    model_settings.save_model_settings("vl_eval", {
        "model_id": "test-model", "base_url": "http://127.0.0.1:1234/v1", "api_key": "test-only",
    })
    model = dialogue_quality.configured(path, "vl_eval")
    assert model["model_id"] == "test-model"
    monkeypatch.setattr(dialogue_quality, "chat_vision", lambda *args, **kwargs: json.dumps({
        **dict.fromkeys(dialogue_quality.DIMENSIONS, 4), "reason": "test",
    }))
    assert dialogue_quality.request_score(model, "text", {"question": "test"})["score"] == 80


def test_upload_failed_and_stopped_voice_case(tmp_path):
    case = tmp_path / "captures" / "voice-test" / "1"
    expected = {"turn-1/steps/microphone.wav", "turn-1/voice.json", "turn-1/timeline.json"}
    for name in expected | {"turn-1/steps/question.wav", "turn-1/device.log", "screen/capture.mp4", "screen/capture-status.json", "screen/screen.mp4"}:
        file = case / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.touch()
    client = Mock()
    job = {"taskType": "dialogue-voice"}
    row = {"case_id": "12", "status": "running", "run_dir": str(case)}
    progress = {"cases": [row]}
    assert not case_rows(client, job, tmp_path, progress, set())
    assert case_rows(client, job, tmp_path, progress, set(), final=True)[0]["passed"] is None
    assert {call.args[2] for call in client.upload.call_args_list} == expected
    client.reset_mock()
    job["voiceCaseVideo"] = True
    expected.update(("capture.mp4", "capture-status.json"))
    row["status"] = "failed"
    assert not case_rows(client, job, tmp_path, progress, {"12"})
    assert case_rows(client, job, tmp_path, progress, set())[0]["passed"] is False
    assert {call.args[2] for call in client.upload.call_args_list} == expected


@pytest.mark.parametrize("video", [True, False])
def test_cloud_capture_enables_live_scoring(tmp_path, monkeypatch, video):
    dest = tmp_path / "captures"
    monkeypatch.setattr(sys, "argv", ["worker", "--data", str(tmp_path / "dataset.csv"),
                                     "--config", "device.json", "--output", str(dest), "--case-id", "12"])
    cfg = SimpleNamespace(adb=SimpleNamespace(resolved_serial="S50", adb_path="adb"),
                          capture=SimpleNamespace(dialogue_case_video=video, dialogue_reply_quiet_sec=9))
    interrupt = Mock()
    monkeypatch.setattr(cloud_voice, "enable_recorder_interrupt", interrupt)
    monkeypatch.setattr(cloud_voice, "load_config", lambda _: cfg)
    monkeypatch.setattr(cloud_voice, "voice_serial_lock", lambda _: nullcontext())
    monkeypatch.setattr(cloud_voice, "find_model_config_path", lambda: tmp_path / "model.yaml")
    def capture(args):
        assert args.case_video is video and args.reply_quiet_seconds == 9
        assert interrupt.call_count == int(video)
        assert args.case_id == "12" and args.wait_for_quality and args.wake.is_file()
        assert not getattr(args, "no_quality", False)
        assert args.quality_model_config == tmp_path / "model.yaml"
        assert args.audio_dir == tmp_path / "audio"
        return 1
    monkeypatch.setattr(cloud_voice, "run", capture)
    assert cloud_voice.main() == 1


def test_live_voice_report_upload_retries_and_only_publishes_changes(tmp_path):
    from urllib.error import URLError
    q = tmp_path / "captures/voice-test/quality"
    q.mkdir(parents=True)
    summary = q / "summary.json"
    summary.write_text('{"processed_rounds":1}')
    versions, published = {}, []
    client = Mock()
    client.upload.side_effect = URLError("offline")
    job = {"taskType": "dialogue-voice"}
    def sync():
        cloud_agent.upload_results(client, job, tmp_path, {}, set(), live_versions=versions)
    with pytest.raises(URLError):
        sync()
    assert not versions
    client.upload.side_effect = lambda job, case, name, file: published.append((name, json.loads(file.read_bytes())))
    sync()
    sync()
    summary.write_text('{"processed_rounds":12}')
    sync()
    assert published == [("batch/quality/summary.json", {"processed_rounds": n}) for n in (1, 12)]


def test_offline_worker_stops_after_grace(tmp_path, monkeypatch):
    from urllib.error import URLError
    now = [0.0]
    client = Mock()
    client.state.return_value = (1, {})
    client.post.side_effect = URLError("offline")
    worker = Mock()
    worker.poll.return_value = None
    stop = Mock()
    def wait(*args):
        assert (tmp_path / "pause").exists()
        now[0] += 10
        assert now[0] <= 60
    monkeypatch.setattr(cloud_agent.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(cloud_agent, "wait_for_change", wait)
    monkeypatch.setattr(cloud_agent, "stopped_process", stop)
    assert cloud_agent.monitor_worker(client, {"id": "job_test", "claimId": "test"}, tmp_path, worker, set())
    assert now[0] == 60
    stop.assert_called_once_with(worker)
