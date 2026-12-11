"""Local adapter for the worker's OpenAI-compatible model client."""
from __future__ import annotations

import hmac
import json
import secrets
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import URLError

from echo_eval.cloud_transport import CloudResponseError

MAX_REQUEST_BYTES = 24 * 1024 * 1024
MAX_AUDIO_REQUEST_BYTES = 32 * 1024 * 1024


@contextmanager
def local_model_proxy(client, job: dict):
    token = secrets.token_urlsafe(32)
    authorization = f"Bearer {token}".encode("ascii")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def reply(self, status, body):
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            try:
                self.wfile.write(data)
            except OSError:
                pass

        def do_POST(self):
            audio = self.path == "/v1/audio-mos" and bool(job.get("audioMosModel"))
            if not audio and self.path != "/v1/chat/completions":
                self.reply(404, {"error": "模型转发路径无效"})
                return
            provided = self.headers.get("Authorization", "").encode("latin-1")
            if not hmac.compare_digest(provided, authorization):
                self.reply(401, {"error": "现场模型转发认证失败"})
                return
            self.connection.settimeout(10)
            try:
                length = int(self.headers.get("Content-Length", ""))
                if not 0 < length <= (MAX_AUDIO_REQUEST_BYTES if audio else MAX_REQUEST_BYTES):
                    self.reply(413, {"error": "模型请求大小无效"})
                    return
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict):
                    raise ValueError("expected JSON object")
                if audio:
                    body = {"profile": "audio_mos", "messages": body.get("input", {}).get("messages")}
            except (ValueError, TimeoutError):
                self.reply(400, {"error": "模型请求格式无效"})
                return
            try:
                response = client.model(job, body)
            except CloudResponseError as error:
                self.reply(error.code, error.body or {"error": str(error)})
            except (URLError, TimeoutError):
                self.reply(502, {"error": "现场 Agent 暂时无法连接云端模型"})
            else:
                self.reply(200, response)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, name="echo-eval-local-model", daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1", token
        finally:
            server.shutdown()
            thread.join()
