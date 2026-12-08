import csv
from datetime import datetime, timezone
import json

from echo_eval.judge.dialogue_asr_ownership import case_reviews
from echo_eval.judge.dialogue_evidence import asr_score
from echo_eval.judge.dialogue_quality import score_batch


def make_case():
    wake = dict(run="boot",request_id="r",generation=1,session_id="s")
    rows = [dict(case_id="C",turn=i,expected_text=text,asr_text=hypothesis,
                 outcome="reply_unconfirmed",attribution={"status":"window"},
                 question_playback_completed=True,question_device_start_ms=i*10000,wake_event=wake)
            for i,text,hypothesis in ((1,"早上吃什么","早上吃什么几点出发"),(2,"几点出发",None))]
    def event(sec,seq,rev,text):
        return dict(wake,event="ASR_FINAL",complete=True,turn="u",record_seq=seq,revision=str(rev),text=text,
                    time=datetime.fromtimestamp(sec,timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f %z"))
    a = event(15,10,1,"早上吃什么")
    b = event(25,11,2,"早上吃什么几点出发")
    return rows, [[a],[a,b]]


def test_parts_duplicates_boundaries_and_formal_report(tmp_path):
    rows,windows=make_case()
    a,b=windows[1]
    part1=dict(b,text="早上吃什",text_id=8,parts=2,part=1)
    part2=dict(b,text="么几点出发",text_id=8,parts=2,part=2,record_seq=12)
    windows[1]=[part2,a,part1,part1]
    decisions=case_reviews(rows,windows)
    assert [(k,d["text"]) for k,d in decisions.items()]==[(1,"早上吃什么"),(2,"几点出发")]
    assert decisions[2]["evidence"]["record_seq"]==12 and rows[1]["asr_text"] is None
    for row,events in zip(rows,windows):
        d=tmp_path/"1"/f'turn-{row["turn"]}'
        d.mkdir(parents=True)
        (d/"voice.json").write_text(json.dumps(row),encoding="utf8")
        (d/"timeline.json").write_text(json.dumps(events),encoding="utf8")
    out=tmp_path/"quality"
    for _ in range(2):
        summary=score_batch(tmp_path,out,None,"","",report_only=True)
        assert summary["asr"]["zh"]["error_rate"]==0 and summary["asr_ownership_status"]=={"corrected":2}
        with (out/"turns.csv").open(encoding="utf-8-sig",newline="") as f:
            assert [r["ASR 评分原文"] for r in csv.DictReader(f)]==["早上吃什么","几点出发"]
    assert json.loads((out/"1/turn-2/metrics.json").read_text(encoding="utf8"))["asr"]["ownership"]["original_text"] is None
    assert case_reviews(rows,[[a],[part2]]) == {}


def test_late_previous_completion_and_separate_keys_are_not_transferred():
    rows,windows=make_case()
    windows[0][0]["text"]="早上"
    windows[1][-1]["text"]="早上吃什么"
    assert not case_reviews(rows,windows)
    for edits in ({"session_id":"other"},{"turn":"other"},{"request_id":"other"},{"gap":True},{"complete":False},{"suppressed":True}):
        r,w=make_case()
        w[1][-1].update(edits)
        assert not case_reviews(r,w)
    r,w=make_case()
    r[1]["question_playback_completed"]=False
    assert not case_reviews(r,w)


def test_ambiguous_rewrite_and_conflicting_empty_final_stay_visible():
    r,w=make_case()
    w[1][-1]["text"]="修订过的第一句话和第二句"
    d=case_reviews(r,w)
    assert d[1]["status"]==d[2]["status"]=="review"
    assert asr_score(dict(r[1],asr_ownership=d[2]),[])["status"]=="skipped"
    r,w=make_case()
    r[1]["missing_asr_kind"]="empty_final"
    assert case_reviews(r,w)[2]["status"]=="review"
    native=dict(r[1],attribution={},asr_text=None)
    assert asr_score(native,[])["error_rate"]==1
    r,w=make_case()
    r[1]["expected_text"]=r[0]["expected_text"]
    assert case_reviews(r,w)[2]["status"]=="review"


def test_native_insertions_are_not_capped_and_conflicting_revisions_are_not_split():
    r,w=make_case()
    meta=dict(r[0],expected_text="出发",asr_text="您好出发走另外一条路")
    assert asr_score(meta,[])["error_rate"]>1
    final=w[1][-1]
    w[1].append(dict(final,text="完全不一样的内容"))
    assert not case_reviews(r,w)
