"""Use the control plane's configured vision model without sharing its key."""
from __future__ import annotations

import json
import sys
import base64
from http.client import IncompleteRead

from echo_eval.judge.client import JudgeClientError, chat_vision
from echo_eval.judge.model_config import load_vl_eval_config
from echo_eval.judge.dialogue_mos_gateway import AudioGatewayError, submit_audio
from echo_eval.runner.agent_task import coverage_model_options


def relay_audio(config, messages):
    message, = messages
    *items, prompt = message["content"]
    if not 1 <= len(items) <= 16 or not isinstance(prompt.get("text"), str):
        raise ValueError("invalid audio message")
    parts = []
    for item in items:
        uri = item["audio"]
        header, data = uri.split(",", 1)
        if header not in ("data:audio/wav;base64", "data:audio/flac;base64") or len(uri) >= 10_000_000:
            raise ValueError("invalid inline audio")
        parts.append(base64.b64decode(data, validate=True))
    return submit_audio(config, prompt["text"], parts[0] if len(parts) == 1 else tuple(parts))


def main() -> None:
    request = json.load(sys.stdin)
    if request.get("profile") == "audio_mos":
        config = load_vl_eval_config(profile="audio_mos")
        try:
            text = relay_audio(config, request["messages"])
        except AudioGatewayError as exc:
            print(json.dumps({"audioError": exc.status}))
            return
        except JudgeClientError as exc:
            status = 422
            if isinstance(exc.__cause__, (OSError, IncompleteRead)):
                status = 504 if str(exc) == "音频模型请求超时" else 502
            print(json.dumps({"audioError": status}))
            return
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            print(json.dumps({"audioError": 422}))
            return
        print(json.dumps({"output": {"choices": [{"message": {"content": [{"text": text}]}}]}}))
        return
    config = load_vl_eval_config()
    timeout = min(120.0, max(5.0, float(config.get("timeout") or 90)))
    messages = request["messages"]
    first = messages[0]
    options = (
        coverage_model_options(config, first["content"])
        if request.get("agentTask") is True and isinstance(first, dict)
        and first.get("role") == "system" and isinstance(first.get("content"), str)
        else None
    )
    if options is None:
        text = chat_vision(config, messages, timeout_sec=timeout)
    else:
        config, max_tokens = options
        text = chat_vision(config, messages, timeout_sec=timeout, max_tokens=max_tokens)
    print(json.dumps({"choices": [{"message": {"role": "assistant", "content": text}}]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
