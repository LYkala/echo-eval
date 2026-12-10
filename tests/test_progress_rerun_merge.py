"""Partial rerun must keep sibling cases in progress.json."""
from __future__ import annotations

import json
from pathlib import Path

from echo_eval.runner import progress as progress_mod


def test_init_progress_keeps_siblings_on_partial_rerun(tmp_path: Path, monkeypatch):
    path = tmp_path / "progress.json"
    monkeypatch.setenv("ECHO_EVAL_PROGRESS_FILE", str(path))
    start = "2026-12-10T10:00:00+08:00"
    finish = "2026-12-10T10:00:08+08:00"
    retry_start = "2026-12-10T10:10:00+08:00"
    retry_finish = "2026-12-10T10:10:06+08:00"

    progress_mod.init_progress(
        [("case_a", "A"), ("case_b", "B"), ("case_c", "C")]
    )
    monkeypatch.setattr(progress_mod, "_now", lambda: start)
    progress_mod.update_case(index=1, case_id="case_a", name="A", device_status="running")
    progress_mod.update_case(index=2, case_id="case_b", name="B", device_status="running")
    monkeypatch.setattr(progress_mod, "_now", lambda: finish)
    progress_mod.update_case(
        index=1,
        case_id="case_a",
        name="A",
        status="passed",
        device_status="done",
        judge_status="passed",
        run_dir=str(tmp_path / "a"),
    )
    progress_mod.update_case(
        index=2,
        case_id="case_b",
        name="B",
        status="failed",
        device_status="done",
        judge_status="failed",
        run_dir=str(tmp_path / "b"),
    )
    progress_mod.update_case(
        index=3,
        case_id="case_c",
        name="C",
        status="passed",
        device_status="done",
        judge_status="passed",
        run_dir=str(tmp_path / "c"),
    )

    # Single-case overwrite rerun of B only.
    progress_mod.init_progress([("case_b", "B")])
    data = json.loads(path.read_text(encoding="utf-8"))
    ids = [c["case_id"] for c in data["cases"]]
    assert ids == ["case_a", "case_b", "case_c"]
    by_id = {c["case_id"]: c for c in data["cases"]}
    assert by_id["case_a"]["status"] == "passed"
    assert by_id["case_a"]["run_dir"].endswith("a")
    assert by_id["case_c"]["status"] == "passed"
    assert by_id["case_b"]["status"] == "pending"
    assert by_id["case_b"]["device_status"] == "pending"
    assert "run_dir" not in by_id["case_b"]
    assert "started_at" not in by_id["case_b"]
    assert "finished_at" not in by_id["case_b"]
    assert data["total"] == 3

    # Runner passes batch-local index=1 for the only rerun case; must update B,
    # not sibling A which still has progress index 1.
    monkeypatch.setattr(progress_mod, "_now", lambda: retry_start)
    progress_mod.update_case(index=1, case_id="case_b", name="B", status="running", device_status="running")
    monkeypatch.setattr(progress_mod, "_now", lambda: retry_finish)
    progress_mod.update_case(
        index=1,
        case_id="case_b",
        name="B",
        status="error",
        device_status="error",
        judge_status="skipped",
        device_label="唤醒失败",
    )
    data2 = json.loads(path.read_text(encoding="utf-8"))
    by_id2 = {c["case_id"]: c for c in data2["cases"]}
    assert by_id2["case_a"]["status"] == "passed"
    assert by_id2["case_a"]["device_status"] == "done"
    assert by_id2["case_a"]["started_at"] == start
    assert by_id2["case_a"]["finished_at"] == finish
    assert by_id2["case_b"]["status"] == "error"
    assert by_id2["case_b"]["device_status"] == "error"
    assert by_id2["case_b"]["judge_status"] == "skipped"
    assert by_id2["case_b"]["started_at"] == retry_start
    assert by_id2["case_b"]["finished_at"] == retry_finish
    assert by_id2["case_c"]["status"] == "passed"


def test_case_execution_times_labels_and_full_error_survive_progress_updates(tmp_path, monkeypatch):
    path = tmp_path / "progress.json"
    monkeypatch.setenv("ECHO_EVAL_PROGRESS_FILE", str(path))
    labels = {"SYS-001": ["快路径", "慢路径"]}
    case = {"index": 1, "case_id": "SYS-001", "name": "测试"}
    progress_mod.init_progress([("SYS-001", "测试")], path_labels_by_id=labels)

    times = iter(["2026-12-01T08:00:00Z", "2026-12-01T08:00:01Z", "2026-12-01T08:00:03Z", "2026-12-01T08:00:04Z"])
    monkeypatch.setattr(progress_mod, "_now", lambda: next(times))
    progress_mod.update_case(**case, device_status="running")
    progress_mod.update_case(**case, device_status="running")
    progress_mod.update_case(**case, device_status="done")
    error = "评判失败\n" + "详细原因" * 40
    progress_mod.update_case(**case, status="error", judge_status="error", error=error)

    row = json.loads(path.read_text(encoding="utf-8"))["cases"][0]
    assert row["started_at"] == "2026-12-01T08:00:00Z"
    assert row["finished_at"] == "2026-12-01T08:00:03Z"
    assert row["path_labels"] == labels["SYS-001"]
    assert row["error"] == error
