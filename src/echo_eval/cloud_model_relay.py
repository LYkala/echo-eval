"""Use the control plane's configured vision model without sharing its key."""
from __future__ import annotations

import json
import sys
import base64

from echo_eval.judge.client import chat_vision
from echo_eval.judge.model_config import load_vl_eval_config
from echo_eval.judge.dialogue_mos_gateway import submit_audio


def main() -> None:
    request = json.load(sys.stdin)
    if request.get("profile") == "audio_mos":
        config = load_vl_eval_config(profile="audio_mos")
        message, = request["messages"]
        audio, prompt = message["content"]
        header, data = audio["audio"].split(",", 1)
        if header not in ("data:audio/wav;base64", "data:audio/flac;base64") or len(data) >= 10_000_000:
            raise ValueError("invalid inline audio")
        text = submit_audio(config, prompt["text"], base64.b64decode(data, validate=True))
        print(json.dumps({"output": {"choices": [{"message": {"content": [{"text": text}]}}]}}))
        return
    config = load_vl_eval_config()
    timeout = min(120.0, max(5.0, float(config.get("timeout") or 90)))
    text = chat_vision(config, request["messages"], timeout_sec=timeout)
    print(json.dumps({"choices": [{"message": {"role": "assistant", "content": text}}]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
