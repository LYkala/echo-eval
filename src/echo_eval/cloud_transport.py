"""Agent RPC and streamed file transfer on one persistent WebSocket."""
from __future__ import annotations

import json
import threading
import time
import uuid
from typing import Any, BinaryIO, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, urlunsplit

from websockets.exceptions import ConnectionClosed, InvalidStatus, WebSocketException
from websockets.sync.client import ClientConnection, connect


CHUNK_BYTES = 256 * 1024
MAX_MESSAGE_BYTES = 32 * 1024 * 1024


def agent_origin(value: str) -> str:
    """Treat a previously saved HTTP origin as the corresponding WS origin."""
    try:
        url = urlsplit(value.strip())
        port = url.port
    except ValueError as error:
        raise ValueError("云端地址无效") from error
    scheme = {"http": "ws", "https": "wss", "ws": "ws", "wss": "wss"}.get(url.scheme)
    if (not scheme or not url.hostname or port == 0 or url.username is not None or
            url.path not in ("", "/") or url.query or url.fragment):
        raise ValueError("请输入云端 WebSocket 地址，例如 ws://服务器IP:8780")
    return urlunsplit((scheme, url.netloc, "", "", ""))


class CloudResponseError(HTTPError):
    def __init__(self, path: str, status: int, body: Any):
        super().__init__(path, status, "云端请求失败", hdrs=None, fp=None)
        self.body = body


class _Reply:
    def __init__(self, target: BinaryIO | None):
        self.condition = threading.Condition()
        self.target = target
        self.response: tuple[int, Any] | None = None
        self.binary = False
        self.finished = False
        self.last_activity = time.monotonic()
        self.error: Exception | None = None

    def accept(self, message: dict | bytes) -> None:
        with self.condition:
            if self.finished:
                return
            try:
                if isinstance(message, bytes):
                    if not self.binary or self.target is None or not 0 < len(message) <= CHUNK_BYTES:
                        raise URLError("无效的 WebSocket 文件数据")
                    self.target.write(message)
                elif message["type"] == "response":
                    status = message.get("status")
                    if self.response is not None or not isinstance(status, int) or not 200 <= status <= 599:
                        raise URLError("无效的 WebSocket 响应")
                    self.response = status, message.get("body")
                    self.binary = message.get("binary") is True
                    if self.binary != (200 <= status < 300 and self.target is not None):
                        raise URLError("WebSocket 响应的文件类型不匹配")
                    self.finished = not self.binary
                elif message["type"] == "end" and self.binary:
                    self.finished = True
                else:
                    raise URLError("无效的 WebSocket 消息顺序")
            except OSError as error:
                self.error = error
                self.finished = True
            self.last_activity = time.monotonic()
            self.condition.notify_all()

    def fail(self, error: Exception) -> None:
        with self.condition:
            if not self.finished:
                self.error = error
                self.finished = True
                self.condition.notify_all()

    def done(self) -> bool:
        with self.condition:
            return self.finished

    def wait(self, timeout: float) -> tuple[int, Any]:
        with self.condition:
            while not self.finished:
                remaining = self.last_activity + timeout - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("等待云端 WebSocket 响应超时")
                self.condition.wait(remaining)
            if self.error:
                raise self.error
            assert self.response is not None
            return self.response


class WebSocketRpc:
    def __init__(self, origin: str, headers: dict[str, str], *, on_connection: Callable[[bool], None] | None = None):
        self.endpoint = agent_origin(origin) + "/ws/agent"
        self.headers = headers
        self._on_connection = on_connection
        self._condition = threading.Condition()
        self._socket: ClientConnection | None = None
        self._pending: dict[str, tuple[ClientConnection, _Reply]] = {}
        self._revision = 0
        self._state: dict[str, Any] = {}

    def _connect(self) -> ClientConnection:
        with self._condition:
            if self._socket is None:
                try:
                    self._socket = connect(self.endpoint, additional_headers=self.headers, proxy=None,
                                           compression=None, max_size=MAX_MESSAGE_BYTES,
                                           ping_interval=15, ping_timeout=15, close_timeout=2)
                except InvalidStatus as error:
                    raise CloudResponseError(self.endpoint, error.response.status_code, None) from error
                except (WebSocketException, OSError) as error:
                    raise URLError(f"连接云端 WebSocket 失败 ({type(error).__name__})") from error
                if self._on_connection is not None:
                    self._on_connection(True)
                threading.Thread(target=self._receive, args=(self._socket,), daemon=True,
                                 name="cloud-websocket").start()
            return self._socket

    def _disconnect(self, socket: ClientConnection, error: Exception, *, closing: bool = False) -> None:
        with self._condition:
            if self._socket is not socket:
                return
            self._socket = None
            pending = [reply for owner, reply in self._pending.values() if owner is socket]
            self._state = {}
            self._revision += 1
            if not closing and self._on_connection is not None:
                self._on_connection(False)
            self._condition.notify_all()
        for reply in pending:
            reply.fail(error)
        socket.close()

    def _receive(self, socket: ClientConnection) -> None:
        try:
            for frame in socket:
                if isinstance(frame, bytes):
                    if len(frame) <= 16:
                        raise ValueError("missing binary payload")
                    request_id, message = frame[:16].hex(), frame[16:]
                else:
                    message = json.loads(frame)
                    kind = message.get("type")
                    if kind == "state":
                        with self._condition:
                            if self._socket is socket and message != self._state:
                                self._state = message
                                self._revision += 1
                                self._condition.notify_all()
                        continue
                    if kind not in ("response", "end") or not isinstance(message.get("id"), str):
                        raise ValueError("invalid response envelope")
                    request_id = message["id"]
                with self._condition:
                    pending = self._pending.get(request_id)
                if pending is not None and pending[0] is socket:
                    pending[1].accept(message)
        except ConnectionClosed as error:
            if error.rcvd and error.rcvd.code == 4003:
                self._disconnect(socket, CloudResponseError(self.endpoint, 401, None))
            else:
                self._disconnect(socket, URLError("云端 WebSocket 已关闭"))
        except (WebSocketException, OSError, ValueError, AttributeError) as error:
            self._disconnect(socket, URLError(f"云端 WebSocket 已断开 ({type(error).__name__})"))
        else:
            self._disconnect(socket, URLError("云端 WebSocket 已关闭"))

    def state(self) -> tuple[int, dict[str, Any]]:
        with self._condition:
            return self._revision, self._state.copy()

    def wait_state(self, since: int, timeout: float) -> None:
        with self._condition:
            self._condition.wait_for(lambda: self._revision != since, timeout)

    def request(self, method: str, path: str, *, body: Any = None,
                target: BinaryIO | None = None, source: BinaryIO | None = None,
                length: int = 0, sha256: str = "", timeout: float = 30) -> Any:
        socket = self._connect()
        request_id = uuid.uuid4()
        reply = _Reply(target)
        envelope = {"type": "request", "id": request_id.hex, "method": method, "path": path}
        if body is not None:
            envelope["body"] = body
        if target is not None:
            envelope["download"] = True
        if source is not None:
            envelope.update(length=length, sha256=sha256)
        with self._condition:
            if socket is not self._socket:
                raise URLError("云端 WebSocket 已断开")
            self._pending[request_id.hex] = socket, reply
        try:
            socket.send(json.dumps(envelope, ensure_ascii=False))
            if source is not None:
                remaining = length
                while remaining and not reply.done():
                    chunk = source.read(min(CHUNK_BYTES, remaining))
                    if not chunk:
                        raise URLError("上传过程中证据文件已改变")
                    socket.send(request_id.bytes + chunk)
                    remaining -= len(chunk)
                # The response timeout measures time after the upload has been sent.
                with reply.condition:
                    reply.last_activity = time.monotonic()
            status, payload = reply.wait(timeout)
        except (WebSocketException, OSError) as error:
            self._disconnect(socket, URLError("云端 WebSocket 请求已中断"))
            if isinstance(error, (URLError, TimeoutError)):
                raise
            raise URLError(f"云端 WebSocket 请求失败 ({type(error).__name__})") from error
        finally:
            with self._condition:
                self._pending.pop(request_id.hex, None)
        if not 200 <= status < 300:
            raise CloudResponseError(path, status, payload)
        return payload

    def close(self) -> None:
        with self._condition:
            socket = self._socket
        if socket is not None:
            self._disconnect(socket, URLError("现场 Agent 已关闭 WebSocket"), closing=True)
