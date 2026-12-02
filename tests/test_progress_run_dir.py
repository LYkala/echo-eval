"""progress.json should retain run_dir for cancel/partial history."""
from __future__ import annotations

import json
from pathlib import Path

from echo_eval.runner import progress
from echo_eval.runner.progress import init_progress, update_case


def test_progress_stores_run_dir(tmp_path: Path, monkeypatch):
    prog = tmp_path / "progress.json"
    monkeypatch.setenv("ECHO_EVAL_PROGRESS_FILE", str(prog))
    init_progress([("CASE-1", "示例")])
    update_case(
        index=1,
        case_id="CASE-1",
        name="示例",
        device_status="done",
        device_label="设备执行完成",
        judge_status="queued",
        run_dir=str(tmp_path / "20260101_CASE-1"),
    )
    data = json.loads(prog.read_text(encoding="utf-8"))
    assert data["cases"][0]["run_dir"].endswith("20260101_CASE-1")
    assert data["device_done"] == 1


def test_windows_progress_file_sharing_errors_retry_without_losing_cases(tmp_path, monkeypatch):
    target = tmp_path / "progress.json"
    monkeypatch.setenv("ECHO_EVAL_PROGRESS_FILE", str(target))
    init_progress([("A", "用例 A"), ("B", "用例 B")])

    read_text = Path.read_text
    replace = Path.replace
    waits = []
    read_attempts = 0
    write_attempts = 0

    def temporarily_blocked():
        error = PermissionError("Windows progress file lock")
        error.winerror = 5
        return error

    def locked_read(path, *args, **kwargs):
        nonlocal read_attempts
        if path == target:
            read_attempts += 1
            if read_attempts == 1:
                raise temporarily_blocked()
        return read_text(path, *args, **kwargs)

    def locked_replace(path, dst):
        nonlocal write_attempts
        if dst == target:
            write_attempts += 1
            if write_attempts <= 2:
                raise temporarily_blocked()
        return replace(path, dst)

    monkeypatch.setattr(Path, "read_text", locked_read)
    monkeypatch.setattr(Path, "replace", locked_replace)
    monkeypatch.setattr(progress.time, "sleep", waits.append)

    update_case(index=1, case_id="A", name="用例 A", device_status="running")

    assert read_attempts == 2
    assert write_attempts == 3
    assert len(waits) == 3
    rows = json.loads(read_text(target, encoding="utf-8"))["cases"]
    assert [(row["case_id"], row["device_status"]) for row in rows] == [("A", "running"), ("B", "pending")]
