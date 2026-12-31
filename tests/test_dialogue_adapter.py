"""Local capture entry point with synthetic WAVs and no real speaker or microphone."""
import hashlib
import json
import sys
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace

import pytest

from echo_eval.judge import dialogue_audio_batch, dialogue_quality
from echo_eval.runner import dialogue_adapter as adapter, dialogue_voice, pc2_local, voice_capture
from test_dialogue_acoustic import _capture


class FakeDevice:
    def __init__(self, audio):
        self.audio = audio
        self.events = []

    def wake(self, wav):
        self.events.append(("wake", wav))

    @contextmanager
    def record(self, path):
        self.events.append("open")
        try:
            yield
        finally:
            path.write_bytes(self.audio)
            self.events.append("closed")

    def play(self, wav):
        self.events.append(("play", wav))
        return True


@pytest.fixture
def sample(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("unexpected device or model access")

    monkeypatch.setattr(dialogue_voice, "connected_adb", forbidden)
    monkeypatch.setattr(dialogue_quality, "request_score", forbidden)
    monkeypatch.setattr(voice_capture, "WindowsMicrophone", forbidden)
    monkeypatch.setitem(sys.modules, "winsound", SimpleNamespace(SND_MEMORY=4, SND_NODEFAULT=2, PlaySound=forbidden))
    _capture(tmp_path, silence=2000)
    fake = FakeDevice((tmp_path / "microphone.wav").read_bytes())
    monkeypatch.setattr(adapter, "time", SimpleNamespace(sleep=lambda t: fake.events.append(t)))
    output = tmp_path / "run"
    args = ["--question", str(tmp_path / "question.wav"), "--output", str(output), "--observe", "3"]
    return fake, output, args


def manifest(output):
    row, = json.loads((output / "manifest.json").read_bytes())
    return row


def test_mixed_pair_reaches_actual_offline_scorer(sample, tmp_path):
    fake, output, args = sample
    wav = (tmp_path / "question.wav").read_bytes()
    args += ["--case-id", "demo-X", "--turn", "7", "--mixed", "--speech-onset-ms", "20",
             "--speech-offset-ms", "720", "--expected-text", "  天气怎样？  ", "--expected-answer", "晴"]
    assert adapter.main(args, adapter=fake) == 0
    assert fake.events == [("wake", None), "open", .35, ("play", wav), 3, "closed"]
    assert manifest(output) == dict(case_id="demo-X", turn=7, played=True, mixed=True, interrupted=False,
                                    capture_status="complete", reply_end="unknown",
                                    speech_onset_ms=20, speech_offset_ms=720, expected_text="天气怎样？",
                                    expected_answer="晴", mixed_sha256=hashlib.sha256(wav).hexdigest())
    folder = output / "demo-X" / "turn-7"
    assert (folder / "question.wav").read_bytes() == wav
    assert (folder / "microphone.wav").read_bytes() == fake.audio
    result = dialogue_audio_batch.score_audio_batch(output, tmp_path / "report")
    assert not result["audio_import_issues"]
    assert result["platform_health"]["captured"] == result["recording"]["measured"] == 1
    assert result["first_audio_ms_mean"] == 1080
    assert not any(result["platform_health"]["models"].values())


def test_production_cli_routes_to_windows_audio_only(sample, monkeypatch, tmp_path):
    fake, output, args = sample
    question = (tmp_path / "question.wav").read_bytes()
    wake = tmp_path / "wake.wav"
    wake.write_bytes(fake.audio)
    monkeypatch.setattr(adapter, "sys", SimpleNamespace(platform="win32", stderr=sys.stderr))
    monkeypatch.setattr(pc2_local, "voice_serial_lock", lambda _: nullcontext())
    monkeypatch.setattr(voice_capture, "WindowsMicrophone", fake.record)
    monkeypatch.setitem(sys.modules, "winsound", SimpleNamespace(SND_MEMORY=4, SND_NODEFAULT=2,
                       PlaySound=lambda data, flags: fake.events.append((flags, data))))
    monkeypatch.setattr(sys, "argv", ["dialogue_voice", "capture-audio", *args, "--wake", str(wake)])
    assert dialogue_voice.main() == 0
    assert fake.events == [(6, fake.audio), 1, "open", .35, (6, question), 3, "closed"]
    assert manifest(output) == dict(case_id="demo", turn=1, played=True, mixed=False, interrupted=False,
                                    capture_status="complete", reply_end="unknown")
    previous = list(fake.events)
    assert dialogue_voice.main() == 2
    assert fake.events == previous


def test_s50_remains_default(monkeypatch, tmp_path):
    monkeypatch.delenv("ECHO_EVAL_LOCAL_VOICE_KIT", raising=False)
    monkeypatch.setattr(sys, "argv", ["dialogue_voice", "--excel", "cases.xlsx", "--serial", "fake",
                                     "--output", str(tmp_path), "--quality-model-config", "model.yaml"])
    monkeypatch.setattr(pc2_local, "voice_serial_lock", lambda _: nullcontext())
    monkeypatch.setattr(dialogue_voice, "run", lambda args: args.serial)
    assert dialogue_voice.main() == "fake"


@pytest.mark.parametrize("failure", ["wake", "question", "unconfirmed", "wait", "short", "truncated", "broken"])
def test_interruption_never_confirms_the_unfinished_window(sample, failure):
    fake, output, args = sample

    def interrupt(*args):
        raise KeyboardInterrupt

    if failure == "wake":
        fake.wake = interrupt
    elif failure == "question":
        fake.play = interrupt
    elif failure == "unconfirmed":
        fake.play = lambda _: None
    elif failure == "wait":
        adapter.time.sleep = lambda seconds: interrupt() if seconds == 3 else None
    elif failure == "short":
        fake.audio = (output.parent / "question.wav").read_bytes()
    elif failure == "truncated":
        fake.audio = fake.audio[:50]
    else:
        fake.audio = b"broken"
    assert adapter.main(args, adapter=fake) == (130 if failure in ("wake", "question", "wait") else 2)
    row = manifest(output)
    assert row["interrupted"] is True
    assert row["capture_status"] == "failed" and row["reply_end"] == "unknown"
    assert row["played"] == (failure in ("wait", "short", "truncated", "broken"))
    if failure != "wake":
        assert fake.events[-1] == "closed"


@pytest.mark.parametrize("invalid", [
    ["--case-id", "../escape"], ["--case-id", "LPT1"], ["--case-id", "a&b"], ["--turn", "0"],
    ["--observe", "nan"], ["--wake-delay", "inf"], ["--mixed"], ["--speech-onset-ms", "0"],
    ["--max-observe","2.9"], ["--max-observe","181"], ["--max-observe","nan"],
    ["--speech-onset-ms", "10", "--speech-offset-ms", "1001"], ["--expected-text", "  "],
    ["--expected-text", "a\0b"], ["--expected-text", "a" * 4097], ["--expected-answer", "test"],
])
def test_validation_precedes_hardware(sample, invalid):
    fake, output, args = sample
    assert adapter.main(args + invalid, adapter=fake) == 2
    assert not output.exists() and not fake.events


def test_unsupported_meter_preserves_fixed_capture(sample, capsys):
    fake, output, args = sample
    assert adapter.main(args + ["--max-observe", "6"], adapter=fake) == 0
    assert fake.events[-2:] == [3, "closed"]
    assert "回退" in capsys.readouterr().err
    info = json.loads((output / "demo/turn-1/capture.json").read_bytes())
    assert info["stop_reason"] == "fixed_fallback"
    assert info["observed_ms"] == 3000 and info["reply_end"] == "unknown"


def test_no_external_programs_or_corrupt_prompts(sample, tmp_path):
    fake, output, args = sample
    with pytest.raises(SystemExit):
        adapter.main(args + ["--player", "shell"], adapter=fake)
    (tmp_path / "question.wav").write_bytes(b"bad input")
    assert adapter.main(args, adapter=fake) == 2
    assert not output.exists() and not fake.events


def test_recording_error_releases_input_without_publishing_a_complete_turn(sample):
    fake, output, args = sample

    @contextmanager
    def failing_record(path):
        with fake.record(path):
            yield
        raise OSError("default input disconnected")

    device = SimpleNamespace(wake=fake.wake, play=fake.play, record=failing_record)
    assert adapter.main(args, adapter=device) == 2
    assert fake.events[-1] == "closed"
    assert manifest(output)["played"] and manifest(output)["interrupted"]
