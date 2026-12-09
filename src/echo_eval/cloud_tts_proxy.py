"""Serve per-task TTS downloads through the Agent's existing WebSocket claim."""
from __future__ import annotations

import hmac
import json
import ntpath
import secrets
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PureWindowsPath
from urllib.error import HTTPError

from echo_eval.stimulus.tts_library import INDEX_NAME, library_file_path


def _windows_reserved(name: str) -> bool:
    detector = getattr(ntpath, "isreserved", None)
    return detector(name) if detector else PureWindowsPath(name).is_reserved()


def _asset_target(root: Path, name: object) -> Path | None:
    if not isinstance(name, str) or not 0 < len(name) <= 1024:
        return None
    if name != INDEX_NAME and not name.lower().endswith(".wav"):
        return None
    if any(char in '\\<>:"|?*' or ord(char) < 32 for char in name):
        return None
    if any(not part or part.endswith((".", " ")) or _windows_reserved(part) for part in name.split("/")):
        return None
    return library_file_path(root, name)


@contextmanager
def local_tts_proxy(client, job: dict, root: Path):
    token = secrets.token_urlsafe(32)
    authorization = f"Bearer {token}".encode("ascii")
    download_lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def reply(self, status):
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_POST(self):
            if self.path != "/v1/tts":
                self.reply(404)
                return
            provided = self.headers.get("Authorization", "").encode("latin-1")
            if not hmac.compare_digest(provided, authorization):
                self.reply(401)
                return

            self.connection.settimeout(5)
            try:
                length = int(self.headers.get("Content-Length", ""))
                if not 0 < length <= 4096:
                    raise ValueError("invalid request length")
                request = json.loads(self.rfile.read(length))
                name = request.get("name") if isinstance(request, dict) else None
                target = _asset_target(root, name)
            except (OSError, ValueError):
                self.reply(400)
                return
            if target is None:
                self.reply(400)
                return

            with download_lock:
                try:
                    if not target.is_file():
                        client.download(job, "tts", target, name)
                    status = 204 if target.is_file() else 502
                except HTTPError as error:
                    status = 404 if error.code == 404 else 502
                except OSError:
                    status = 502
            self.reply(status)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1},
                                  name="echo-eval-local-tts", daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1/tts", token
        finally:
            server.shutdown()
            thread.join()
