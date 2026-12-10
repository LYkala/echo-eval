import json
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

from echo_eval.cloud_tts_proxy import local_tts_proxy


def test_tts_proxy_fetches_only_requested_files_and_reuses_downloads(tmp_path):
    calls = []
    root = tmp_path / "tts"
    job = {"id": "job_test", "claimId": "test"}

    class Client:
        def download(self, task, kind, target, name):
            assert task == job
            assert kind == "tts"
            calls.append(name)
            if name == "missing.wav":
                raise HTTPError("fixture", 404, "missing", None, None)
            if name == "offline.wav":
                raise URLError("offline")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(name.encode("utf-8"))

    with local_tts_proxy(Client(), job, root) as (url, token):
        def fetch(name, *, auth=token):
            request = Request(url, data=json.dumps({"name": name}, ensure_ascii=False).encode(),
                              headers={"Authorization": f"Bearer {auth}"})
            try:
                with build_opener(ProxyHandler({})).open(request, timeout=10) as response:
                    return response.status
            except HTTPError as error:
                error.close()
                return error.code

        assert calls == []
        assert fetch("index.json", auth="bad") == 401
        for unsafe in ("../other.wav", "/other.wav", r"C:\other.wav", "profile/../other.wav",
                       "profile/con.wav", "profile//other.wav", "profile/hidden.json"):
            assert fetch(unsafe) == 400
        assert fetch("index.json") == 204
        with ThreadPoolExecutor(max_workers=2) as pool:
            assert list(pool.map(fetch, ["音色/一.wav", "音色/一.wav"])) == [204, 204]
        assert fetch("missing.wav") == 404
        assert fetch("offline.wav") == 502

    assert calls == ["index.json", "音色/一.wav", "missing.wav", "offline.wav"]
    assert (root / "音色" / "一.wav").read_text(encoding="utf-8") == "音色/一.wav"
