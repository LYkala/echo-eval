"""An independently measured first sound does not establish a complete reply."""
from array import array
import math
import random

import pytest

from echo_eval.judge import dialogue_timing as timing
from echo_eval.judge.dialogue_evidence import scored_clip
from echo_eval.judge.dialogue_segment import segment_clip
from test_dialogue_acoustic import _capture, _write
from test_dialogue_recording import _read


def _phrase(path, kind="voice", *, hum=False):
    meta = _capture(path, mixed=not hum, response="cue")
    target = path / "microphone.wav"
    data = _read(target)
    rng = random.Random(64)
    # A short, changing voiced phrase followed by a long pause and a second voice.
    phase = 0.
    for i in range(6400):
        phase += math.tau * (145 + 70 * i / 6400) / 16000
        gain = 250 + 2100 * math.sin(i * math.pi / 3200) ** 2
        sample = sum(math.sin(phase*k) for k in (2, 3, 5, 8))
        if kind == "tone":
            sample = math.sin(i * math.pi / 8)
        if kind == "noise":
            sample = rng.uniform(-1, 1)
        data[2120*16+i] = int(gain*sample)+rng.randint(-20,20)
    if kind == "earlier":
        data[1800*16:1880*16] = array("h", [900]*1280)
    if hum:
        data = array("h", (x + int(500*math.sin(math.tau*15*i/16000)) for i,x in enumerate(data)))
    _write(target, data)
    return meta


def test_short_voice_followed_by_unrelated_sound_is_latency_only(tmp_path):
    meta = _phrase(tmp_path)
    t = timing.turn_timing(tmp_path, meta, [])
    assert t["first_audio_ms"] == 1080
    assert t["recording_risk"] == "multiple" and t["recording_status"] == "uncertain"
    assert not t.get("acoustic_clip_ready") and "acoustic_end_ms" not in t
    with pytest.raises(ValueError):
        scored_clip(tmp_path, meta, t)
    with pytest.raises(ValueError):
        segment_clip(tmp_path, meta, t, [])
    for change in (dict(planned_interruption=True), dict(context_reset_at=1),
                   dict(attribution={"status":"uncertain"}), dict(audio_in_window=True)):
        assert timing.turn_timing(tmp_path, dict(meta,**change), [])["first_audio_ms"] is None


@pytest.mark.parametrize("kind", ["tone", "noise", "earlier"])
def test_reject_cue_and_do_not_jump_to_later_voice(tmp_path, kind):
    meta = _phrase(tmp_path, kind)
    result = timing.turn_timing(tmp_path, meta, [])
    assert result["first_audio_ms"] is None and not result.get("acoustic_clip_ready")


@pytest.mark.parametrize("lag,peak,spectrum,accepted", [
    (320,.25,.6,True), (370,.25,.6,False), (320,.08,.6,False), (320,.25,.15,False),
])
def test_weak_envelope_needs_consistent_pcm_and_spectral_match(tmp_path, monkeypatch, lag, peak, spectrum, accepted):
    meta = _phrase(tmp_path, hum=True)
    monkeypatch.setattr(timing,"align_question",lambda *_:(320,.60))
    result = {}
    timing.independent_audio(tmp_path,meta,[],result,pcm_lag=lambda *_:(lag,peak,spectrum))
    assert (result.get("first_audio_ms") is not None) == accepted
    assert not result.get("acoustic_clip_ready")
