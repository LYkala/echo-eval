"""VoxTest's DashScope native audio protocol, for explicitly selected MOS profiles."""
import base64
import json
import os
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from echo_eval.judge.client import JudgeClientError


def environment_profile():
    key = os.getenv("VOXTEST_MOS_API_KEY") or os.getenv("DASHSCOPE_API_KEY")
    if not key:
        return {"error": "缺少 VOXTEST_MOS_API_KEY 或 DASHSCOPE_API_KEY"}
    return {
        "api_format": "dashscope",
        "api_key": key,
        "base_url": os.getenv("VOXTEST_MOS_ENDPOINT") or
                    "https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation",
        "model_id": os.getenv("VOXTEST_MOS_MODEL") or "qwen3.5-omni-plus",
        "timeout": 90,
    }


def response_text(payload):
    if payload.get("code"):
        raise JudgeClientError("百炼模型返回评审错误")
    content = payload["output"]["choices"][0]["message"]["content"]
    return "".join(block.get("text", "") for block in content if isinstance(block, dict))


def submit_audio(model, prompt, wav):
    encoding = "flac" if wav.startswith(b"fLaC") else "wav"
    uri = "data:audio/" + encoding + ";base64," + base64.b64encode(wav).decode("ascii")
    if len(uri) >= 10_000_000:
        raise ValueError("音频超过网关内联上限")
    payload = {"model": model["model_id"], "input": {"messages": [
        {"role": "user", "content": [{"audio": uri}, {"text": prompt}]}
    ]}, "parameters": {"incremental_output": True}}
    request = Request(model["base_url"], data=json.dumps(payload).encode(), headers={
        "Authorization": "Bearer " + model["api_key"], "Content-Type": "application/json",
        "X-DashScope-SSE": "enable",
    })
    try:
        with urlopen(request, timeout=float(model.get("timeout") or 90)) as response:
            if "event-stream" not in response.headers.get("Content-Type", "").lower():
                return response_text(json.load(response))
            chunks = []
            for line in response:
                if not line.startswith(b"data:"):
                    continue
                data = line[5:].strip()
                if data == b"[DONE]":
                    break
                if data:
                    chunks.append(response_text(json.loads(data)))
            return "".join(chunks)
    except HTTPError as exc:
        raise JudgeClientError(f"MOS HTTP {exc.code}") from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise JudgeClientError("百炼 MOS 请求失败") from exc
