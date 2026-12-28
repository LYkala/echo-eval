from pathlib import Path
from types import SimpleNamespace

import pytest

from echo_eval import cli
from echo_eval.cases.excel_cases import load_cases


def test_load_sample_csv():
    path = Path("cases/examples/sample_weather.csv")
    cases = load_cases(path, default_wait_sec=3)
    assert len(cases) == 1
    c = cases[0]
    assert c.case_id == "demo_weather_001"
    assert len(c.steps) == 2
    assert "天气" in c.steps[1].text
    assert c.steps[0].wait_sec == 2.0
    assert c.steps[1].wait_sec == 3.0
    expects = c.exceptions()
    assert any("天气" in e for e in expects)


def test_filter_case_id():
    path = Path("cases/examples/sample_weather.csv")
    cases = load_cases(path, case_id="demo_weather_001")
    assert len(cases) == 1


def test_run_reads_selected_case_ids_from_file(tmp_path, monkeypatch):
    dataset = tmp_path / "cases.csv"
    dataset.write_text(
        '用例编号,用例名称,测试步骤,预期结果\n"case,one",第一条,打开音乐,显示音乐\n'
        "case-two,第二条,打开设置,显示设置\n",
        encoding="utf-8",
    )
    selection = tmp_path / "ids.json"
    selection.write_text('["case,one"]', encoding="utf-8")

    def fake_run(path, *, case_id, **kwargs):
        assert [case.case_id for case in load_cases(path, case_id=case_id)] == ["case,one"]
        return SimpleNamespace(results=[], passed_count=1, failed_count=0, error_count=0, judge_skipped_count=0, summary_path=None)

    monkeypatch.setattr(cli, "run_excel", fake_run)
    assert cli.main(["run", "--excel", str(dataset), "--case-ids-file", str(selection)]) == 0


@pytest.mark.parametrize("invalid_selection", ["[]", '[""]', '{"id": "one"}'])
def test_run_rejects_invalid_case_selection_file(tmp_path, monkeypatch, invalid_selection):
    selection = tmp_path / "ids.json"
    selection.write_text(invalid_selection, encoding="utf-8")

    def unexpected_run(*args, **kwargs):
        pytest.fail("an invalid selection must not start the runner")

    monkeypatch.setattr(cli, "run_excel", unexpected_run)
    assert cli.main(["run", "--excel", "unused.csv", "--case-ids-file", str(selection)]) == 2
