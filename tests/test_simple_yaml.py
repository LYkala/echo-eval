from pathlib import Path

from echo_eval.config import _load_simple_yaml, load_config

DEVICE_EXAMPLE = Path(__file__).resolve().parents[1] / "configs" / "device.yaml.example"


def test_simple_yaml_parses_device_file():
    text = DEVICE_EXAMPLE.read_text(encoding="utf-8")
    data = _load_simple_yaml(text)
    assert data["adb"]["host"] == "192.168.0.100"
    assert data["adb"]["port"] == 5555
    assert data["capture"]["duration_sec"] == 15
    assert data["stimulus"]["enabled"] is False
    assert data["stimulus"]["start_delay_sec"] == 1.0


def test_load_config_via_simple_parser(monkeypatch):
    monkeypatch.setattr(
        "echo_eval.config._load_config_text",
        lambda _path, text: _load_simple_yaml(text),
    )
    loaded = load_config(DEVICE_EXAMPLE)
    assert loaded.adb.resolved_serial == "192.168.0.100:5555"
    assert loaded.capture.fps == 1.0
