"""Use the control plane's configured vision model without sharing its key."""
from __future__ import annotations

import json
import sys

from echo_eval.judge.client import chat_vision
from echo_eval.judge.model_config import load_vl_eval_config


def main() -> None:
    request = json.load(sys.stdin)
    config = load_vl_eval_config()
    timeout = min(120.0, max(5.0, float(config.get("timeout") or 90)))
    text = chat_vision(config, request["messages"], timeout_sec=timeout)
    print(json.dumps({"choices": [{"message": {"role": "assistant", "content": text}}]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
