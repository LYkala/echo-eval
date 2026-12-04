import csv
import json
import io
import math
import time
import wave
from array import array

from echo_eval.judge import dialogue_quality as quality
from echo_eval.judge.dialogue_evidence import asr_score, caption_index, final_reply
from echo_eval.judge import dialogue_mos_gateway
from echo_eval.judge import dialogue_timing
from echo_eval.judge.dialogue_table import HEADERS


def test_empty_asr_and_unattributed_capture_have_different_denominators():
    meta = dict(language="zh", question_playback_completed=True, expected_text="你好！", asr_text=None)
    assert asr_score(meta.copy(), [])["status"] == "skipped"
    score = asr_score(dict(meta, missing_asr_kind="empty_final"), [])
    assert (score["errors"], score["reference_units"], score["accuracy"]) == (2, 2, 0)
    en = asr_score(dict(meta, language="en-US", expected_text="Hello world.", asr_text="HELLO"), [])
    assert (en["metric"], en["error_rate"]) == ("WER", .5)


def test_late_final_uses_bot_identity_and_latest_complete_parts():
    common = dict(session_id="s", generation=1, run="run", request_id="r", utterance=2)
    user = dict(common, event="ASR_FINAL", turn="u", text="问句")
    live = dict(common, event="TTS_TEXT", turn="b", text_id=3, revision="1", text="答", complete=False)
    part = dict(live, text_id=4, revision="2", complete=True, parts=2, part=1, record_seq=20)
    other = dict(part, request_id="other", text="其他请求")
    index = caption_index([[user, live], [other, part, dict(part, part=2, text="复", record_seq=21)]])
    meta = dict(asr_turn="u", tts_first_output=True, question_event_index=0)
    assert final_reply(meta, [user, live], index) == "答复"
    assert final_reply(meta, [user, live], caption_index([[other, part]])) == ""


def test_audio_rejection_does_not_repeat_or_affect_text(monkeypatch):
    calls = []
    def submit(model, kind, data, audio):
        calls.append(kind)
        if kind == "mos":
            raise quality.JudgeClientError("VL HTTP 400: audio input is not supported by this model.")
        return dict(status="scored", score=70)
    monkeypatch.setattr(quality, "request_score", submit)
    cfg = dict(model_id="model")
    assert quality.evaluate("mos", cfg, {}, {}, b"one")["status"] == "unsupported_audio"
    assert quality.evaluate("mos", cfg, {}, {}, b"two")["status"] == "unsupported_audio"
    old = quality.evaluate("text", cfg, {}, {})
    assert quality.evaluate("text", cfg, {}, old) == old
    assert calls == ["mos", "text"]


def test_native_mos_stream_accepts_only_real_audio_payload(monkeypatch):
    class Stream(io.BytesIO):
        headers = {"Content-Type": "text/event-stream"}
    def submit(request, *, timeout):
        body = json.loads(request.data)
        assert body["input"]["messages"][0]["content"][0]["audio"].startswith("data:audio/wav;base64,")
        chunks = [{"output": {"choices": [{"message": {"content": [{"text": s}]}}]}}
                  for s in ('{"score":4,', '"reason":"声音清晰"}')]
        return Stream(b"".join(b"data: "+json.dumps(c).encode()+b"\n\n" for c in chunks)+b"data: [DONE]\n")
    monkeypatch.setattr(dialogue_mos_gateway, "urlopen", submit)
    model = dict(model_id="omni", api_key="test", base_url="https://example.invalid", api_format="dashscope")
    assert quality.request_score(model, "mos", {"subtitle":"回复"}, b"fixture")["score"] == 4


def test_background_publishes_only_finished_cases_then_exits(tmp_path):
    config = tmp_path/"empty.json"
    config.write_text('{"models":{}}', encoding="utf8")
    for n in (1, 2):
        d = tmp_path/str(n)
        d.mkdir()
        (d/"timeline.json").write_text("[]", encoding="utf8")
        (d/"voice.json").write_text(json.dumps(dict(case_id=str(n), turn=1, expected_text="你好",
                    question_playback_completed=True, asr_text="你好")), encoding="utf8")
    worker = quality.BackgroundQuality(tmp_path, 2, config)
    try:
        worker.checkpoint(1)
        first = tmp_path/"quality"/"1"/"metrics.json"
        deadline = time.monotonic()+12
        while not first.exists() and worker.process.poll() is None and time.monotonic() < deadline:
            time.sleep(.05)
        assert first.is_file()
        assert not (tmp_path/"quality"/"2"/"metrics.json").exists()
    finally:
        worker.checkpoint(2, closed=True)
        worker.process.wait(timeout=12)
    summary = quality.read_json(tmp_path/"quality"/"summary.json")
    assert (worker.process.returncode, summary["state"], summary["asr"]["zh"]["scored"]) == (0,"completed",2)
    assert (tmp_path/"quality"/"turns.html").is_file()


def test_report_only_joins_rounds_without_invoking_models(tmp_path, monkeypatch):
    def unexpected(*args):
        raise AssertionError("report-only must not load a gateway or invoke a model")
    monkeypatch.setattr(quality, "configured", unexpected)
    monkeypatch.setattr(quality, "evaluate", unexpected)
    for turn in (1, 2):
        rel = f"1/turn-{turn}"
        source = tmp_path/rel
        dest = tmp_path/"quality"/rel
        source.mkdir(parents=True)
        dest.mkdir(parents=True)
        meta = dict(case_id="case<&", turn=turn, language="en", expected_text="one two",
                    question_playback_completed=True, asr_text="one" if turn == 1 else None)
        quality.write_atomic(source/"voice.json", meta)
        quality.write_atomic(source/"timeline.json", [])
        if turn == 1:
            for name in ("question.wav", "microphone.wav"):
                (source/name).write_bytes(b"bound-test-evidence")
            quality.write_atomic(source/"timing_measurement.json", dict(case_id=meta["case_id"], turn=turn,
                source="离线波形回算", sha256=dialogue_timing.evidence_digest(source),
                first_audio_ms=555, asr_first_ms=333, asr_event="ASR_FINAL"))
            quality.write_atomic(dest/"metrics.json", dict(case_id=meta["case_id"], turn=turn,
                mos=dict(status="scored", score=4), text=dict(status="scored", score=0)))
    out = tmp_path/"new-report"
    summary = quality.score_batch(tmp_path, out, None, "", "", report_only=True)
    with (out/"turns.csv").open(encoding="utf-8-sig", newline="") as stream:
        header, scored, missing = csv.reader(stream)
    assert header == list(HEADERS)
    assert scored[:-1] == ["case<&", "1", "50.00%", "50.00%", "4", "0", "555", "333"]
    assert "终稿" in scored[-1] and "WER" in scored[-1]
    assert missing[2:-1] == [""]*6 and "待评" in missing[-1]
    assert summary["text_mean"] == 0 and summary["asr_final_proxy_count"] == 1
    html = (out/"turns.html").read_text(encoding="utf8")
    assert "case&lt;&amp;" in html and html.count("<table>") == 1


def test_live_acoustic_and_asr_endpoints_share_the_correct_clocks(tmp_path):
    rate = 16000
    def write_wave(name, levels):
        raw = array("h", (int(g*(math.sin(2*math.pi*400*i/rate) + .7*math.sin(2*math.pi*1500*i/rate)))
                          for g in levels for i in range(rate//100)))
        with wave.open(str(tmp_path/name), "wb") as stream:
            stream.setparams((1, 2, rate, 0, "NONE", "not compressed"))
            stream.writeframes(raw.tobytes())
    question = [0]*10 + [400+(i*83)%850 for i in range(50)] + [0]*10
    write_wave("question.wav", question)
    write_wave("microphone.wav", [0]*50 + question + [0]*50 + [1200]*40 + [0]*10)
    wake = {"request_id":"r"}
    meta = dict(question_playback_completed=True, question_event_index=0, wake_event=wake,
                asr_turn="u", tts_first_output=True, audio_in_window=True, expected_text="我的问题",
                speech_onset_ms="100", speech_offset_ms="600", mic_start_device_bounds_ms=[995,1005])
    def event(kind, time_ms, **kwargs):
        return dict(wake, event=kind, time=f"1970-01-01 00:00:{time_ms//1000:02}.{time_ms%1000:03} +0000",
                    turn="u", **kwargs)
    events = [event("ASR_TEXT", 1010, text="前一轮迟到的日志"), event("ASR_TEXT", 1790, text="小翼管家"),
              event("ASR_FIRST_TEXT", 1900, text="我的"), event("ASR_FINAL", 2200, text="我的问题"),
              event("TTS_FIRST_OUTPUT", 2450, request_turn="u")]
    result = dialogue_timing.turn_timing(tmp_path, meta, events)
    assert (result["asr_first_ms"], result["asr_range_ms"], result["asr_event"]) == (300, [295, 305], "ASR_FIRST_TEXT")
    assert result["first_audio_ms"] == 600
    changed = dict(meta, mic_start_device_bounds_ms=None)
    assert dialogue_timing.turn_timing(tmp_path, changed, events)["asr_first_ms"] is None
