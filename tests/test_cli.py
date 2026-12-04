import csv
import hashlib
import json
import wave

import pytest

from run import main, remaining_ids


@pytest.fixture
def dataset(tmp_path):
    path = tmp_path / "cases.csv"
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["id", "turn", "expected_text", "audio_path"])
        for case_id in ("001", "003", "004"):
            writer.writerow([case_id, 1, "问句", "question.wav"])
    with wave.open(str(tmp_path / "question.wav"), "wb") as f:
        f.setparams((1, 2, 16000, 0, "NONE", ""))
        f.writeframes(b"\0\0" * 1600)
    return path


def test_resume_legacy_case_boundary_and_no_device_access(dataset, tmp_path, capsys):
    summary = dict(total=3, stop_reason="设备未就绪", results=[dict(case_id="001", name="问句")],
                   remaining_case_ids=["003", "004"])
    (tmp_path / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    assert remaining_ids(tmp_path, dataset) == "003,004"
    assert main(["check", "--data", str(dataset), "--resume-from", str(tmp_path)]) == 0
    assert "2 个用例，2 轮" in capsys.readouterr().out
    summary["stop_reason"] = ""
    (tmp_path / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    with pytest.raises(ValueError):
        remaining_ids(tmp_path, dataset)


def test_resume_selected_batch_checks_file_and_order(dataset, tmp_path):
    digest = hashlib.sha256(dataset.read_bytes()).hexdigest()
    progress = dict(total=2, stop_reason="操作员中止批次", results=[dict(case_id="001")], remaining_case_ids=["004"])
    (tmp_path / "summary.json").write_text(json.dumps(progress), encoding="utf-8")
    manifest = dict(csv_sha256=digest, case_ids=["001", "004"])
    (tmp_path / "input.json").write_text(json.dumps(manifest), encoding="utf-8")
    assert remaining_ids(tmp_path, dataset) == "004"
    dataset.write_bytes(dataset.read_bytes() + b"\n")
    with pytest.raises(ValueError):
        remaining_ids(tmp_path, dataset)
