import json
import sys

from echo_eval import cloud_agent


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
    monkeypatch.setattr(cloud_agent, "check_device", lambda _: (True, "device ready"))
    monkeypatch.setattr(cloud_agent.CloudClient, "post", claim)
    monkeypatch.setattr(cloud_agent.CloudClient, "state", lambda _: (1, {"ready": bool(claims)}))

    cloud_agent.main()

    assert claims == [(action, {"deviceOk": True, "detail": "device ready"}) for action in ("heartbeat", "claim")]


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
