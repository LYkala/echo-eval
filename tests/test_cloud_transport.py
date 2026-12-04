import hashlib
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

import pytest
from websockets.sync.server import serve

from echo_eval.cloud_agent import CloudClient
from echo_eval.cloud_model_proxy import local_model_proxy
from echo_eval.cloud_transport import CHUNK_BYTES, agent_origin


@contextmanager
def local_cloud(handler):
    with serve(handler, "127.0.0.1", 0) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"ws://127.0.0.1:{server.socket.getsockname()[1]}"
        finally:
            server.shutdown()
            worker.join(timeout=2)


def reply(socket, request, *, status=200, **payload):
    socket.send(json.dumps({"type": "response", "id": request["id"], "status": status, **payload}))


def test_websocket_shares_one_connection_for_files_control_and_model(tmp_path):
    video = bytes(range(256)) * 1100
    dataset = "case_id\n语音\n".encode()
    token = "test-token" * 4
    job = {"id": "job_test", "claimId": "claim_test"}
    uploads = {}
    connections = []
    uploading = threading.Event()

    def gateway(socket):
        connections.append(socket.request.path)
        assert socket.request.headers["Authorization"] == f"Bearer {token}"
        assert socket.request.headers["X-Echo-Agent"] == "s50-site"
        socket.send(json.dumps({"type": "state", "ready": True}))
        partial = None
        for frame in socket:
            if isinstance(frame, bytes):
                assert frame[:16].hex() == partial["id"]
                assert len(frame[16:]) <= CHUNK_BYTES
                uploads[partial["path"]].extend(frame[16:])
                if len(uploads[partial["path"]]) == partial["length"]:
                    socket.send(json.dumps({"type": "state", "ready": False, "jobId": job["id"], "command": "pause"}))
                    uploading.set()
                continue
            request = json.loads(frame)
            assert request["type"] == "request"
            assert len(request["id"]) == 32
            if request["method"] == "PUT":
                uploads[request["path"]] = bytearray()
                if request["length"]:
                    assert request["length"] == len(video)
                    assert request["sha256"] == hashlib.sha256(video).hexdigest()
                    partial = request
                else:
                    assert request["sha256"] == hashlib.sha256(b"").hexdigest()
                    reply(socket, request, body={"ok": True})
            elif request.get("download"):
                reply(socket, request, binary=True)
                for chunk in (dataset[:8], dataset[8:]):
                    socket.send(bytes.fromhex(request["id"]) + chunk)
                socket.send(json.dumps({"type": "end", "id": request["id"]}))
            elif request["path"].endswith("/chat/completions"):
                assert request["path"] == "/api/agent/model/job_test/claim_test/chat/completions"
                assert request["body"] == {"messages": [{"content": "检查截图"}]}
                reply(socket, request, body={"choices": [{"message": {"content": "通过"}}]})
                reply(socket, partial, body={"ok": True})
            else:
                assert request["body"] == {"action": "heartbeat", "deviceOk": True}
                reply(socket, request, body={"ok": True})

    with local_cloud(gateway) as origin, closing(CloudClient(origin, "s50-site", token)) as client:
        assert client.post("heartbeat", deviceOk=True) == {"ok": True}
        revision, state = client.state()
        assert state["ready"] is True
        target = tmp_path / "dataset.csv"
        client.download(job, "dataset", target)
        assert target.read_bytes() == dataset
        evidence = tmp_path / "capture.mp4"
        evidence.write_bytes(video)
        empty = tmp_path / "empty.json"
        empty.touch()
        client.upload(job, "case-0", "empty.json", empty)
        with ThreadPoolExecutor(max_workers=1) as pool:
            upload = pool.submit(client.upload, job, "case-1", "capture.mp4", evidence)
            assert uploading.wait(timeout=2)
            client.wait_state(revision, timeout=2)
            assert client.state()[1]["command"] == "pause"
            assert not upload.done()
            with local_model_proxy(client, job) as (endpoint, model_token):
                assert endpoint.startswith("http://127.0.0.1:")
                assert model_token != token
                opener = build_opener(ProxyHandler({}))
                body = json.dumps({"messages": [{"content": "检查截图"}]}).encode()
                with pytest.raises(HTTPError) as unauthorized:
                    opener.open(Request(endpoint + "/chat/completions", data=body), timeout=2)
                assert unauthorized.value.code == 401
                with opener.open(Request(endpoint + "/chat/completions", data=body,
                                         headers={"Authorization": f"Bearer {model_token}"}), timeout=2) as response:
                    assert json.load(response)["choices"][0]["message"]["content"] == "通过"
            upload.result(timeout=2)
        assert connections == ["/ws/agent"]
        assert [bytes(item) for item in uploads.values()] == [b"", video]


def test_interrupted_download_does_not_replace_existing_file(tmp_path):
    sockets = []

    def gateway(socket):
        sockets.append(socket)
        request = json.loads(socket.recv(timeout=2))
        if len(sockets) == 1:
            reply(socket, request, binary=True)
            socket.send(bytes.fromhex(request["id"]) + b"partial")
            socket.close()
        else:
            reply(socket, request, body={"ok": True})

    with local_cloud(gateway) as origin, closing(CloudClient(origin, "s50-site", "test-token" * 4)) as client:
        target = tmp_path / "dataset.csv"
        target.write_bytes(b"old version")
        with pytest.raises(URLError):
            client.download({"id": "job_test", "claimId": "claim_test"}, "dataset", target)
        assert target.read_bytes() == b"old version"
        assert not list(tmp_path.glob("*.part"))
        assert client.post("heartbeat", deviceOk=True) == {"ok": True}
        assert len(sockets) == 2


def test_revoked_token_rejects_pending_websocket_rpc():
    def gateway(socket):
        socket.recv(timeout=2)
        socket.close(code=4003, reason="Agent access revoked")

    with local_cloud(gateway) as origin, closing(CloudClient(origin, "s50-site", "test-token" * 4)) as client:
        with pytest.raises(HTTPError) as unauthorized:
            client.post("heartbeat", deviceOk=True)
        assert unauthorized.value.code == 401


@pytest.mark.parametrize(("source", "origin"), [
    ("http://192.0.2.7:8780/", "ws://192.0.2.7:8780"),
    ("https://example.invalid", "wss://example.invalid"),
    ("ws://127.0.0.1:18780", "ws://127.0.0.1:18780"),
    ("wss://[::1]:8780", "wss://[::1]:8780"),
])
def test_agent_origin_preserves_saved_addresses(source, origin):
    assert agent_origin(source) == origin
