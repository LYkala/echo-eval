"""Microphone-only checks, using synthetic PCM with known positions."""
from array import array
import csv
import json
import random
import wave

import pytest

from echo_eval.judge import dialogue_waveform as waveform
from echo_eval.judge.dialogue_quality import publish
from echo_eval.judge.dialogue_evidence import asr_score, scored_clip


def write_wav(path, samples):
    with wave.open(str(path), "wb") as out:
        out.setparams((1, 2, 16000, 0, "NONE", ""))
        out.writeframes(array("h", samples).tobytes())


def test_prompt_alignment_rejects_ambiguous_peaks_and_inconsistent_clocks(tmp_path):
    rng = random.Random(92)
    ref = [rng.randint(-1200,1200) for _ in range(6400)]
    meta = dict(speech_onset_ms="10", speech_offset_ms="390", question_device_start_ms=1220,
                mic_start_device_bounds_ms=[980,1020])
    write_wav(tmp_path/"question.wav", ref)
    track = [0]*3200 + ref + [0]*9600
    write_wav(tmp_path/"microphone.wav", track)
    mark = waveform.locate(tmp_path, meta)
    assert mark["question_onset_ms"] == 210 and mark["question_tail_ms"] == 590
    for change in (dict(mic_start_device_bounds_ms=[980,1500]), dict(speech_offset_ms=550),
                   dict(question_device_start_ms=4100), dict(speech_onset_ms="nan")):
        with pytest.raises(ValueError):
            waveform.locate(tmp_path, dict(meta, **change))
    write_wav(tmp_path/"microphone.wav", [0]*3200 + ref + ref)
    with pytest.raises(ValueError, match="多处匹配"):
        waveform.locate(tmp_path, meta)
    write_wav(tmp_path/"microphone.wav", [0]*3200 + ref[:3200] + [0]*2000 + ref[3200:])
    with pytest.raises(ValueError):
        waveform.locate(tmp_path, meta)


def test_candidate_export_does_not_change_formal_averages(tmp_path):
    meta = dict(question_playback_completed=True, language="zh", expected_text="问题", asr_text="问题")
    candidate = dict(asr_first_ms=200, asr_tail_ms=40, first_audio_ms=1350)
    barge = dict(overlap=True, outcome="uncertain", reason="播报切换", stop_pair_verified=True,
                 request_ms=330, stop_ms=350, flush_ms=20)
    record = dict(case_id="5", turn=2, question="问题", asr=asr_score(meta, []),
                  text=dict(status="skipped"), mos=dict(status="skipped"),
                  timing=dict(waveform_review=candidate), played=True, barge=barge)
    publish(tmp_path, [record], 1, "completed")
    summary = json.loads((tmp_path/"summary.json").read_text("utf8"))
    assert summary["first_audio_ms_count"] == summary["asr_first_ms_count"] == 0
    assert summary["waveform_candidates"]["asr_tail_ms"] == 1
    with (tmp_path/"turns.csv").open(encoding="utf-8-sig") as stream:
        row = next(csv.DictReader(stream))
    assert row["波形候选 ASR 首字(ms)"] == "200" and not row["ASR 首字时延（ms）"]
    assert row["开口至端侧确认(ms)"] == "350" and row["端侧打断结果"] == "uncertain"
    assert "停播事件配对 1 次" in (tmp_path/"turns.html").read_text("utf8")


def test_mos_needs_corroborated_end_and_no_interruption(tmp_path, monkeypatch):
    from echo_eval.judge import dialogue_evidence
    def unavailable(*args):
        raise ValueError("无包络定位")
    monkeypatch.setattr(dialogue_evidence, "reply_clip", unavailable)
    write_wav(tmp_path/"microphone.wav", [0]*3200 + [300]*8000 + [0]*16000)
    meta = dict(match_status="matched", tts_first_output=True, playback_end_confirmed=True)
    review = dict(acoustic_onset_ms=200, linked_clip_end_ms=700)
    timing = dict(waveform_review=review)
    assert "波形复核" in scored_clip(tmp_path,meta,timing)[1]["end_basis"]
    for change in (dict(playback_end_confirmed=False), dict(planned_interruption=2), dict(reply_interrupted=True)):
        with pytest.raises(ValueError):
            scored_clip(tmp_path, dict(meta, **change), timing)
    with pytest.raises(ValueError):
        scored_clip(tmp_path, meta, dict(waveform_review=dict(acoustic_onset_ms=200)))
