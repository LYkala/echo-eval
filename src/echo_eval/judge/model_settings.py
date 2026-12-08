"""Read and update console model settings without returning credentials."""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from echo_eval.config import _load_config_text
from echo_eval.judge.model_config import DEFAULT_MODEL_PATH, WEB_MODEL_PATH, find_model_config_path
from echo_eval.judge.model_config import ModelConfigError, resolve_model_entry
from echo_eval.judge.model_probe import last_result, result_path, run_probe

MASK = "********"
AUDIO_DEFAULTS = {
    "api_format": "dashscope", "model_id": "qwen3.5-omni-plus",
    "base_url": "https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation",
    "timeout": 90,
}
_SECRET = re.compile(
    r"(?:api[_-]?key|authorization|password|secret|secret[_-]?key|access[_-]?token|bearer[_-]?token|^token)$",
    re.I,
)


class ModelSettingsValidationError(ValueError):
    pass


def _hide_secrets(value):
    if isinstance(value, dict):
        return {
            key: (MASK if item else "") if _SECRET.search(key) else _hide_secrets(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_hide_secrets(item) for item in value]
    return value


def _restore_secrets(value, previous):
    if isinstance(value, dict):
        original = previous if isinstance(previous, dict) else {}
        return {
            key: original.get(key, "") if _SECRET.search(key) and item == MASK
            else _restore_secrets(item, original.get(key))
            for key, item in value.items()
        }
    if isinstance(value, list):
        original = previous if isinstance(previous, list) else []
        return [
            _restore_secrets(item, original[i] if i < len(original) else None)
            for i, item in enumerate(value)
        ]
    return value


def _load_document() -> tuple[Path, dict]:
    path = find_model_config_path() or DEFAULT_MODEL_PATH.with_suffix(".yaml.example")
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        raise ModelSettingsValidationError(f"无法读取 {path.name}，请确认文件存在且使用 UTF-8 编码") from error
    try:
        data = _load_config_text(path, text)
    except Exception as error:
        # Report only the location. Parser messages may include the offending line and its secrets.
        mark = getattr(error, "context_mark", None) or getattr(error, "problem_mark", None)
        line = mark.line + 1 if mark is not None else getattr(error, "lineno", None)
        if line is None and isinstance(error, ValueError):
            location = re.search(r"(?:无法解析配置行 |\(line )(\d+)", str(error))
            line = int(location[1]) if location else None
        where = f"第 {line} 行附近" if line else ""
        raise ModelSettingsValidationError(f"{path.name} {where}格式错误，请检查冒号和缩进") from error
    if not isinstance(data, dict) or not isinstance(data.get("models"), dict):
        raise ModelSettingsValidationError(f"{path.name} 缺少 models 对象")
    return path, data


def public_model_settings() -> dict:
    path, document = _load_document()
    models = _hide_secrets(document["models"])
    models.setdefault("audio_mos", AUDIO_DEFAULTS.copy())
    checks = {}
    for profile in models:
        try:
            entry = resolve_model_entry(document["models"], profile, path)
        except ModelConfigError:
            checks[profile] = {"state": "unconfigured"}
        else:
            checks[profile] = last_result(result_path(WEB_MODEL_PATH.parent/"model-checks", profile, entry))
    return {"path": str(path), "models": models, "checks": checks}


def check_saved_profile(profile):
    path, document = _load_document()
    try:
        entry = resolve_model_entry(document["models"], profile, path)
    except ModelConfigError:
        raise ModelSettingsValidationError("请先填写并保存模型 ID、接口地址和密钥") from None
    run_probe(profile, entry, result_path(WEB_MODEL_PATH.parent/"model-checks", profile, entry))
    return public_model_settings()


def save_model_settings(profile: str, values: dict) -> dict:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", profile) or not isinstance(values, dict):
        raise ModelSettingsValidationError("模型名称或配置格式无效")
    path, document = _load_document()
    previous = document["models"].get(profile, {})
    entry = _restore_secrets(values, previous)
    if profile == "audio_mos":
        if entry.get("api_format") != "dashscope":
            raise ModelSettingsValidationError("音频评分使用 DashScope 原生多模态接口")
        if not all(isinstance(entry.get(k), str) and entry[k].strip()
                   for k in ("model_id", "base_url", "api_key")):
            raise ModelSettingsValidationError("请填写音频模型 ID、完整 API 地址和 API 密钥")
        timeout = entry.get("timeout", 90)
        if type(timeout) not in (int, float) or not 1 <= timeout <= 120:
            raise ModelSettingsValidationError("音频评分超时应在 1–120 秒之间")
    for key in ("api_format", "api_key", "base_url", "model_id"):
        if key in entry and not isinstance(entry[key], str):
            raise ModelSettingsValidationError(f"{key} 必须是文本")
    if url := str(entry.get("base_url") or "").strip():
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ModelSettingsValidationError("base_url 需要是不含凭据、查询参数和片段的 HTTP(S) 地址")
        old_url = str(previous.get("base_url") or "").rstrip("/")
        if old_url and old_url != url.rstrip("/") and values.get("api_key") in (MASK, "", None):
            raise ModelSettingsValidationError("更换 API 地址时，请填写该地址对应的 API 密钥")
    for key, minimum, maximum in (
        ("temperature", 0, 2), ("timeout", 0.1, 600), ("timeout_sec", 0.1, 600),
        ("max_retries", 0, 10), ("max_tokens", 1, 262144),
    ):
        if key not in entry:
            continue
        value = entry[key]
        if type(value) not in (int, float) or not minimum <= value <= maximum:
            raise ModelSettingsValidationError(f"{key} 必须在 {minimum}–{maximum} 之间")
        if key in ("max_retries", "max_tokens") and int(value) != value:
            raise ModelSettingsValidationError(f"{key} 必须是整数")
    if "extra_body" in entry and not isinstance(entry["extra_body"], dict):
        raise ModelSettingsValidationError("extra_body 必须为 JSON 对象")
    document["models"][profile] = entry
    payload = json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False) + "\n"

    # An explicitly configured path remains active. Otherwise keep keys outside Git.
    override = (os.environ.get("VL_EVAL_CONFIG") or "").strip()
    destination = path if override and Path(override).resolve() == path.resolve() else WEB_MODEL_PATH
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=destination.parent, delete=False) as output:
        output.write(payload)
        temporary = Path(output.name)
    try:
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
    return public_model_settings()


if __name__ == "__main__":
    try:
        if sys.argv[1:2] == ["save"]:
            request = json.load(sys.stdin)
            result = save_model_settings(request["profile"], request["values"])
        elif sys.argv[1:2] == ["test"]:
            result = check_saved_profile(json.load(sys.stdin)["profile"])
        else:
            result = public_model_settings()
    except ModelSettingsValidationError as error:
        print(json.dumps({"error": str(error)}, ensure_ascii=False))
        raise SystemExit(1)
    except Exception:
        # YAML/JSON parser messages can contain credentials from the input file.
        print(json.dumps({"error": "无法读取或保存模型配置，请检查字段值与配置文件格式"}, ensure_ascii=False))
        raise SystemExit(1)
    print(json.dumps(result, ensure_ascii=False))
