"""The only permitted new evidence is an isolated phrase before the second cycle."""
from copy import deepcopy
import pytest

from echo_eval.judge import dialogue_qa, dialogue_stop
from echo_eval.judge.dialogue_links import device_ms
from echo_eval.judge.dialogue_timing import turn_timing
from echo_eval.judge.dialogue_segment import segment_clip
from test_dialogue_acoustic import _capture
from test_dialogue_stop import trace


def setup_trace(root):
    meta, events = trace()
    timing = turn_timing(root, _capture(root, response="two"), [])
    first, second = events[3:5]
    second.update(reason="asr_final_not_observed", request_turn=None)
    stamp = device_ms(first)
    meta.update(mic_start_device_bounds_ms=[stamp-2020, stamp-1940])
    meta["attribution"]["outputs"][0].update(asr_record_seq=2, output_ms=stamp)
    return meta, timing, events


def test_anchored_local_phrase_does_not_approve_the_later_cycle(tmp_path):
    meta, timing, events = setup_trace(tmp_path)
    before = deepcopy((meta, timing, events))
    assert dialogue_stop.stop_kind(meta, events) == "session_end"
    wav, cut = segment_clip(tmp_path, meta, timing, events)
    assert cut["first_phrase"] and cut["end_ms"] == 2820 and cut["start_ms"] == 2120
    assert cut["safe_end_ms"] == 3820
    assert wav == segment_clip(tmp_path, _capture(tmp_path, response="two"), timing, [])[0]
    assert (meta, timing, events) == before
    assert dialogue_qa.reply_verdict(meta, timing)[0] == "待确认"


def test_offline_batch_reports_only_the_owned_first_phrase(tmp_path):
    import csv
    from echo_eval.judge import dialogue_quality as quality

    d = tmp_path / "1"
    d.mkdir()
    meta, _, events = setup_trace(d)
    meta = dict(_capture(d, response="two"), **meta, case_id="1", expected_text="钥匙")
    quality.write_atomic(d / "voice.json", meta)
    quality.write_atomic(d / "timeline.json", events)
    out = tmp_path / "report"
    result = quality.score_batch(tmp_path, out, None, "", "", replay_mode="offline")
    assert result["supplementary"]["multi_output"] == 1
    assert result["supplementary"]["first_phrase"] == result["segment_mos"]["eligible"] == 1
    assert not result["segment_mos"]["scored"]
    with (out / "turns.csv").open(encoding="utf-8-sig", newline="") as stream:
        row, = csv.DictReader(stream)
    assert row["多播首段可评"] == "是" and row["后续输出前上限(ms)"] == "3820"
    assert row["问答结果"] != "成功" and not row["片段 MOS（5 分制）"]


@pytest.mark.parametrize("mutate", [
    lambda m,e: e[4].update(request_turn="foreign"),
    lambda m,e: e[4].update(reason="unknown"),
    lambda m,e: e[4].update(output_epoch=15),
    lambda m,e: e[4].update(session_id="other"),
    lambda m,e: e[4].update(request_id="other"),
    lambda m,e: e[4].update(generation=9),
    lambda m,e: e[4].update(record_seq=3),
    lambda m,e: e[4].update(suppressed=True),
    lambda m,e: e[4].update(time="2026-12-25 14:37:02.910 +08:00"),
    lambda m,e: e[2].update(complete=False),
    lambda m,e: e[2].update(turn="unknown"),
    lambda m,e: e[6].update(interrupt_sequence=30),
    lambda m,e: e.pop(8),
    lambda m,e: m.update(context_reset_at=1),
    lambda m,e: m.update(planned_interruption=True),
    lambda m,e: m.update(mic_start_device_bounds_ms=[0,500]),
    lambda m,e: m.update(mic_start_device_bounds_ms=[0,20]),
    lambda m,e: m["attribution"]["outputs"][0].update(asr_record_seq=0),
    lambda m,e: m["attribution"]["outputs"][0].update(source_turn=2),
    lambda m,e: e.insert(4, dict(e[2], event="ASR_FIRST_TEXT", record_seq=4)),
    lambda m,e: e.insert(4, dict(e[3], event="TTS_FIRST_AUDIO", record_seq=4)),
])
def test_conflicts_keep_original_veto(tmp_path, mutate):
    meta, timing, events = setup_trace(tmp_path)
    mutate(meta, events)
    with pytest.raises(ValueError):
        segment_clip(tmp_path, meta, timing, events)
