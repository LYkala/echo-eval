"""A missing latency, a quiet recording and a usable clip are independent outcomes."""
from array import array
import io
import random
import wave

import pytest

from echo_eval.judge.dialogue_evidence import scored_clip
from echo_eval.judge.dialogue_timing import turn_timing
from test_dialogue_acoustic import _capture, _write


def _read(path):
    with wave.open(str(path), "rb") as wav:
        return array("h", wav.readframes(wav.getnframes()))


def test_observation_excludes_question_suffix_and_never_implies_device_state(tmp_path):
    meta = _capture(tmp_path, response="none", silence=3000)
    result = turn_timing(tmp_path, meta, [])
    assert result["recording_status"] == "no_speech"
    # 0.8 s after the full mixed prompt + 3 s of room tone, less the 50 ms guard.
    assert result["observed_ms"] == 3750
    assert result["first_audio_ms"] is None and not result.get("acoustic_clip_ready")
    assert "观察窗" in result["recording_reason"]
    assert not result.get("player_drained") and "tts_first_output" not in meta
    with pytest.raises(ValueError):
        scored_clip(tmp_path, meta, result)


@pytest.mark.parametrize("response", ["tone", "cue", "echo", "fan", "different", "two"])
def test_interference_is_not_silence_or_an_isolated_reply(tmp_path, response):
    result = turn_timing(tmp_path, _capture(tmp_path, response=response, silence=4200), [])
    assert result["recording_status"] == "uncertain"
    assert result["recording_reason"]
    assert not result.get("acoustic_clip_ready")


def test_short_window_missing_mic_and_dropout_are_not_silence(tmp_path):
    meta = _capture(tmp_path, response="none")
    result = turn_timing(tmp_path, meta, [])
    assert result["recording_status"] == "uncertain" and result["observed_ms"] < 3000
    mic = tmp_path / "microphone.wav"
    raw = _read(mic)
    mic.unlink()
    result = turn_timing(tmp_path, meta, [])
    assert result["recording_status"] == "unavailable" and result["observed_ms"] is None
    _write(mic, raw + array("h", [0] * 64000))
    assert turn_timing(tmp_path, meta, [])["recording_status"] == "uncertain"
    # A complete loss of signal immediately after the reference has no
    # competing onset at any threshold, and can be diagnosed specifically.
    _write(mic, raw[:1320 * 16] + array("h", [0] * 64000))
    result = turn_timing(tmp_path, meta, [])
    assert result["recording_status"] == "uncertain" and "数字静音" in result["recording_reason"]


@pytest.mark.parametrize("change", [
    dict(reply_interrupted=True), dict(planned_interruption=True), dict(outcome="capture_error"),
    dict(tts_first_output=True), dict(attribution={"reply_source_turns": [1]}),
])
def test_quiet_recording_does_not_overrule_conflicts(tmp_path, change):
    meta = dict(_capture(tmp_path, response="none", silence=3500), **change)
    result = turn_timing(tmp_path, meta, [])
    assert result["recording_status"] == "uncertain"
    assert not result.get("acoustic_clip_ready")


def test_soft_attack_supports_clip_but_not_precise_latency(tmp_path):
    meta = _capture(tmp_path)
    mic = tmp_path / "microphone.wav"
    raw = _read(mic)
    # The low spectral threshold crosses 80 ms before the two others.
    rng = random.Random(911)
    raw[2120 * 16:2120 * 16] = array("h", [rng.randint(-82, 82) for _ in range(1280)])
    _write(mic, raw)
    result = turn_timing(tmp_path, meta, [])
    assert result["recording_status"] == "speech" and result["acoustic_clip_ready"]
    assert result["first_audio_ms"] is None and "不计首音时延" in result["acoustic_reason"]
    assert not result.get("linked_clip_end_ms")
    binary, interval = scored_clip(tmp_path, meta, result)
    with wave.open(io.BytesIO(binary)) as clip:
        assert clip.readframes(clip.getnframes()) == raw[interval["start_ms"]*16:interval["end_ms"]*16].tobytes()
    assert interval["start_ms"] == 2120 and interval["end_ms"] == 2900
    for change in (dict(context_reset_at=1), dict(planned_interruption=True),
                   dict(attribution={"status": "uncertain"}), dict(reply_interrupted=True)):
        retry = turn_timing(tmp_path, dict(meta, **change), [])
        assert not retry.get("acoustic_clip_ready") and retry["first_audio_ms"] is None
