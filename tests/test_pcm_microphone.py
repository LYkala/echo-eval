import ctypes
import io
import math
import wave
from array import array

import pytest

from echo_eval.runner.pcm_microphone import PcmMicrophone, ReplyLevels, WaveHeader


def block(rate, hz, amplitude):
    return array("h", (round(amplitude * math.sin(math.tau * hz * i / rate))
                       for i in range(rate // 10))).tobytes()


@pytest.mark.parametrize("rate", [16000, 44100, 48000])
def test_activity_filter_suppresses_rumble_and_keeps_speech(rate):
    meter = ReplyLevels()
    rumble = block(rate, 10, 400)
    for _ in range(10):
        meter.add(rumble, rate)
    heard, quiet = meter.status(0)
    assert not heard and quiet >= 0.9
    speech = block(rate, 400, 220)
    for _ in range(6):
        meter.add(speech, rate)
    assert meter.status(0) == (True, 0.0)
    for _ in range(82):
        meter.add(rumble, rate)
    heard, quiet = meter.status(0)
    assert heard and quiet >= 8
    assert meter.status(meter.mark()) == (False, 0.0)


def test_cutoff_is_minus_three_db_and_state_is_continuous():
    meter = ReplyLevels()
    samples = block(16000, 80, 2000)
    meter.add(samples, 16000)
    meter.add(samples, 16000)
    assert meter.blocks[-1][1] == pytest.approx(1000, abs=1)
    # Irregular callback boundaries, including a short final buffer.
    split = ReplyLevels()
    for part in (samples[:218], b"", samples[218:], samples[:-10], samples[-10:]):
        split.add(part, 16000)
    def energy(levels):
        return sum(duration * rms**2 for duration, rms, _ in levels.blocks)
    assert energy(split) == pytest.approx(energy(meter), rel=1e-9)
    meter.add(bytes(3200), 44100)
    assert meter.blocks[-1][1] == 0


def test_wav_bytes_are_untouched_even_when_meter_rejects_loud_low_frequency():
    mic = PcmMicrophone.__new__(PcmMicrophone)
    mic.levels, mic.rate = ReplyLevels(), 16000
    dest = io.BytesIO()
    raw = block(mic.rate, 10, 1000)
    buf = ctypes.create_string_buffer(raw)
    hdr = WaveHeader(data=ctypes.addressof(buf), recorded=len(raw))
    with wave.open(dest, "wb") as writer:
        mic.wav = writer
        writer.setparams((1, 2, mic.rate, 0, "NONE", "not compressed"))
        for _ in range(3):
            mic.consume(hdr)
    assert mic.levels.blocks[-1][1] < 60
    dest.seek(0)
    with wave.open(dest, "rb") as reader:
        assert reader.readframes(reader.getnframes()) == raw * 3
