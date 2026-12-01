"""Unit tests for scrcpy capture config and command building."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock

import pytest

from echo_eval.capture import scrcpy_record
from echo_eval.capture.scrcpy_record import ScrcpyError, ScrcpyRecording, build_scrcpy_cmd, wait_scrcpy_started
from echo_eval.config import load_config
from echo_eval.runner.excel_runner import _mos_use_video_deferred


def test_build_scrcpy_cmd_includes_aac_for_huawei():
    out = Path("/tmp/echo_eval_scrcpy_test.mp4")
    cmd = build_scrcpy_cmd(
        scrcpy_bin="scrcpy",
        serial="192.168.1.2:5555",
        out_mp4=out,
        duration_sec=20,
        audio_codec="aac",
        audio_encoder="OMX.google.aac.encoder",
        require_audio=True,
    )
    assert "--no-window" in cmd
    assert "--no-playback" in cmd
    assert "--require-audio" in cmd
    assert "--audio-codec=aac" in cmd
    assert "--audio-encoder=OMX.google.aac.encoder" in cmd
    assert any(c.startswith("--record=") for c in cmd)
    assert "--time-limit=20" in cmd
    assert not any(c.startswith("--audio-source=") for c in cmd)


def test_device_example_defaults_scrcpy(tmp_path: Path):
    example = Path("configs/device.yaml.example")
    assert example.is_file()
    dest = tmp_path / "device.yaml"
    dest.write_text(example.read_text(encoding="utf-8"), encoding="utf-8")
    cfg = load_config(dest)
    assert cfg.capture.backend == "scrcpy"
    assert cfg.capture.use_scrcpy
    assert cfg.capture.scrcpy_audio_codec == "aac"
    assert cfg.mos.source == "video"
    assert cfg.mos.ignore_non_speech is True
    assert _mos_use_video_deferred(cfg) is True

    cfg.capture.backend = "screenrecord"
    # source=video still defers even without scrcpy
    assert _mos_use_video_deferred(cfg) is True
    cfg.mos.source = "auto"
    assert _mos_use_video_deferred(cfg) is False
    cfg.mos.source = "host_mic"
    assert _mos_use_video_deferred(cfg) is False


def test_wait_scrcpy_started_requires_nonempty_recording(tmp_path, monkeypatch):
    output = tmp_path / "capture.mp4"
    output.touch()
    meta = ScrcpyRecording(str(output), 1, 0, 10, [])
    proc = Mock()
    proc.poll.return_value = None
    sleep = Mock(side_effect=lambda _: output.write_bytes(b"header"))
    monkeypatch.setattr(scrcpy_record.time, "sleep", sleep)

    wait_scrcpy_started(proc, meta)

    sleep.assert_called_once()


def test_wait_scrcpy_started_fails_when_recording_never_begins(tmp_path):
    meta = ScrcpyRecording(str(tmp_path / "capture.mp4"), 1, 0, 10, [])
    proc = Mock()
    proc.poll.return_value = None

    with pytest.raises(ScrcpyError, match="初始化录屏超时"):
        wait_scrcpy_started(proc, meta, timeout_sec=0)

    proc.poll.return_value = proc.returncode = 1
    proc.communicate.return_value = ("", "encoder failed")
    with pytest.raises(ScrcpyError, match="encoder failed"):
        wait_scrcpy_started(proc, meta)
