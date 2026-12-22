import base64
import hashlib
import json
from pathlib import Path
import shutil
from zipfile import ZipFile

import pytest

from echo_eval.background_s50 import APK, MODE, available, prepare_payload, tool_directory


def test_checkout_supplies_signed_apk_but_requires_local_samples(tmp_path, monkeypatch):
    monkeypatch.delenv("ECHO_EVAL_S50_BACKGROUND_DIR", raising=False)
    relative_apk = Path("tools/s50-background") / APK
    bundled = tmp_path / relative_apk
    bundled.parent.mkdir(parents=True)
    shutil.copyfile(Path(__file__).resolve().parents[1] / relative_apk, bundled)

    assert not available(tmp_path)
    directory = tool_directory(tmp_path)
    (directory / "packets").mkdir(parents=True)
    (directory / "manifest.json").write_text("[]", encoding="utf-8")
    assert available(tmp_path)

    # A local APK is an explicit override for a different assistant build.
    (directory / APK).write_bytes(b"invalid local APK")
    assert not available(tmp_path)


def test_prepare_payload_with_sample_integrity_and_optional_override(tmp_path):
    image = b"test JPEG bytes"
    content = [
        {"type": "image", "data": base64.b64encode(image).decode()},
        {"type": "uitree", "data": [{"label": "播放"}]},
    ]
    item = {"id": "02", "appName": "test.app", "treeNodes": 1, "jpegSha256": hashlib.sha256(image).hexdigest()}
    (tmp_path / "manifest.json").write_text(json.dumps([item]), encoding="utf-8")
    (tmp_path / "packets").mkdir()
    packet = {
        "MessageType": "TaskAssignment", "UserIntent": "33", "UserInputText": "播放",
        "UserInputObject": json.dumps({"code": 200101, "data": {"appName": "test.app", "content": content}}),
    }
    sample = tmp_path / "packets" / "02.json"
    sample.write_text(json.dumps(packet), encoding="utf-8")
    plan = {"engine": "s50-batch", "timeout": 8, "interval": 2, "lanes": [{"slot": 2, "text": ""}]}
    assert json.loads(prepare_payload(tmp_path, plan))["packets"] == [packet]
    plan["lanes"][0]["text"] = "继续播放"
    sent = json.loads(prepare_payload(tmp_path, plan))["packets"][0]
    assert sent == {**packet, "UserInputText": "继续播放"}
    item["jpegSha256"] = "wrong"
    (tmp_path / "manifest.json").write_text(json.dumps([item]), encoding="utf-8")
    with pytest.raises(ValueError, match="开发清单"):
        prepare_payload(tmp_path, plan)


def test_capability_requires_test_mode_and_signed_package_container(tmp_path, monkeypatch):
    monkeypatch.setenv("ECHO_EVAL_S50_BACKGROUND_DIR", str(tmp_path))
    (tmp_path / "manifest.json").write_text("[]", encoding="utf-8")
    (tmp_path / "packets").mkdir()
    package = tmp_path / APK
    package.write_bytes(b"invalid zip")
    assert not available(tmp_path)
    for dex, with_signature, expected in [(b"old mode", True, False), (MODE.encode(), False, False)]:
        with ZipFile(package, "w") as apk:
            apk.writestr("classes.dex", dex)
            if with_signature:
                apk.writestr("META-INF/TEST.RSA", b"test fixture")
        assert available(tmp_path) is expected
