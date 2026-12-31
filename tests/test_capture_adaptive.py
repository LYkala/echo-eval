"""Exercise the default capture policy on a synthetic 100 ms PCM stream."""
from array import array
from contextlib import contextmanager
import json
import wave

import pytest

from echo_eval.runner import dialogue_adapter as adapter, pcm_microphone


def _wav(path, pcm):
    with wave.open(str(path), "wb") as stream:
        stream.setparams((1, 2, 16000, 0, "NONE", ""))
        stream.writeframes(pcm)


def _tone(size, volume):
    return (array("h", (volume, -volume)) * (size // 2)).tobytes()


class Card:
    """Advance the clock and feed the same bytes to both input and meter."""

    def __init__(self):
        self.now = 0.
        self.levels = pcm_microphone.ReplyLevels()
        self.baseline = lambda t: 12
        self.reply = lambda t: 12
        self.source = self.baseline
        self.recording = bytearray()
        self.reply_start = None

    def wake(self, wav):
        assert wav is None

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        end = self.now + seconds
        while self.now < end - 1e-8:
            step = min(.1, end - self.now)
            since = round(self.now - (self.reply_start or 0.), 4)
            volume = self.source(since)
            self.now += step
            if volume is not None:
                data = _tone(round(step * 16000), volume)
                self.recording.extend(data)
                self.levels.add(data, 16000)
        self.now = end

    @contextmanager
    def record(self, path):
        self.source = self.baseline
        try:
            yield self.levels
        finally:
            _wav(path, self.recording)

    def play(self, wav):
        self.source = lambda t: 1200
        self.sleep(1.)
        self.reply_start = self.now
        self.source = self.reply
        return True


@pytest.fixture
def live(tmp_path, monkeypatch):
    card = Card()
    monkeypatch.setattr(adapter, "time", card)
    monkeypatch.setattr(pcm_microphone, "time", card)
    question = tmp_path / "stimulus.wav"
    _wav(question, _tone(16000, 1200))
    folder = tmp_path / "test"

    def run(limit=12, code=0):
        argv = ["--question", str(question), "--output", str(folder), "--observe", "3"]
        if limit is not None:
            argv += ["--max-observe", str(limit)]
        assert adapter.main(argv, adapter=card) == code
        row, = json.loads((folder / "manifest.json").read_bytes())
        result = json.loads((folder / "demo/turn-1/capture.json").read_bytes())
        assert row["reply_end"] == result["reply_end"] == "unknown"
        assert row["capture_status"] == result["capture_status"]
        assert row["interrupted"] is (row["capture_status"] != "complete")
        return result

    return card, run


def test_extension_keeps_resumed_phrase_after_pause(live):
    card, run = live
    card.reply = lambda t: 1000 if 1 <= t < 3.4 or 5.4 <= t < 6.5 else 12
    data = run()
    assert data["stop_reason"] == "quiet_tail"
    assert data["capture_status"] == "complete"
    assert data["observed_ms"] == pytest.approx(9000, abs=110)
    assert data["tail_quiet_ms"] >= 2500
    assert data["baseline_dbfs"] == pytest.approx(-68.73, abs=.1)
    assert data["peak_pcm"] == 1200 and data["clipped_samples"] == 0


@pytest.mark.parametrize("limit,expected", [(3, 3000), (None, 3000), (4.25, 4250)])
def test_active_at_limit_is_protected(live, limit, expected, capsys):
    card, run = live
    card.reply = lambda t: 850
    data = run(limit)
    assert data["observed_ms"] == expected and data["stop_reason"] == "active_at_limit"
    assert data["capture_status"] == "truncated"
    assert "可能截断" in capsys.readouterr().err


def test_steady_fan_does_not_cause_runaway_extension(live):
    card, run = live
    card.baseline = card.reply = lambda t: 350
    data = run()
    assert data["activity_floor_rms"] > 300
    assert data["observed_ms"] == 3000 and data["stop_reason"] == "no_activity"
    assert data["capture_status"] == "complete"


def test_unstable_baseline_falls_back(live):
    card, run = live
    card.baseline = lambda t: 800 if t > .4 else 10
    data = run()
    assert data["observed_ms"] == 3000 and data["stop_reason"] == "fixed_fallback"
    assert data["activity_floor_rms"] is None


def test_dropped_input_fails_without_matching_tail(live):
    card, run = live
    card.reply = lambda t: 800 if t < 3.2 else None
    assert run(code=2)["capture_status"] == "failed"


def test_lost_buffers_during_extension_are_not_accepted_as_silence(live, capsys):
    card, run = live
    card.reply = lambda t: None if 3.2 <= t < 3.7 else 800
    assert run(limit=4, code=2)["capture_status"] == "failed"
    assert "录音短于" in capsys.readouterr().err


def test_one_click_is_not_treated_as_sustained_activity(live):
    card, run = live
    card.reply = lambda t: 800 if t == 2.7 else 12
    data = run()
    assert data["observed_ms"] == 3000 and data["stop_reason"] == "no_activity"


def test_raw_clipping_warns_but_does_not_reject_recording(live, capsys):
    card, run = live
    card.reply = lambda t: 32767 if .2 <= t < .4 else 12
    data = run()
    assert data["clipped_samples"] == 1600 and data["clipped_fraction"] > 0
    assert data["capture_status"] == "complete"
    assert "削波" in capsys.readouterr().err


def test_digital_silence_even_during_prompt_is_capture_failure(live, capsys):
    card, run = live
    card.baseline = card.reply = lambda t: 0

    def muted(_):
        card.sleep(1)
        return True

    card.play = muted
    data = run(code=2)
    assert data["capture_status"] == "failed" and data["peak_pcm"] == 0
    assert data["baseline_dbfs"] is None and "数字静音" in capsys.readouterr().err
