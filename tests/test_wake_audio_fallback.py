import json
from unittest.mock import Mock

import pytest

from echo_eval.cases.excel_cases import EvalCase
from echo_eval.config import load_config
from echo_eval.runner import excel_runner
from echo_eval.stimulus import wake_audio
from echo_eval.stimulus.tts import TtsResult, _write_silence_wav


@pytest.fixture
def wake_config(tmp_path, monkeypatch):
    source = tmp_path / "device.json"
    source.write_text(json.dumps({
        "adb": {"host": "s50"},
        "capture": {"local_dir": str(tmp_path / "captures"), "ffmpeg_path": "site-ffmpeg"},
        "precondition": {"enabled": False},
        "run": {"wake_enabled": True, "wake_text": "测试唤醒词"},
        "tts": {"backend": "edge", "voice": "selected-voice", "rate": 2,
                "library_dir": "selected-library", "fallback_sapi": False},
    }), encoding="utf-8")
    monkeypatch.setattr(wake_audio, "WAKE_AUDIO_DIR", tmp_path / "recordings")
    return load_config(source)


def make_synthesizer(monkeypatch):
    def synthesize(text, out, **args):
        _write_silence_wav(out)
        return TtsResult(str(out), "library", text, 0.5, args["voice"])

    mock = Mock(side_effect=synthesize)
    monkeypatch.setattr(excel_runner, "synthesize_with_library", mock)
    return mock


def test_recordings_take_precedence_over_tts_for_both_attempts(tmp_path, monkeypatch, wake_config):
    entries = []
    for digit in ("1", "2"):
        folder = wake_audio.WAKE_AUDIO_DIR / f"{digit * 8}-1111-1111-1111-{digit * 12}"
        recording = folder / "recording.wav"
        _write_silence_wav(recording)
        (folder / "meta.json").write_text(json.dumps({"name": f"Recording {digit}"}), encoding="utf-8")
        entries.append(recording)
    monkeypatch.setattr(wake_audio, "available_wake_audio", lambda _root: entries.copy())
    flip_attempts = iter((False, True))

    def shuffle_recordings(choices):
        if next(flip_attempts):
            choices.reverse()

    shuffle = Mock(side_effect=shuffle_recordings)
    monkeypatch.setattr(wake_audio.random, "shuffle", shuffle)
    synthesize = make_synthesizer(monkeypatch)
    steps = tmp_path / "case" / "steps"
    steps.mkdir(parents=True)

    attempts = excel_runner._prepare_wake_attempts(wake_config, steps, excel_runner._WakeAudioCache())

    assert [item["recording_name"] for item in attempts] == ["Recording 1", "Recording 2"]
    assert all(item["source"] == item["backend"] == "recording" for item in attempts)
    assert [item["wav"] for item in attempts] == [str(steps / "wake_1.wav"), str(steps / "wake_2.wav")]
    assert shuffle.call_count == 2
    synthesize.assert_not_called()


@pytest.mark.parametrize("async_mode", [False, True])
def test_batch_synthesizes_one_fallback_clip_and_reuses_it_for_each_case_and_retry(
    async_mode, tmp_path, monkeypatch, wake_config,
):
    wake_config.run.judge_async = async_mode
    synthesize = make_synthesizer(monkeypatch)
    attempts_by_case = {}

    def capture(case, cfg, *, wake_audio_cache, **_kwargs):
        steps = cfg.capture.local_root() / case.case_id / "steps"
        steps.mkdir(parents=True)
        attempts_by_case[case.case_id] = excel_runner._prepare_wake_attempts(cfg, steps, wake_audio_cache)
        return case

    def judge(case, _cfg, **_kwargs):
        return excel_runner.RunResult(case.case_id, case.name, True, "")

    monkeypatch.setattr(excel_runner, "load_config", lambda *_: wake_config)
    monkeypatch.setattr(excel_runner, "load_cases", lambda *_, **_kwargs: [EvalCase("case1", "第一条"), EvalCase("case2", "第二条")])
    monkeypatch.setattr(excel_runner, "capture_one_case", capture)
    monkeypatch.setattr(excel_runner, "judge_one_capture", judge)

    summary = excel_runner.run_excel(tmp_path / "cases.csv", judge_backend="mock")

    assert summary.passed_count == 2
    first_wav = wake_config.capture.local_root() / "case1" / "steps" / "wake.wav"
    second_wav = wake_config.capture.local_root() / "case2" / "steps" / "wake.wav"
    synthesize.assert_called_once_with(
        "测试唤醒词", first_wav, backend="edge", voice="selected-voice", rate=2,
        case_id="_wake_", step_index=0, ffmpeg_path="site-ffmpeg", fallback_sapi=False,
        prefer_library=True, library_dir="selected-library",
    )
    for case, wav in (("case1", first_wav), ("case2", second_wav)):
        assert attempts_by_case[case] == [{
            "wav": str(wav), "duration_sec": 0.5, "backend": "library", "source": "tts", "voice": "selected-voice",
        }] * 2
    assert first_wav.read_bytes() == second_wav.read_bytes()
    assert not wake_audio.WAKE_AUDIO_DIR.exists()
