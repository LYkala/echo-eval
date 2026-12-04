"""Load TestApp-compatible models.vl_eval from model.yaml."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import json

DEFAULT_MODEL_PATH = Path("configs/model.yaml")


class ModelConfigError(RuntimeError):
    pass


def read_config(path):
    text = path.read_text(encoding="utf-8-sig")
    if path.suffix.lower() == ".json":
        return json.loads(text)
    try:
        import yaml
    except ImportError as exc:
        raise ModelConfigError("YAML 模型配置需要 PyYAML；也可直接传入 JSON 配置。") from exc
    return yaml.safe_load(text)


def load_vl_eval_config(path: Path | str | None = None, *, profile: str = "vl_eval") -> dict[str, Any]:
    cfg_path = Path(path or os.environ.get("VL_EVAL_CONFIG") or DEFAULT_MODEL_PATH)
    if not cfg_path.is_file():
        raise ModelConfigError(f"模型配置不存在: {cfg_path}")
    raw = read_config(cfg_path) or {}
    models = raw.get("models") if isinstance(raw, dict) else None
    if not isinstance(models, dict):
        raise ModelConfigError(f"{cfg_path} 缺少 models")
    entry = models.get(profile)
    if not isinstance(entry, dict):
        raise ModelConfigError(f"{cfg_path} 缺少 models.{profile}")
    entry = dict(entry)
    # Fallback: if anchors/merge failed or vl_eval only has overrides, fill from default/local
    if not str(entry.get("api_key") or "").strip():
        for fallback_name in ("default", "local"):
            fb = models.get(fallback_name)
            if isinstance(fb, dict) and str(fb.get("api_key") or "").strip():
                if profile != "vl_eval" and entry.get("base_url") and entry["base_url"] != fb.get("base_url"):
                    continue
                merged = dict(fb)
                merged.update({k: v for k, v in entry.items() if v not in (None, "")})
                entry = merged
                break
    for key in ("api_key", "base_url", "model_id"):
        val = str(entry.get(key) or "").strip()
        if not val or val.upper().startswith("YOUR_"):
            raise ModelConfigError(f"{cfg_path} 的 models.{profile}.{key} 为空或仍是占位符。")
    entry["_config_path"] = str(cfg_path)
    return entry
