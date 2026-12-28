"""Read main-dialogue text inputs from the 020 dataset format."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Sequence
from zipfile import BadZipFile


@dataclass
class DialogueRound:
    turn: int
    input_text: str
    source_row: int
    metadata: dict[str, Any]
    noise_mix: dict[str, Any] | None = None


@dataclass
class DialogueCase:
    case_id: str
    rounds: list[DialogueRound]


def _parse_rows(rows: Iterable[Sequence[Any]], source: str) -> list[DialogueCase]:
    records = iter(rows)
    header = [str(v).strip() if v is not None else "" for v in next(records, ())]
    required = ("id", "turn", "expected_text")
    missing = [name for name in required if name not in header]
    if missing:
        raise ValueError(f"{source} 缺少主对话列：{', '.join(missing)}")
    names = [name for name in header if name]
    if len(names) != len(set(names)):
        raise ValueError(f"{source} 含重名列")

    groups: dict[str, dict[int, DialogueRound]] = {}
    for row_num, row in enumerate(records, 2):
        if all(v is None or str(v).strip() == "" for v in row):
            continue
        location = f"{source} 第 {row_num} 行"
        if any(v is not None and str(v).strip() for v in row[len(header):]):
            raise ValueError(f"{location} 存在超出表头的数据")
        fields = {name: row[i] if i < len(row) else None
                  for i, name in enumerate(header) if name}
        raw_id = fields.pop("id")
        case_id = "" if raw_id is None else str(raw_id).strip()
        if not case_id:
            raise ValueError(f"{location} 缺少 id")
        raw_turn = fields.pop("turn")
        if isinstance(raw_turn, float) and raw_turn.is_integer():
            raw_turn = int(raw_turn)
        turn_text = str(raw_turn).strip()
        if not turn_text.isdecimal() or int(turn_text) < 1:
            raise ValueError(f"{location} 的 turn 必须为正整数")
        turn = int(turn_text)
        text = fields.pop("expected_text")
        if not isinstance(text, str) or not text.strip():
            raise ValueError(f"{location} 缺少有效的 expected_text 输入文本")
        rounds = groups.setdefault(case_id, {})
        if turn in rounds:
            raise ValueError(f"{location} 的 id={case_id}, turn={turn} 与第 {rounds[turn].source_row} 行重复")
        rounds[turn] = DialogueRound(turn, text, row_num, fields)

    if not groups:
        raise ValueError(f"{source} 没有主对话用例")
    return [DialogueCase(case_id, [rounds[n] for n in sorted(rounds)])
            for case_id, rounds in groups.items()]


def load_dialogue_csv(stream, source: str) -> list[DialogueCase]:
    return _parse_rows(csv.reader(stream), source)


def load_dialogue_cases(path: Path | str) -> list[DialogueCase]:
    """Preserve case order and group complete input utterances by id and turn."""
    path = Path(path)
    if path.suffix.lower() == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as handle:
            return load_dialogue_csv(handle, str(path))
    if path.suffix.lower() != ".xlsx":
        raise ValueError("主对话数据集支持 .xlsx 或 UTF-8 .csv")
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise ValueError("读取主对话 XLSX 需要 openpyxl，请执行 python -m pip install openpyxl") from exc
    try:
        workbook = load_workbook(path, read_only=True, data_only=True)
    except BadZipFile as exc:
        raise ValueError(f"{path} 不是有效的 XLSX 文件") from exc
    try:
        if "cases" not in workbook.sheetnames:
            raise ValueError(f"{path} 缺少 cases 工作表")
        return _parse_rows(workbook["cases"].values, f"{path} [cases]")
    finally:
        workbook.close()
