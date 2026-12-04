import csv

import pytest

from echo_eval.cases.dialogue_cases import load_dialogue_cases


def test_xlsx_reads_cases_sheet_and_keeps_whole_input(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    wb.active.title = "说明"
    sheet = wb.create_sheet("cases")
    sheet.append(["item_id", "id", "expected_text", "turn", "audio_path", "is_bargein"])
    sheet.append([99, "A", "1. 下一行\n继续→不要拆开", 2, "A.wav", "no"])
    sheet.append([42, "B", "第二组", 1, None, "yes"])
    sheet.append([100, "A", "第一轮", 1, None, "no"])
    path = tmp_path / "输入.xlsx"
    wb.save(path)
    cases = load_dialogue_cases(path)
    assert [c.case_id for c in cases] == ["A", "B"]
    first, second = cases[0].rounds
    assert (first.turn, first.input_text, first.source_row) == (1, "第一轮", 4)
    assert (second.turn, second.input_text, second.source_row) == (2, "1. 下一行\n继续→不要拆开", 2)
    assert second.metadata == {"item_id": 99, "audio_path": "A.wav", "is_bargein": "no"}


def test_csv_keeps_quoted_text_and_leading_zero_id(tmp_path):
    path = tmp_path / "cases.csv"
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["id", "turn", "expected_text"])
        writer.writerow(["001", 1, '你好, "S50"'])
    case, = load_dialogue_cases(path)
    assert case.case_id == "001"
    assert case.rounds[0].input_text == '你好, "S50"'


@pytest.mark.parametrize(("data", "message"), [
    ("用例 ID,文本语料\nA,你好", "缺少主对话列"),
    ("id,turn,expected_text\nA,1,第一句\nA,1,重复", "第 3 行.*第 2 行"),
    ("id,turn,expected_text\nA,1.5,你好", "第 2 行.*turn"),
    ("id,turn,expected_text\nA,1,", "第 2 行.*expected_text"),
    ("id,turn,expected_text\n,1,你好", "第 2 行.*id"),
])
def test_invalid_dataset_explains_failure(tmp_path, data, message):
    path = tmp_path / "bad.csv"
    path.write_text(data, encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        load_dialogue_cases(path)
