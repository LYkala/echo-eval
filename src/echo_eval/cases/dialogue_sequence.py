"""Preflight saved dialogue manifests without unpacking audio or opening ADB."""
import json
import sys
from pathlib import Path
from zipfile import ZipFile

from echo_eval.cases.cloud_voice_dataset import archive_cases
from echo_eval.s50_local.environment import dataset_language


def inspect(entry, barge):
    path = Path(entry["path"])
    language = dataset_language(path)
    with ZipFile(path) as archive:
        cases = archive_cases(archive)
    selected = {part.strip() for part in entry.get("caseId", "").split(",") if part.strip()}
    if selected:
        cases = [case for case in cases if case.case_id in selected]
        if len(cases) != len(selected):
            return {"error": "用例编号不在所选数据集中"}
    if barge:
        from echo_eval.runner.dialogue_barge import targets
        if not any(targets(case, barge) for case in cases):
            return {"error": "没有符合打断设置的轮次，请选择多轮用例"}
    return {"language": language, "firstCase": cases[0].case_id, "count": len(cases)}


def main():
    request = json.loads(sys.argv[1])
    results = []
    for entry in request["entries"]:
        try:
            results.append(inspect(entry, request.get("barge")))
        except Exception:
            results.append({"error": "请使用带有 language 列的中、英或埃及阿语单语包"})
    print(json.dumps(results))


if __name__ == "__main__":
    main()
