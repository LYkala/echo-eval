import json
import wave

import pytest

from echo_eval import config, device_settings
from echo_eval.judge import model_config, model_settings
from echo_eval.stimulus.wake_audio import select_wake_audio


def test_models_save_without_returning_credentials(tmp_path, monkeypatch):
    original = tmp_path / "source.yaml"
    original.write_text(
        "models:\n  vl_eval:\n    api_key: example-secret\n"
        "    base_url: https://localhost/v1\n    model_id: old\n",
        encoding="utf8",
    )
    override = tmp_path / "ui.json"
    monkeypatch.delenv("VL_EVAL_CONFIG", raising=False)
    monkeypatch.setattr(model_settings, "WEB_MODEL_PATH", override)
    monkeypatch.setattr(model_config, "WEB_MODEL_PATH", override)
    monkeypatch.setattr(model_config, "DEFAULT_MODEL_PATH", original)
    current = model_settings.public_model_settings()
    assert current["models"]["vl_eval"]["api_key"] == model_settings.MASK
    public = model_settings.save_model_settings("vl_eval", {**current["models"]["vl_eval"], "model_id": "revised"})
    assert "example-secret" not in json.dumps(public)
    loaded = model_config.load_vl_eval_config()
    assert loaded["model_id"] == "revised"
    assert loaded["api_key"] == "example-secret"


def test_models_report_yaml_location_without_exposing_source_text(tmp_path, monkeypatch):
    source = tmp_path / "model.yaml"
    source.write_text(
        "models:\n  default: &shared\n    api_key: example-secret\n  local\n    <<: *shared\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(model_settings, "find_model_config_path", lambda: source)

    with pytest.raises(model_settings.ModelSettingsValidationError, match=r"model\.yaml 第 4 行附近") as caught:
        model_settings.public_model_settings()

    assert "example-secret" not in str(caught.value)


def test_device_settings_feed_new_job_defaults_and_keep_base_yaml(tmp_path, monkeypatch):
    base = tmp_path / "device.yaml"
    original = '# keep this comment\nadb:\n  host: "10.0.0.2"\n  port: 5555\nrun:\n  step_wait_sec: 4\n'
    base.write_text(original, encoding="utf-8")
    override = tmp_path / "web" / "device-config.json"
    monkeypatch.setattr(config, "DEFAULT_CONFIG_PATH", base)
    monkeypatch.setattr(config, "DEVICE_OVERRIDES_PATH", override)

    initial = device_settings.public_device_settings()
    assert initial["has_overrides"] is False
    assert initial["values"]["adb"]["host"] == "10.0.0.2"
    assert initial["values"]["run"]["mute_after_case"] is True
    changed = device_settings.save_device_settings({
        "adb": {"host": "10.0.0.3", "serial": None},
        "run": {"step_wait_sec": 6, "mute_after_case": True},
        "tts": {"rate": -2.5},
    })
    assert changed["has_overrides"] is True
    assert changed["values"]["adb"]["host"] == "10.0.0.3"
    assert base.read_text(encoding="utf-8") == original
    assert config.public_run_defaults()["step_wait_sec"] == 6
    assert config.public_run_defaults()["mute_after_case"] is True
    assert config.public_run_defaults()["tts_rate"] == -2.5

    base.write_text(original.replace("5555", "5557"), encoding="utf-8")
    device_settings.save_device_settings({"precondition": {"step_settle_overrides": {"打开爱奇艺": 3.5}}})
    job_path = config.materialize_config(
        tmp_path / "job.json", {"step_wait_sec": 0, "mute_after_case": False, "tts_rate": -1.5},
    )
    job = config.load_config(job_path)
    assert job.adb.resolved_serial == "10.0.0.3:5557"
    assert job.run.step_wait_sec == 0
    assert job.run.mute_after_case is False
    assert job.tts.rate == -1.5
    assert job.precondition.step_settle_overrides == {"打开爱奇艺": 3.5}
    assert config.load_config(base).adb.resolved_serial == "10.0.0.2:5557"
    assert json.loads(override.read_text(encoding="utf-8"))["adb"] == {"host": "10.0.0.3", "serial": None}


def test_device_settings_reject_invalid_values_before_saving(tmp_path, monkeypatch):
    base = tmp_path / "device.yaml"
    base.write_text("adb:\n  host: 10.0.0.2\n", encoding="utf-8")
    override = tmp_path / "device-config.json"
    monkeypatch.setattr(config, "DEFAULT_CONFIG_PATH", base)
    monkeypatch.setattr(config, "DEVICE_OVERRIDES_PATH", override)

    for changes in (
        {"adb": {"port": 65536}},
        {"adb": {"host": "", "serial": None}},
        {"capture": {"fps": "2"}},
        {"asr": {"enabled": "false"}},
        {"precondition": {"step_settle_overrides": {"打开设置": -1}}},
        {"run": {"unknown": True}},
    ):
        with pytest.raises(ValueError):
            device_settings.save_device_settings(changes)
        assert not override.exists()


def test_runner_copies_recording_to_case_evidence(tmp_path):
    source = tmp_path / "3860810a-8d23-4623-a3f1-acecc70643eb"
    source.mkdir()
    (source / "meta.json").write_text('{"name":"wake.wav"}', encoding="utf8")
    with wave.open(str(source / "recording.wav"), "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        wav.writeframes(b"\x01\x00" * 8000)
    out = tmp_path / "case_wake.wav"
    recording = select_wake_audio(out, root=tmp_path)
    assert recording["name"] == "wake.wav" and recording["duration_sec"] == 0.5
    assert out.read_bytes() == (source / "recording.wav").read_bytes()
