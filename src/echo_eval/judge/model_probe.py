"""User-triggered probes of saved model profiles. Only sanitized outcomes are persisted."""
import base64
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import struct
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError, URLError
import zlib

from echo_eval.config import REPO_ROOT
from echo_eval.judge.client import JudgeClientError, chat_vision


def result_path(directory, profile, entry):
    effective = {k: v for k, v in entry.items() if k != "_config_path"}
    payload = json.dumps([profile, effective], sort_keys=True, ensure_ascii=False).encode()
    return directory / (hashlib.sha256(payload).hexdigest()[:32] + ".json")


def last_result(path):
    try:
        return json.loads(path.read_text(encoding="utf8"))
    except (FileNotFoundError, ValueError):
        return {"state": "untested"}


def _vision_message():
    # A small solid-red PNG exercises the image-input path used by the GUI judge.
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))
    header = struct.pack(">IIBBBBB", 64, 64, 8, 2, 0, 0, 0)
    pixels = (b"\0" + bytes((255, 0, 0)) * 64) * 64
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b"")
    return [{"type": "text", "text": "图片是什么颜色？只回答一个中文颜色词。"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(png).decode()}}]


def _failure(exc):
    # Provider bodies can echo credentials, prompts and audio. Never expose them.
    cause = exc
    while cause:
        code = cause.code if isinstance(cause, HTTPError) else getattr(cause, "status_code", None)
        if isinstance(code, int) and 400 <= code <= 599:
            detail = {401: "密钥无效", 403: "访问被拒绝，请检查模型权限", 404: "请核对接口地址和模型 ID",
                      429: "请求受限，请检查额度或稍后重试"}.get(code, "网关拒绝请求或服务异常")
            return f"HTTP {code}，{detail}"
        if isinstance(cause, TimeoutError) or "timeout" in type(cause).__name__.lower() or (
                isinstance(cause, URLError) and isinstance(cause.reason, TimeoutError)):
            return "模型请求超时"
        cause = cause.__cause__
    if isinstance(exc, FileNotFoundError):
        return "网站缺少测试语音 assets/wake.wav"
    if isinstance(exc, (ValueError, KeyError, TypeError, IndexError)):
        return "模型回复未通过测试，检查模型类型和输出格式"
    return "模型调用失败，请检查网络、接口地址和模型服务"


def run_probe(profile, entry, path):
    try:
        timeout = min(float(entry.get("timeout_sec") or entry.get("timeout") or 90), 120)
        config = dict(entry, timeout=timeout, timeout_sec=timeout, max_retries=0)
        if profile == "audio_mos":
            from echo_eval.judge.dialogue_quality import request_score
            sample = (REPO_ROOT / "assets" / "wake.wav").read_bytes()
            request_score(config, "mos", {"参考字幕": "小翼管家"}, sample)
            detail = "测试语音已返回有效 MOS 评分"
        else:
            content = _vision_message() if profile == "vl_eval" else "请只回复 OK。"
            reply = chat_vision(config, [{"role": "user", "content": content}], timeout_sec=timeout)
            if profile == "vl_eval" and reply.strip(" \r\n\t。.!！").casefold() not in ("红", "红色", "red"):
                raise ValueError("unexpected image answer")
            if not reply.strip():
                raise ValueError("empty reply")
            detail = "图文测试通过" if profile == "vl_eval" else "文本测试通过"
        state = "available"
    except (JudgeClientError, OSError, ValueError, KeyError, TypeError, IndexError) as exc:
        state, detail = "unavailable", _failure(exc)
    result = {"state": state, "detail": detail, "checkedAt": datetime.now(timezone.utc).isoformat()}
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", dir=path.parent, encoding="utf8", delete=False) as temp:
        json.dump(result, temp, ensure_ascii=False)
    try:
        Path(temp.name).replace(path)
    finally:
        Path(temp.name).unlink(missing_ok=True)
