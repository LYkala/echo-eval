"""Summarize GUI success per utterance and dataset path."""
from __future__ import annotations

import json
import re
import sys
from collections import defaultdict, deque
from collections.abc import Iterator
from contextlib import redirect_stdout
from pathlib import Path
from zipfile import BadZipFile

from echo_eval.cases.excel_cases import CaseRound, EvalCase, _expected_chunks_from_cell, parse_cases_file
from echo_eval.runner.run_export import _normal_expectation, _read_json, step_judgments


_PATHS = {"快路径": "fast", "中路径": "medium", "慢路径": "slow"}
_FINAL_STATUSES = ("passed", "failed", "error")


def _capture_folder(run_dir: str, root: Path) -> Path | None:
    try:
        folder = Path(run_dir).resolve() if run_dir and Path(run_dir).is_absolute() else root
    except (OSError, RuntimeError, ValueError):
        return None
    return folder if folder != root and folder.is_relative_to(root) else None


def _saved_case(case_id: str, data: dict) -> tuple[EvalCase, set[int]]:
    case = EvalCase(case_id, case_id)
    needs_category = set()
    rows = data.get("rounds")
    if data.get("case_id") != case_id or not isinstance(rows, list):
        return case, needs_category
    for row in rows:
        if not isinstance(row, dict):
            continue
        source_row = row.get("source_row")
        round_index = row.get("round_index")
        utterances = row.get("utterances")
        if not isinstance(source_row, int) or not isinstance(round_index, int) or not isinstance(utterances, list):
            continue
        utterances = [text for text in utterances if isinstance(text, str) and text.strip()]
        if not utterances:
            continue
        case.rounds.append(CaseRound(
            round_index=round_index, source_row=source_row, utterances=utterances,
            category=str(row.get("category") or ""), expected=str(row.get("expected") or ""),
        ))
        if "category" not in row:
            needs_category.add(source_row)
    return case, needs_category


def _source_cases(source: str | None) -> dict[str, EvalCase]:
    if not source:
        return {}
    try:
        return {case.case_id: case for case in parse_cases_file(source)}
    except (OSError, ValueError, BadZipFile, ImportError):
        return {}


def _evaluation(folder: Path, root: Path) -> dict:
    evaluation = _read_json(folder / "evaluation.json", root)
    if evaluation:
        return evaluation
    embedded = _read_json(folder / "run_meta.json", root).get("evaluation")
    return embedded if isinstance(embedded, dict) else {}


def _restore_legacy_steps(case: EvalCase, data: dict) -> None:
    steps = data.get("steps")
    if data.get("case_id") != case.case_id or not isinstance(steps, list):
        return
    commands = [step["text"] for step in steps if isinstance(step, dict)
                and isinstance(step.get("text"), str) and step["text"].strip()]
    if commands:
        case.rounds.append(CaseRound(0, 0, commands, str(data.get("expected") or "")))


def _tally(counts: dict[str, dict[str, int]], row: CaseRound, passed: int, total: int) -> None:
    counts["overall"]["passed"] += passed
    counts["overall"]["count"] += total
    if category := _PATHS.get(row.category.strip()):
        counts[category]["passed"] += passed
        counts[category]["count"] += total


def _confirmed_commands(case: EvalCase, timeline: dict) -> Iterator[CaseRound]:
    steps = timeline.get("steps")
    if not isinstance(steps, list):
        return
    commands = ((row, text) for row in case.rounds for text in row.utterances)
    for index, ((row, text), step) in enumerate(zip(commands, steps), 1):
        if not isinstance(step, dict) or step.get("index") != index or step.get("text") != text:
            break
        if row.source_row and step.get("source_row") not in (None, row.source_row):
            break
        if row.round_index and step.get("round_index") not in (None, row.round_index):
            break
        yield row


def _numbered_verdicts(parts: list[str], items: list[dict]) -> list[bool | None]:
    positions = defaultdict(deque)
    for index, part in enumerate(parts):
        positions[_normal_expectation(part)].append(index)
    outcomes = [None] * len(parts)
    anonymous = []
    for item in items:
        passed = item.get("result") == "success"
        expected = _normal_expectation(item.get("expectation"))
        if not expected:
            anonymous.append(passed)
        elif positions[expected]:
            outcomes[positions[expected].popleft()] = passed
    missing = [index for index, outcome in enumerate(outcomes) if outcome is None]
    if len(items) == len(parts) and len(anonymous) == len(missing):
        # The judge is instructed to list expectations in dataset order.
        for index, passed in zip(missing, anonymous):
            outcomes[index] = passed
    return outcomes


def _count_judgments(counts: dict[str, dict[str, int]], case: EvalCase, evaluation: dict, status: str) -> None:
    utterance_count = sum(len(row.utterances) for row in case.rounds)
    numbered = {}
    for row in case.rounds:
        if len(row.utterances) > 1:
            lines = [line.strip() for line in row.expected.splitlines() if line.strip()]
            parts = _expected_chunks_from_cell(row.expected)
            if len(parts) == len(row.utterances) and all(re.match(r"^\d+[.、)）]\s*\S", line) for line in lines):
                numbered[row.source_row] = parts

    judgments, _ = step_judgments(case, evaluation, keep_partial_rows=set(numbered))
    for row in case.rounds:
        count = len(row.utterances)
        items = judgments.get(row.source_row)
        if not items:
            if status == "passed" or utterance_count == 1:
                _tally(counts, row, count if status == "passed" else 0, count)
            continue

        all_passed = all(item.get("result") == "success" for item in items)
        if count == 1:
            _tally(counts, row, int(all_passed), 1)
        elif parts := numbered.get(row.source_row):
            outcomes = _numbered_verdicts(parts, items)
            if status == "passed" and all_passed:
                _tally(counts, row, count, count)
            else:
                _tally(counts, row, outcomes.count(True), count - outcomes.count(None))
        elif all_passed and len(items) >= len(_expected_chunks_from_cell(row.expected)):
            # A passed compound expectation supports every command in its round.
            _tally(counts, row, count, count)


def job_path_success(jobs: dict[str, dict], artifacts_root: Path) -> dict[str, dict[str, dict[str, int]]]:
    root = artifacts_root.resolve()
    source_cache: dict[str | None, dict[str, EvalCase]] = {}
    results = {}
    for job_id, job in jobs.items():
        counts = {path: {"passed": 0, "count": 0} for path in ("overall", *_PATHS.values())}
        source = job.get("source")
        for result in job["cases"]:
            status = result.get("status")
            if status not in _FINAL_STATUSES:
                continue
            case_id = result["case_id"]
            folder = _capture_folder(result.get("run_dir") or "", root)
            saved_data = _read_json(folder / "case.json", root) if folder else {}
            case, needs_category = _saved_case(case_id, saved_data)
            if not case.rounds or needs_category:
                if source not in source_cache:
                    source_cache[source] = _source_cases(source)
                original = source_cache[source].get(case_id)
                if original and not case.rounds:
                    case = original
                elif original:
                    original_rows = {row.source_row: row for row in original.rounds}
                    for row in case.rounds:
                        match = original_rows.get(row.source_row)
                        if row.source_row in needs_category and match and match.utterances == row.utterances:
                            row.category = match.category
            if not case.rounds:
                _restore_legacy_steps(case, saved_data)
            manual = result.get("manual_verdict")
            if manual in ("passed", "failed"):
                for row in case.rounds:
                    count = len(row.utterances)
                    _tally(counts, row, count if manual == "passed" else 0, count)
            elif status == "error":
                timeline = _read_json(folder / "timeline.json", root) if folder else {}
                for row in _confirmed_commands(case, timeline):
                    _tally(counts, row, 0, 1)
            elif case.rounds:
                evaluation = _evaluation(folder, root) if folder else {}
                _count_judgments(counts, case, evaluation, status)
        results[job_id] = counts
    return results


if __name__ == "__main__":
    jobs = json.load(sys.stdin.buffer)
    with redirect_stdout(sys.stderr):  # Dataset parser warnings cannot corrupt the JSON response.
        items = job_path_success(jobs, Path(sys.argv[1]))
    print(json.dumps({"items": items}))
