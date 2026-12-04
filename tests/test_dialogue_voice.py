import csv
import json
import struct
import wave
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from echo_eval.cases.dialogue_cases import DialogueCase, DialogueRound
from echo_eval.cases.voice_assets import validate_assets
from echo_eval.runner import dialogue_voice
from echo_eval.runner.dialogue_voice import evidence, wake_latency
from echo_eval.runner.voice_capture import timing_event
from echo_eval.runner.voice_state import WakeMonitor


def test_window_transcript_keeps_order_and_separates_reply_from_full_question(tmp_path):
    wake = {"request_id": "new", "run": "run", "generation": 5}
    def final(turn, text, **kw):
        return dict({"event": "ASR_FINAL", **wake, "turn": turn, "text": text}, **kw)

    first = final("a", "前半", text_id=1, parts=2, part=1)
    tail = final("c", "最后一句")
    suffix = dict(wake, event="TTS_FIRST_OUTPUT", request_turn="c")
    rows = [final("old", "之前的对话", request_id="old"),
            final("wake", "小翼管家"), dict(first, text="句", part=2), first,
            final("b", "还有。"), final("b2", "还有。"), dict(tail, event="ASR_TEXT"), tail, suffix]
    result = evidence(rows[1:], "参考问句", wake, True)
    result.update(wake_event=wake, outcome="reply_output_logged")
    dialogue_voice.record_window_asr(result, rows, 1, "参考问句")
    texts = [s["text"] for s in result["asr_segments"]]
    assert texts == ["之前的对话", "小翼管家", "前半句", "还有。", "还有。", "最后一句"]
    assert result["asr_segments"][0]["before_question"] and result["asr_segments"][0]["scope"] == "其他请求"
    assert result["reply_asr_text"] == "最后一句" and result["tts_first_output"]
    assert result["asr_text"] == "前半句还有。还有。最后一句"
    assert result["sentence_match"] is False and "分段识别失败" in result["wer_note"]
    case = DialogueCase("case", [DialogueRound(1, "参考问句", 2, {})])
    dialogue_voice.write_results_csv(tmp_path, [case], [result], "")
    with (tmp_path / "batch_results.csv").open(encoding="utf-8-sig", newline="") as f:
        row, = csv.DictReader(f)
    assert row["ASR原文"] == row["整句评分文本"] == result["asr_text"]
    assert row["回复关联ASR"] == "最后一句" and "分段识别失败" in row["说明"]
    assert row["整句匹配"] == "否"

    rows = [rows[0], rows[1], final("x", "旧会话", request_id="old"), tail, suffix]
    result = dict(evidence(rows[1:], "最后一句", wake, True), wake_event=wake)
    dialogue_voice.record_window_asr(result, rows, 1, "最后一句")
    assert result["asr_text"] == result["reply_asr_text"] == "最后一句" and result["sentence_match"]
    assert result["asr_segments"][2]["scope"] == "其他请求"
    closed = {}
    dialogue_voice.record_window_asr(closed, rows, None, "参考问句")
    assert closed["asr_text"] is None and all(s["before_question"] for s in closed["asr_segments"])


def test_score_segments_in_device_order_with_latest_revision(tmp_path):
    from echo_eval.runner.voice_followup import write_turns

    wake = {"request_id": "r"}
    def final(seq, turn, revision, text):
        return dict(wake, event="ASR_FINAL", session_id="s", turn=turn, revision=revision, record_seq=seq, text=text)
    events = [final(3, "b", 0, "there."), final(2, "a", 1, "Hi"), final(1, "a", 0, "Hey")]
    case = DialogueCase("case", [DialogueRound(1, "Hi there.", 1, {})])
    result = dict(wake_event=wake, note="已有说明")
    dialogue_voice.record_window_asr(result, events, 0, "Hi there.", "en-US")
    assert result["asr_text"] == "Hi there." and result["sentence_match"]
    write_turns(tmp_path, [case], [result])
    with (tmp_path / "turn_results.csv").open(encoding="utf-8-sig", newline="") as f:
        row, = csv.DictReader(f)
    assert row["ASR原文"] == "Hi there." and row["说明"] == "已有说明；分段识别失败：已按顺序拼接 2 段 ASR 终稿"
    result = dict(wake_event=wake)
    dialogue_voice.record_window_asr(result, [*events, dict(events[0], session_id="other")], 0, "Hi there.")
    assert result["asr_text"] is None and "待复核" in result["wer_note"]


def test_wake_service_requires_foreground_and_live_owner(monkeypatch):
    pkg, component = dialogue_voice.ASSISTANT_PACKAGE, dialogue_voice.WAKE_SERVICE
    record = (f" * ServiceRecord{{a1 u0 {component}}}\n"
              f"   app=ProcessRecord{{ab 12345:{pkg}/u0a51}}\n   isForeground=true")
    adb = Mock()
    adb.shell.return_value = SimpleNamespace(returncode=0, stdout="12345\n", stderr="")
    commands = []
    def dump(client, command, timeout):
        commands.append(command)
        return record
    monkeypatch.setattr(dialogue_voice, "shell_bytes", dump)
    assert dialogue_voice.ensure_wake_service(adb)["already_running"]
    assert commands == ["dumpsys activity services " + component]
    adb.shell.assert_called_once_with("pidof " + pkg, check=False, timeout=5)
    adb.shell.return_value.stdout = "999"
    assert dialogue_voice.wake_service_pid(adb) is None
    adb.shell.return_value.stdout = "12345"
    for invalid in (record.replace("u0 ", "u10 "), record.replace("isForeground=true", "isForeground=false"),
                    record.replace("app=ProcessRecord", "app=null #"), record.replace("* ServiceRecord", "* Pending ServiceRecord")):
        monkeypatch.setattr(dialogue_voice, "shell_bytes", lambda *a, **k: invalid)
        assert dialogue_voice.wake_service_pid(adb) is None


def test_wake_service_starts_then_waits_for_pid(monkeypatch):
    adb = Mock()
    adb.shell.return_value = SimpleNamespace(returncode=0, stdout="Starting service: Intent", stderr="")
    monkeypatch.setattr(dialogue_voice, "wake_service_pid", Mock(side_effect=[None, None, 12345]))
    monkeypatch.setattr(dialogue_voice.time, "sleep", lambda _: None)
    assert dialogue_voice.ensure_wake_service(adb) == dict(component=dialogue_voice.WAKE_SERVICE, pid=12345, already_running=False)
    adb.shell.assert_called_once_with("am start-foreground-service --user 0 -n " + dialogue_voice.WAKE_SERVICE, check=False, timeout=10)
    monkeypatch.setattr(dialogue_voice, "wake_service_pid", lambda _: None)
    with pytest.raises(dialogue_voice.AdbError, match="未就绪"):
        dialogue_voice.ensure_wake_service(adb, timeout=0)
    adb.shell.return_value.stderr = "Error: Not found; no service started."
    with pytest.raises(dialogue_voice.AdbError, match="Not found"):
        dialogue_voice.ensure_wake_service(adb, timeout=0)


def test_parse_structure_and_unique_wake():
    raw = 'LogService: AISF_VOICE_TIMING: {"event":"WAKE_ACCEPTED","time_ns":3000000,"wake_sequence":2}'
    wake = timing_event(raw)
    start = dict(event="WAKE_DETECTED", time_ns=1000000, wake_sequence=2)
    assert wake_latency([start, start, dict(start, wake_sequence=3)], wake) == 2.0
    assert timing_event("AISF other: {}") is None


def test_match_device_reply_to_body_not_wake_or_other_session():
    final = dict(event="ASR_FINAL", session_id="s", utterance=145, turn="u2", text="你好！")
    output = dict(event="TTS_FIRST_OUTPUT", session_id="s", utterance=145, request_turn="u2")
    reply = dict(event="TTS_TEXT", session_id="s", utterance=145, complete=True, text="欢迎")
    result = evidence([final, output, reply], "你好")
    assert result["sentence_match"] and result["tts_first_output"] and result["reply_text"] == "欢迎"
    assert not evidence([final, dict(output, session_id="other")], "你好")["tts_first_output"]
    assert evidence([final, dict(final, utterance=144)], "你好")["asr_text"] is None


def test_wake_empty_and_body_finals_with_different_turns():
    base = dict(event="ASR_FINAL", request_id="r", session_id="s", utterance=2)
    body = dict(base, turn="body", utterance=3, text="我下中午去上海")
    output = dict(event="TTS_FIRST_OUTPUT", request_id="r", session_id="s", utterance=3, request_turn="body")
    rows = [dict(base, turn="a", text=""), dict(base, turn="b", text="小艺管家。"), body, output]
    actual = evidence(rows, "我下周五去上海", {"request_id": "r"})
    assert actual["asr_turn"] == "body" and actual["tts_first_output"] and not actual["sentence_match"]
    assert not evidence([body, dict(output, request_turn="wrong")], "问句")["tts_first_output"]
    wrong = dict(body, request_id="other", turn="other")
    assert evidence([wrong, dict(output, request_id="other")], "问句", {"request_id": "r"})["asr_text"] is None
    other = dict(body, turn="other", text="另一问")
    assert evidence([body, other, output, dict(output, request_turn="other")], "问句")["asr_text"] is None


def test_player_snapshot_separates_wake_and_reply_and_recovers_short_playback():
    dump = """  players:
  AudioPlaybackConfiguration piid:7 u/pid:10051/50 state:started attr: usage=USAGE_MEDIA content=CONTENT_TYPE_SPEECH flags=0
  AudioPlaybackConfiguration piid:8 u/pid:10051/50 state:paused attr: usage=USAGE_ASSISTANT content=CONTENT_TYPE_SPEECH flags=0
  AudioPlaybackConfiguration piid:9 u/pid:10052/66 state:started attr: usage=USAGE_ASSISTANT content=CONTENT_TYPE_SPEECH flags=0
12-02 21:59:02:120 new player piid:10 uid/pid:10051/50 type:android.media.AudioTrack attr: usage=USAGE_ASSISTANT content=CONTENT_TYPE_SPEECH flags=0
12-02 21:59:02:472 player piid:10 state:started DeviceId:0
12-02 21:59:03:373 releasing player piid:10"""
    players = dialogue_voice.assistant_players(dump, 50)
    assert set(players) == {8, 10} and players[8] == ("paused", None)
    assert players[10][0] == "released" and "21:59:02:472" in players[10][1]
    assert dialogue_voice.assistant_players("Permission denied", 50) is None


@pytest.mark.parametrize("scenario, ending", [("long", "player_finished"), ("stale", "playback_timeout"),
                                                ("missing_dump", "playback_timeout"), ("missing_output", "first_output_timeout"),
                                                ("unmatched_player", "unmatched_active_player")])
def test_recording_waits_through_playback_and_short_pauses(monkeypatch, scenario, ending):
    clock = [0.0]
    monkeypatch.setattr(dialogue_voice.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(dialogue_voice.time, "sleep", lambda n: clock.__setitem__(0, clock[0] + n))
    final = dict(event="ASR_FINAL", session_id="s", utterance=3, turn="body", text="上海")
    output = dict(event="TTS_FIRST_OUTPUT", session_id="s", utterance=3, request_turn="body")
    class Stream:
        def check_live(self):
            pass
        @property
        def items(self):
            if scenario in ("missing_output", "unmatched_player") or clock[0] < 22:
                return [final]
            return [final, output]
    baseline = {119: ("paused", "old")}
    def players(adb, pid):
        if scenario == "missing_dump":
            return None
        if scenario in ("stale", "missing_output"):
            return baseline
        state = "stopped" if clock[0] >= 117 else "paused" if 45 <= clock[0] <= 47 else "started"
        return {119: (state, "new")}
    monkeypatch.setattr(dialogue_voice, "read_players", players)
    reason, _ = dialogue_voice.wait_for_reply(Stream(), 0, "上海", {}, None, 50, baseline, 35, 180, lambda _: None)
    assert reason == ending
    if scenario == "long":
        assert clock[0] == 117
    elif scenario in ("missing_output", "unmatched_player"):
        assert clock[0] == 35
    else:
        assert clock[0] == 202


@pytest.mark.parametrize("voiced, complete, reason", [
    (True, True, "reply_silence_timeout"), (False, True, "no_audible_reply_timeout"),
    (True, False, "reply_silence_timeout"),
])
def test_acoustic_tail_and_silence_timeouts(monkeypatch, voiced, complete, reason):
    from echo_eval.runner.pcm_microphone import ReplyLevels
    clock = [0.0]
    meter = ReplyLevels()
    monkeypatch.setattr(dialogue_voice.time, "monotonic", lambda: clock[0])
    def advance(seconds):
        for _ in range(round(seconds * 10)):
            clock[0] = round(clock[0] + 0.1, 1)
            # A mid-reply pause followed by softer speech must restart the quiet timer.
            active = voiced and (clock[0] < 2 or 6 <= clock[0] <= 7)
            pcm = struct.pack("<hh", 400, -400) if active else bytes(4)
            meter.add(pcm * 800, 16000)
    monkeypatch.setattr(dialogue_voice.time, "sleep", advance)
    monkeypatch.setattr(dialogue_voice, "read_players", lambda *_: {1: ("started", "now")})
    stem = dict(session_id="s", utterance=2)
    rows = [dict(stem, event="ASR_FINAL", text="上海", turn="q"),
            dict(stem, event="TTS_FIRST_OUTPUT", request_turn="q"),
            dict(stem, event="TTS_TEXT", complete=complete, text="有车", turn="answer")]
    stream = SimpleNamespace(items=rows, check_live=lambda: None)
    end, _ = dialogue_voice.wait_for_reply(stream, 0, "上海", {}, None, 99, {}, 35, 30, lambda _: None, meter)
    assert end == reason
    expected = {"no_audible_reply_timeout": 20, "reply_silence_timeout": 15}
    assert expected[end] <= clock[0] <= expected[end] + 1
    result = dict(outcome="playback_end_unconfirmed", recording_end_reason=end, note="静音超时")
    assert dialogue_voice.stop_reason(result, monitors_readiness=True) == ""
    assert dialogue_voice.stop_reason(result) == "静音超时"


def test_streamed_pcm_writer_keeps_final_partial_buffer(tmp_path, monkeypatch):
    import ctypes
    from echo_eval.runner import pcm_microphone as pcm
    saved = []
    class WinMM:
        def waveInOpen(self, handle, *unused):
            handle._obj.value = 99
            return 0
        def waveInAddBuffer(self, handle, header, size):
            saved.append(header._obj)
            return 0
        def waveInReset(self, handle):
            first = saved[0]
            ctypes.memmove(first.data, b"\x12\x01" * 80, 160)
            first.recorded, first.flags = 160, 1
            return 0
        def __getattr__(self, name):
            return lambda *args: 0
    monkeypatch.setattr(ctypes, "WinDLL", lambda name: WinMM(), raising=False)
    with pcm.PcmMicrophone(tmp_path / "mic.wav") as mic:
        assert mic.rate == 16000
    with wave.open(str(tmp_path / "mic.wav"), "rb") as w:
        assert w.getnframes() == 80 and w.readframes(80) == b"\x12\x01" * 80


def test_audio_import_rejects_missing_truncated_and_out_of_folder(tmp_path):
    row = DialogueRound(1, "你好", 2, {"audio_path": "question.wav"})
    cases = [DialogueCase("A", [row])]
    with pytest.raises(ValueError, match="A 第 2 行"):
        validate_assets(cases, tmp_path)
    path = tmp_path / "question.wav"
    with wave.open(str(path), "wb") as out:
        out.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        out.writeframes(bytes(64))
    assert validate_assets(cases, tmp_path) == {path}
    path.write_bytes(path.read_bytes()[:-8])
    with pytest.raises(ValueError, match="不完整"):
        validate_assets(cases, tmp_path)
    row.metadata["audio_path"] = "../question.wav"
    with pytest.raises(ValueError, match="文件名"):
        validate_assets(cases, tmp_path)


def test_batch_wake_marker_and_request_isolate_cases(tmp_path):
    from echo_eval.runner.voice_capture import TimingStream, wake_identity
    stream = TimingStream(None, tmp_path)
    stream.process = Mock()
    stream.process.poll.return_value = None
    prior = dict(event="WAKE_ACCEPTED", request_id="old", run="app", generation=1)
    wake = dict(prior, request_id="fresh", generation=2)
    seen = {wake_identity(prior)}
    stream.items = [wake, prior]
    assert stream.wait_wake(1, 0, seen) is None
    stream.items.append(wake)
    assert stream.wait_wake(1, 0, seen) == wake
    final = dict(event="ASR_FINAL", request_id="fresh", session_id="s", utterance=1,
                 turn="q", text="小艺管家，上海。")
    output = dict(final, event="TTS_FIRST_OUTPUT", request_turn="q")
    old = [dict(final, request_id="old"), dict(output, request_id="old")]
    unknown = [dict(final, request_id=None), dict(output, request_id=None)]
    assert not evidence(old, "上海", wake, True)["audio_in_window"]
    unlinked = evidence(old + unknown, "上海", wake, True)
    assert unlinked["asr_text"] is None and unlinked["audio_in_window"]
    result = evidence(old + unknown + [final, output], "上海", wake, True)
    assert result["asr_text"] == final["text"] and not result["sentence_match"]
    assert result["tts_first_output"] and result["suspected_wake_prefix"]
    assert not evidence([final, output], final["text"], wake, True)["suspected_wake_prefix"]
    by_generation = dict(final, request_id=None, run="app", generation=2)
    assert evidence([by_generation], "上海", wake, True)["asr_text"] == final["text"]


def test_wake_transcript_diagnostics_preserve_scored_text():
    base = dict(event="ASR_FINAL", session_id="s", utterance=1, turn="q")
    output = dict(base, event="TTS_FIRST_OUTPUT", request_turn="q")
    extra = dict(base, text="小伊果家。", turn="wake")
    for text, prefix, suspected in [("小鸡，我到家。周末在家看电影", "小鸡，我到家。", True),
                                   ("另外，周末在家看电影", "另外，", None),
                                   ("小艺管家，周末在家看电影", "小艺管家，", True),
                                   ("周末在家看电影", "", False)]:
        result = evidence([extra, dict(base, text=text), output], "周末在家看电影")
        assert result["asr_extra_prefix"] == prefix and result["suspected_wake_prefix"] is suspected
        assert result["confirmed_wake_mistranscription"] == (prefix == "小鸡，我到家。")
        assert result["asr_text"] == text and result["sentence_match"] == (not prefix)
        assert result["other_asr_texts"] == ["小伊果家。"] and result["tts_first_output"]
    assert "文本为空" in evidence([dict(base, text="")], "去上海")["note"]
    assert "未见" in evidence([], "去上海")["note"]
    assert evidence([dict(base, text="小鸡，我到家。")], "去上海")["asr_text"] is None
    assert evidence([dict(base, text="小鸡，我到家。")], "小鸡，我到家。")["sentence_match"]


def test_missing_body_distinguishes_usable_capture_from_incomplete_evidence():
    wake = {"request_id": "r"}
    final = dict(event="ASR_FINAL", request_id="r", text="", complete=True)
    def kind(events):
        return evidence(events, "推荐电影", wake, True).get("missing_asr_kind")
    assert kind([]) == "no_final"
    assert kind([final]) == "empty_final"
    assert kind([dict(final, text="小艺，管家。")]) == "wake_only"
    for rows in ([dict(final, request_id=None)], [dict(final, complete=False)],
                 [dict(final, part=1, parts=2)], [dict(final, suppressed=True)],
                 [dict(final, event="ASR_FIRST_TEXT", text="推荐"), final],
                 [dict(final, text="电影一"), dict(final, text="电影二", turn="two")],
                 [dict(final, text="推荐电影")]):
        assert kind(rows) is None


@pytest.mark.parametrize("third, expected_count", [
    ({"outcome": "reply_output_logged", "recording_end_reason": "microphone_silence"}, 5),
    ({"outcome": "playback_end_unconfirmed", "recording_end_reason": "playback_timeout"}, 3),
    ({"outcome": "reply_unconfirmed", "audio_in_window": True}, 3),
    ({"outcome": "capture_error", "error": "ADB disconnected"}, 3),
    ({"outcome": "asr_body_missing", "missing_asr_kind": "empty_final"}, 5),
    ({"outcome": "asr_body_missing", "missing_asr_kind": "no_final"}, 5),
    ({"outcome": "asr_body_missing", "missing_asr_kind": "wake_only", "audio_in_window": True,
      "after_missing_asr": {"status": "已就绪"}}, 5),
    ({"outcome": "asr_body_missing", "audio_in_window": True, "recording_end_reason": "unmatched_active_player",
      "after_missing_asr": {"status": "未见完整就绪信号"}}, 3),
    ({"outcome": "reply_output_logged", "fixture_ready": False}, 3),
    ({"outcome": "reply_output_logged", "fixture_change_at_play": True}, 3),
])
def test_serial_batch_reports_attempts_and_remaining(tmp_path, monkeypatch, third, expected_count):
    data = tmp_path / "five.csv"
    with data.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["id", "turn", "audio_path", "expected_text"])
        writer.writerows([(str(i), 1, "q.wav", f"问句{i}") for i in range(1, 6)])
    with wave.open(str(tmp_path / "q.wav"), "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", ""))
        wav.writeframes(bytes(320))
    args = SimpleNamespace(excel=data, case_id=None, output=tmp_path / "results", audio_dir=None)
    called = []
    class TestMonitor(WakeMonitor):
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def check_live(self):
            pass
        def mark(self):
            return len(self.items)
        def wait_ready(self, start, wake, timeout):
            waits.append(wake)
            proof = super().wait_ready(start, wake, 0)
            if len(called) == 3 and third.get("fixture_change_at_play"):
                self.items.append(dict(event="wake_attempt", device_pid=51, attempt=99))
            return proof
    waits = []
    mon = TestMonitor(None, tmp_path)
    monkeypatch.setattr(dialogue_voice, "connected_adb", lambda opts: None)
    monkeypatch.setattr(dialogue_voice, "WakeMonitor", lambda *args: mon)
    def capture(opts, case, index, directory, seen, strict, before_wake, *, wait_after_missing_asr):
        assert strict and index == len(called)+1 and case.case_id == directory.name == str(index)
        assert not wait_after_missing_asr
        try:
            before_wake()
        except dialogue_voice.WakeBoundaryError as exc:
            return dict(outcome="boundary_unconfirmed", error=str(exc))
        called.append(case.case_id)
        directory.mkdir()
        if index == 1:
            return dict(outcome="wake_unconfirmed", wake_accepted=False, recording_end_reason="wake_timeout")
        wake = dict(event="WAKE_ACCEPTED", device_pid=51, request_id=case.case_id)
        mon.items.extend([dict(event="wake_attempt", device_pid=51, attempt=index), wake])
        ready = third.get("after_missing_asr", {}).get("status", "已就绪") == "已就绪" and third.get("fixture_ready", True)
        if index != 3 or ready:
            mon.items.extend([dict(event="round_finished", device_pid=51, attempt=index, log_time="0"),
                              dict(event="listen_ready", device_pid=51, log_time="1"),
                              dict(event="service_state", state="LISTENING", device_pid=51, log_time="2")])
        if index == 2:
            return dict(outcome="reply_unconfirmed", wake_accepted=True, wake_event=wake, note="窗口内未见正文 ASR_FINAL")
        if index == 3:
            return dict(third, wake_event=wake)
        return dict(outcome="reply_output_logged", wake_accepted=True, wake_event=wake, tts_first_output=True, wer=0.25,
                    sentence_match=False, suspected_wake_prefix=True, asr_text="小艺管家，电影。")
    monkeypatch.setattr(dialogue_voice, "capture_case", capture)
    assert dialogue_voice.run(args) == 1
    batch, = args.output.glob("voice-*")
    report = json.loads((batch / "summary.json").read_text(encoding="utf-8"))
    assert called == [str(i) for i in range(1, expected_count+1)]
    assert report["executed"] == expected_count and report["total"] == 5
    assert report["failed"] == 2 + (third["outcome"] != "reply_output_logged")
    assert report["asr_body_missing"] == int(third["outcome"] == "asr_body_missing")
    assert report["remaining_case_ids"] == [str(i) for i in range(expected_count+1, 6)]
    assert report["results"][0]["wake_handover"]["status"] == "未观察到新会话"
    assert report["results"][1]["wake_handover"]["status"] == "已就绪"
    if expected_count == 5:
        assert len(waits) == 4 and report["results"][-1]["wake_handover"] is None
    if third.get("fixture_ready") is False or third.get("fixture_change_at_play"):
        assert report["results"][2]["passed"] and report["results"][2]["wake_handover"]["status"] != "已就绪"
    with (batch / "batch_results.csv").open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 5 and rows[0]["唤醒成功"] == "否" and rows[1]["WER"] == ""
    if expected_count == 5:
        assert rows[4]["WER"] == "25.00%" and rows[4]["疑似带入唤醒词"] == "是"
        if third["outcome"] == "asr_body_missing":
            assert rows[2]["执行状态"] == "失败" and rows[2]["结果类型"] == "asr_body_missing" and rows[2]["WER"] == ""
    else:
        assert rows[3]["执行状态"] == rows[4]["执行状态"] == "未执行"
        assert rows[3]["证据目录"] == "" and not (batch / "4").exists()


def test_restarted_service_requires_fresh_listening_and_no_later_session():
    pid = 51
    def state(value):
        return dict(event="service_state", device_pid=pid, state=value, log_time=value)
    sequence = [state("STOPPING"), state("STOPPED"), state("STARTING"),
                dict(event="listen_ready", device_pid=pid, log_time="ready"), state("LISTENING")]
    assert dialogue_voice.restart_proof(sequence, pid)["status"] == "已就绪"
    for partial in (sequence[2:], sequence[:-1], [*sequence, state("ROUND")],
                    [*sequence, dict(event="WAKE_DETECTED", device_pid=pid)], [*sequence, state("STOPPING")]):
        assert dialogue_voice.restart_proof(partial, pid)["status"] != "已就绪"


@pytest.mark.parametrize("outcome, listening, ok", [("CLOSED", "true", True), ("FAILED", "true", False),
                                                   ("CLOSED", "false", False), ("NO_ACTIVE_SESSION", "true", True),
                                                   ("NO_ACTIVE_SESSION", "false", False)])
def test_close_receipt(outcome, listening, ok):
    calls = []
    def shell(cmd, **kwargs):
        calls.append(cmd)
        fields = dict(command="close", outcome=outcome, listening=listening, stopSuccess="true",
                      remoteClosed="true", pid="51", activeMedia="false", connected="false")
        output = "\n".join("INSTRUMENTATION_RESULT: " + k + "=" + v for k, v in fields.items())
        return SimpleNamespace(stdout=output + "\nINSTRUMENTATION_CODE: -1", stderr="", returncode=0)
    adb = SimpleNamespace(shell=shell)
    wake = dict(event="WAKE_ACCEPTED", request_id="w")
    receipt = dialogue_voice.close_session(adb, 51, [], wake)
    assert receipt["ok"] is ok and "-e expectedPid 51" in calls[0]
    assert dialogue_voice.close_session(adb, 51, [dict(event="round_finished", device_pid=51)], wake)["ok"]
    assert not dialogue_voice.close_session(adb, 51, [dict(wake, request_id="another")], wake)["ok"]
    assert len(calls) == 1
    result = dict(outcome="reply_output_logged", session_close=receipt)
    assert bool(dialogue_voice.stop_reason(result, monitors_readiness=True)) == (not ok)
