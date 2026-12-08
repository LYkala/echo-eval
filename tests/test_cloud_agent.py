import json
import sys
from types import SimpleNamespace

import pytest

from echo_eval import cloud_agent
from echo_eval.device.adb import AdbError, DeviceState


def test_agent_claims_after_websocket_notification(tmp_path, monkeypatch):
    origin = "ws://192.0.2.10:8780"
    agent_id = "s50-site"
    token = "test-token-" + "0" * 32
    claims = []

    def claim(client, action, **payload):
        assert client.transport.endpoint == origin + "/ws/agent"
        assert client.transport.headers == {"Authorization": f"Bearer {token}", "X-Echo-Agent": agent_id}
        claims.append((action, payload))
        if action == "claim":
            raise KeyboardInterrupt
        return {"ok": True}

    monkeypatch.setattr(sys, "argv", ["cloud_agent", "--cloud", origin, "--work", str(tmp_path)])
    monkeypatch.setenv("ECHO_EVAL_AGENT_ID", agent_id)
    monkeypatch.setenv("ECHO_EVAL_AGENT_TOKEN", token)
    monkeypatch.setattr(cloud_agent, "check_device_status", lambda _: (True, "device ready", "192.0.2.42"))
    monkeypatch.setattr(cloud_agent.CloudClient, "post", claim)
    monkeypatch.setattr(cloud_agent.CloudClient, "state", lambda _: (1, {"ready": bool(claims)}))

    cloud_agent.main()

    assert claims == [(action, {"deviceOk": True, "detail": "device ready", "s50Ip": "192.0.2.42",
                                "envCheckSupported": True, "voiceBatch": cloud_agent.os.name == "nt"})
                      for action in ("heartbeat", "claim")]


@pytest.mark.parametrize(("serial", "expected_ip"), [
    ("192.0.2.42:5555", "192.0.2.42"),
    ("[2001:0db8::2]:5555", "2001:db8::2"),
    ("[fe80::21%en0]:5555", "fe80::21"),
    ("127.0.0.1:5555", None),
    ("s50.local:5555", None),
    ("device-usb-id", None),
])
def test_agent_uses_only_confirmed_ip_literal_from_ready_adb_device(monkeypatch, serial, expected_ip):
    adb = SimpleNamespace(device_state=lambda: DeviceState(serial=serial, state="device"))
    monkeypatch.setattr(cloud_agent, "AdbClient", lambda *_args, **_options: adb)
    config = cloud_agent.REPO_ROOT / "configs" / "device.yaml.example"

    ok, detail, ip = cloud_agent.check_device_status(config)

    assert ok is True
    assert ip == expected_ip
    assert cloud_agent.check_device(config) == (ok, detail)


def test_agent_reports_the_ready_state_returned_by_adb_reconnect(monkeypatch):
    probes = iter([None])
    device_ip = "192.0.2.42"
    adb = SimpleNamespace(device_state=lambda: next(probes),
                          connect=lambda **_options: DeviceState(serial=f"{device_ip}:5555", state="device"))
    monkeypatch.setattr(cloud_agent, "AdbClient", lambda *_args, **_options: adb)
    config = cloud_agent.REPO_ROOT / "configs" / "device.yaml.example"

    assert cloud_agent.check_device_status(config) == (True, "现场 S50 ADB 检查完成", device_ip)


def test_agent_clears_address_and_logs_detail_when_adb_cannot_reconnect(monkeypatch, capsys):
    def failed_connect(**_options):
        raise AdbError("mock connection error")

    adb = SimpleNamespace(device_state=lambda: DeviceState(serial="192.0.2.42:5555", state="offline"),
                          connect=failed_connect)
    monkeypatch.setattr(cloud_agent, "AdbClient", lambda *_args, **_options: adb)
    config = cloud_agent.REPO_ROOT / "configs" / "device.yaml.example"

    assert cloud_agent.check_device_status(config) == (False, "现场设备不可用 (AdbError)", None)
    assert "mock connection error" in capsys.readouterr().out


def test_startup_adb_failure_recovers_in_same_session(tmp_path, monkeypatch):
    origin = "ws://192.0.2.10:8780"
    device_ip = "192.0.2.42"
    statuses = iter([(False, "ADB 正在启动", None), (True, "已连接", device_ip)])
    reports = []
    now = 0.0

    def post(_client, action, **payload):
        assert action == "heartbeat"
        reports.append(payload)
        return {"ok": True}

    def wait(_client, _revision, timeout):
        nonlocal now
        if len(reports) == 2:
            raise KeyboardInterrupt
        assert timeout == 3
        now += timeout

    monkeypatch.setattr(sys, "argv", ["cloud_agent", "--cloud", origin, "--work", str(tmp_path)])
    monkeypatch.setenv("ECHO_EVAL_AGENT_TOKEN", "test-token-" + "0" * 32)
    monkeypatch.setattr(cloud_agent, "check_device_status", lambda _path: next(statuses))
    monkeypatch.setattr(cloud_agent.CloudClient, "state", lambda _client: (1, {"ready": False}))
    monkeypatch.setattr(cloud_agent.CloudClient, "post", post)
    monkeypatch.setattr(cloud_agent, "wait_for_change", wait)
    monkeypatch.setattr(cloud_agent.time, "monotonic", lambda: now)

    cloud_agent.main()

    assert reports == [
        {"deviceOk": False, "detail": "ADB 正在启动", "s50Ip": None, "envCheckSupported": True, "voiceBatch": cloud_agent.os.name == "nt"},
        {"deviceOk": True, "detail": "已连接", "s50Ip": device_ip, "envCheckSupported": True, "voiceBatch": cloud_agent.os.name == "nt"},
    ]


def test_active_worker_reports_offline_s50_without_reconnecting(tmp_path, monkeypatch):
    class Worker:
        returncode = None

        def poll(self):
            return self.returncode

    class Client:
        def state(self):
            return 1, {"jobId": "job_test", "command": None}

        def post(self, action, **payload):
            if action == "heartbeat":
                messages.append(payload)
                worker.returncode = 0
            return {}

    def get_state(args, *, check, timeout):
        assert args == ["-s", "192.0.2.42:5555", "get-state"]
        assert not check
        assert timeout == 3
        return SimpleNamespace(returncode=1, stdout="offline")

    worker = Worker()
    messages = []
    (tmp_path / "device.json").write_text('{"adb":{"host":"192.0.2.42"}}', encoding="utf-8")
    adb = SimpleNamespace(serial="192.0.2.42:5555", run=get_state)
    monkeypatch.setattr(cloud_agent, "AdbClient", lambda *_args, **_options: adb)
    monkeypatch.setattr(cloud_agent, "HEARTBEAT_INTERVAL", 0)
    monkeypatch.setattr(cloud_agent, "wait_for_change", lambda *_args: None)
    job = {"id": "job_test", "claimId": "test"}

    assert cloud_agent.monitor_worker(Client(), job, tmp_path, worker, set()) is False
    assert messages == [{"deviceOk": False, "detail": "S50 ADB 未连接", "s50Ip": None, "envCheckSupported": True, "voiceBatch": cloud_agent.os.name == "nt"}]


def test_worker_start_checks_pause_before_launch(tmp_path, monkeypatch):
    class Client:
        def download(self, job, kind, dest):
            assert kind == "dataset"
            dest.write_text("case_id\ntest\n", encoding="utf-8")

        def post(self, action, **payload):
            assert action == "progress"
            return {"command": "pause"}

    marker = tmp_path / "active.json"
    job = {"id": "job_test", "extension": ".csv", "claimId": "test", "backend": "mock",
           "caseIds": ["含逗号,用例", "case-two"],
           "params": {"use_text_interface": True}}
    launched = object()

    def popen(args, *, env, **kwargs):
        assert (tmp_path / "pause").exists()
        assert cloud_agent.read_json(marker)["state"] == "executing"
        assert args[-2:] == ["--case-ids-file", str(tmp_path / "case-ids.json")]
        assert json.loads((tmp_path / "case-ids.json").read_text(encoding="utf-8")) == job["caseIds"]
        assert env["ECHO_EVAL_APP_CLEANUP_FILE"] == str(tmp_path / "case-apps.json")
        return launched

    monkeypatch.setattr(cloud_agent.subprocess, "Popen", popen)
    config = cloud_agent.REPO_ROOT / "configs" / "device.yaml.example"
    assert cloud_agent.start_worker(Client(), job, tmp_path, config, marker) is launched


def test_finished_upload_preserves_case_even_when_video_exceeds_limit(tmp_path, monkeypatch):
    class Client:
        def __init__(self):
            self.uploads = []
            self.messages = []

        def upload(self, job, case_id, name, file):
            self.uploads.append(name)

        def post(self, action, **payload):
            self.messages.append((action, payload))
            return {"ok": True}

    monkeypatch.setattr(cloud_agent, "MAX_EVIDENCE_BYTES", 2)
    job = {"id": "job_test", "attempt": 1, "claimId": "test"}
    folder = tmp_path / job["id"] / "1"
    case = folder / "captures" / "example"
    case.mkdir(parents=True)
    (case / "case.json").write_text("{}", encoding="utf-8")
    (case / "capture.mp4").write_bytes(b"oversized")
    cloud_agent.write_json(folder / "progress.json", {"cases": [
        {"case_id": "reported", "status": "passed"},
        {"case_id": "new", "status": "passed", "run_dir": str(case)},
    ]})
    client = Client()
    marker = tmp_path / "active.json"
    existing = {"job": job, "state": "finished", "exitCode": 0, "uploadedCases": ["reported"]}

    cloud_agent.run_claim(client, existing, marker, tmp_path / "unused.yaml", recover=False)

    assert client.uploads == ["case.json"]
    action, data = client.messages[0]
    assert action == "progress"
    assert [row["case_id"] for row in data["results"]] == ["new"]
    assert data["results"][0]["passed"] is True
    assert "capture.mp4" in data["results"][0]["evidence_warning"]
    assert client.messages[1][0] == "finish"
    assert not marker.exists()


def test_stop_runs_site_app_cleanup_after_worker_exits(tmp_path, monkeypatch):
    events = []

    class Worker:
        returncode = None

        def poll(self):
            return self.returncode

    class Client:
        def state(self):
            return 1, {"jobId": "job_test", "command": "stop"}

        def post(self, action, **payload):
            if action == "progress":
                return {"command": "stop"}
            assert payload["stopped"] is True
            events.append("finished")

    worker = Worker()
    job = {"id": "job_test", "attempt": 1, "claimId": "test"}

    def stop(process):
        process.returncode = 2
        events.append("stopped")

    def start(client, job, folder, config, marker, relay):
        (folder / "case-apps.json").touch()
        return worker

    def cleanup(cfg, journal):
        assert worker.poll() == 2
        assert cfg.endswith("device.json")
        assert journal.endswith("case-apps.json")
        events.append("cleaned")

    monkeypatch.setattr(cloud_agent, "start_worker", start)
    monkeypatch.setattr(cloud_agent, "stopped_process", stop)
    monkeypatch.setattr(cloud_agent, "cleanup_interrupted_job", cleanup)
    cloud_agent.run_claim(Client(), {"job": job, "state": "claimed"}, tmp_path / "active.json",
                          tmp_path / "device.yaml", recover=False)
    assert events == ["stopped", "cleaned", "finished"]
