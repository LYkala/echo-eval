from datetime import datetime, timezone
from shlex import split
from subprocess import CompletedProcess
from unittest.mock import Mock

import pytest

from echo_eval.capture.screenrecord import _device_posix
from echo_eval.device.adb import AdbClient, AdbError, _remote_arg


def test_double_slash_for_pull():
    assert _remote_arg("/sdcard/echo_eval/a.mp4") == "//sdcard/echo_eval/a.mp4"
    assert _device_posix("/sdcard/echo_eval/a.mp4") == "//sdcard/echo_eval/a.mp4"


def test_device_system_time_preserves_subseconds(monkeypatch):
    adb = AdbClient("test-device", adb_path="adb")
    shell = Mock(return_value=CompletedProcess([], 0, "1700000000.123456789\r\n", ""))
    monkeypatch.setattr(adb, "shell", shell)

    assert adb.device_system_time() == datetime(
        2023, 11, 14, 22, 13, 20, 123456, tzinfo=timezone.utc
    )
    shell.assert_called_once_with("date +%s.%N", timeout=5)


def test_device_system_time_rejects_output_without_subseconds(monkeypatch):
    adb = AdbClient("test-device", adb_path="adb")
    shell = Mock(return_value=CompletedProcess([], 0, "1700000000.%N\n", ""))
    monkeypatch.setattr(adb, "shell", shell)

    with pytest.raises(AdbError, match="亚秒系统时间"):
        adb.device_system_time()


def test_read_secperf_falls_back_to_system_log(monkeypatch):
    adb = AdbClient("test-device", adb_path="adb")
    run = Mock(side_effect=[AdbError("run-as unavailable"), CompletedProcess([], 0, b"epochMs=12", b"")])
    monkeypatch.setattr(adb, "run", run)

    assert adb.read_secperf_log() == "epochMs=12"
    run.assert_called_with(["-s", "test-device", "exec-out", "cat", "/data/asr/secperf.log"], timeout=15, text=False)


def test_send_text_passes_utterance_as_one_remote_argument(monkeypatch):
    adb = AdbClient("test-device", adb_path="adb")
    shell = Mock(return_value=CompletedProcess([], 0, "Broadcast completed: result=0", ""))
    monkeypatch.setattr(adb, "shell", shell)
    utterance = "查找 ‘乐队’ 例子 'A' \"B\" $text"

    adb.send_sec_control_text(utterance)

    assert split(shell.call_args.args[0]) == [
        "am", "broadcast", "-n", "com.huawei.aisf.voiceassistant/.runtime.SecControlTestReceiver",
        "--es", "text", utterance,
    ]


def test_send_text_reports_service_error_even_with_zero_exit_code(monkeypatch):
    adb = AdbClient("test-device", adb_path="adb")
    shell = Mock(return_value=CompletedProcess([], 0, "", "Error: receiver unavailable"))
    monkeypatch.setattr(adb, "shell", shell)

    with pytest.raises(AdbError, match="S50 文字接口调用失败"):
        adb.send_sec_control_text("滑动到播客")
