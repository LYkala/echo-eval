import csv
import json
from types import SimpleNamespace

from echo_eval.judge import dialogue_timing
from echo_eval.runner import dialogue_voice
from echo_eval.runner.voice_followup import write_turns
from test_dialogue_asr_ownership import make_case


def test_sealed_capture_publishes_owned_text_and_keeps_recorded_chain(tmp_path,monkeypatch):
    rounds,timelines=make_case()
    for i,events in enumerate(timelines,1):
        d=tmp_path/"1"/f"turn-{i}"
        d.mkdir(parents=True)
        (d/"timeline.json").write_text(json.dumps(events),encoding="utf8")
    monkeypatch.setattr(dialogue_voice,"shell_bytes",lambda *args,**kw:b"")
    monkeypatch.setattr(dialogue_timing,"measure_owned_audio",lambda *args,**kw:{})
    from echo_eval.judge import dialogue_wer
    monkeypatch.setattr(dialogue_wer,"word_errors",lambda pairs,lang:[
        dict(word_errors=0,reference_words=2,wer=0) for ref,hyp in pairs if ref==hyp])
    dialogue_voice.review_case_scores(tmp_path/"1",rounds,object())
    case=SimpleNamespace(case_id="C",rounds=[SimpleNamespace(turn=r["turn"],input_text=r["expected_text"]) for r in rounds])
    write_turns(tmp_path,[case],[dict(rounds=rounds)])
    with (tmp_path/"turn_results.csv").open(encoding="utf-8-sig",newline="") as f:
        rows=list(csv.DictReader(f))
    assert [(r["ASR原文"],r["WER"]) for r in rows]==[("早上吃什么","0"),("几点出发","0")]
    assert rounds[0]["asr_text"]=="早上吃什么几点出发"
    assert json.loads((tmp_path/"1/turn-2/voice.json").read_text(encoding="utf8"))["asr_ownership"]["text"]=="几点出发"


def test_review_list_keeps_high_cer_and_withholds_uncertain_transcript(tmp_path):
    from echo_eval.judge.dialogue_table import write_asr_review

    scores = [
        {"metric": "CER", "error_rate": 2, "text": "有多字"},
        {"status": "skipped", "ownership": {"status": "review", "original_text": "累计文本",
         "basis": "缺包", "evidence": {"record_seq": 12}}},
        {"metric": "CER", "error_rate": 1}, {"metric": "CER", "error_rate": None},
    ]
    write_asr_review(tmp_path, [dict(case_id="C", turn=i, question="问句", asr=a) for i,a in enumerate(scores,1)])
    with (tmp_path / "ASR待复核.csv").open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    assert [(r["轮次"], r["参与统计"], r["中文CER"]) for r in rows] == [("1", "是", "2"), ("2", "否", "")]
    assert (rows[1]["采集原ASR原文"], rows[1]["原因"], rows[1]["设备记录序号"]) == ("累计文本", "缺包", "12")
