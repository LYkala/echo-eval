import json
from urllib.error import HTTPError

from echo_eval.judge import model_probe, model_settings
from echo_eval.judge.client import JudgeClientError


def test_check_uses_saved_profiles_and_invalidates_only_changed_profile(tmp_path, monkeypatch):
    file = tmp_path / "models.json"
    key = "test-credential"
    entry = dict(api_key=key, base_url="http://localhost/v1", model_id="test")
    file.write_text(json.dumps({"models": {"vl_eval": entry, "audio_mos": dict(entry, api_format="dashscope")}}))
    monkeypatch.setenv("VL_EVAL_CONFIG", str(file))
    monkeypatch.setattr(model_settings, "WEB_MODEL_PATH", file)

    def vision(config, messages, **kwargs):
        assert config["api_key"] == key
        assert messages[0]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")
        return "红色"

    def speech(config, prompt, wav):
        assert wav.startswith(b"RIFF") and config["api_key"] == key
        return '{"score": 4, "reason":"清晰"}'

    from echo_eval.judge import dialogue_quality
    monkeypatch.setattr(model_probe, "chat_vision", vision)
    monkeypatch.setattr(dialogue_quality, "submit_audio", speech)
    assert model_settings.public_model_settings()["checks"]["vl_eval"]["state"] == "untested"
    for profile in ("vl_eval", "audio_mos"):
        public = model_settings.check_saved_profile(profile)
        assert key not in json.dumps(public)
        assert public["checks"][profile]["state"] == "available"
        assert public["checks"][profile]["checkedAt"]
    changed = model_settings.save_model_settings("vl_eval", dict(entry, api_key="another-key"))
    assert changed["checks"]["vl_eval"]["state"] == "untested"
    assert changed["checks"]["audio_mos"]["state"] == "available"

    def denied(*args, **kwargs):
        raise JudgeClientError("upstream echoed " + key) from HTTPError("http://localhost", 401, key, {}, None)
    monkeypatch.setattr(model_probe, "chat_vision", denied)
    checked = model_settings.check_saved_profile("vl_eval")["checks"]["vl_eval"]
    assert checked["state"] == "unavailable" and "401" in checked["detail"]
    assert checked == model_settings.public_model_settings()["checks"]["vl_eval"]
    assert key not in json.dumps(checked)
