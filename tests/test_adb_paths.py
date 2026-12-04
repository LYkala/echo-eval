from datetime import datetime, timezone
from shlex import split
from subprocess import CompletedProcess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from echo_eval.capture.screenrecord import _device_posix
from echo_eval.device import adb as adb_module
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


@pytest.fixture
def adb_clock(monkeypatch):
    clock = SimpleNamespace(now=0.0)

    def sleep(seconds):
        clock.now += seconds

    monkeypatch.setattr(adb_module.time, "monotonic", lambda: clock.now)
    monkeypatch.setattr(adb_module.time, "sleep", sleep)
    return clock


def test_connect_checks_ready_state_after_final_attempt(monkeypatch, adb_clock):
    adb = AdbClient("192.0.2.42:5555", adb_path="adb")
    calls = []
    attempts = 0

    def run(args, *, check, timeout):
        nonlocal attempts
        calls.append((args[0], check, timeout))
        if args[0] == "connect":
            assert args[1] == adb.serial
            attempts += 1
            if attempts == 2:
                adb_clock.now += 0.7
            return CompletedProcess(args, 0, "", "")
        row = f"{adb.serial}\tdevice\n" if attempts == 2 else ""
        return CompletedProcess(args, 0, "List of devices attached\n" + row, "")

    monkeypatch.setattr(adb, "run", run)

    assert adb.connect(timeout_sec=1).ok
    assert adb_clock.now > 1
    assert calls == [
        ("connect", False, 1.0), ("devices", True, 3.0),
        ("connect", False, pytest.approx(0.6)), ("devices", True, 3.0),
    ]


def test_connect_retries_transient_adb_failures(monkeypatch, adb_clock):
    adb = AdbClient("192.0.2.42:5555", adb_path="adb")
    run = Mock(side_effect=[
        AdbError("ADB connect timed out"),
        AdbError("ADB device list timed out"),
        CompletedProcess([], 0, "connected", ""),
        CompletedProcess([], 0, f"List of devices attached\n{adb.serial}\tdevice\n", ""),
    ])
    monkeypatch.setattr(adb, "run", run)

    assert adb.connect(timeout_sec=15).serial == adb.serial
    assert [call.kwargs["timeout"] for call in run.call_args_list] == [5.0, 3.0, 5.0, 3.0]


def test_connect_preserves_last_connect_and_probe_errors(monkeypatch, adb_clock):
    adb = AdbClient("192.0.2.42:5555", adb_path="adb")
    run = Mock(side_effect=[CompletedProcess([], 1, "", "Connection refused"), AdbError("ADB daemon timed out")])
    monkeypatch.setattr(adb, "run", run)

    with pytest.raises(AdbError) as failure:
        adb.connect(timeout_sec=0.1)

    assert "当前状态=missing" in str(failure.value)
    assert "adb connect: Connection refused" in str(failure.value)
    assert "adb devices: ADB daemon timed out" in str(failure.value)
