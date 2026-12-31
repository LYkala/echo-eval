"""An isolated soft attack supports segment MOS without implying latency."""
from array import array
from copy import deepcopy
import io
import random
import wave

import pytest

from echo_eval.judge.dialogue_evidence import scored_clip
from echo_eval.judge.dialogue_quality import score_batch, write_atomic
from echo_eval.judge.dialogue_segment import segment_clip
from echo_eval.judge.dialogue_timing import turn_timing
from test_dialogue_acoustic import _capture, _write
from test_dialogue_recording import _read


def _soft(directory, *, mixed=True, attack=80, gap=800, edit=None):
    meta = _capture(directory, mixed=mixed, response="two", gap=gap)
    mic = directory / "microphone.wav"
    raw = _read(mic)
    rng = random.Random(911)
    begin = (1320 + gap) * 16
    raw[begin:begin] = array("h", [rng.randint(-82, 82) for _ in range(attack * 16)])
    if edit == "cue":
        raw[1600 * 16:1660 * 16] = array("h", [450] * (60 * 16))
    elif edit == "quiet_loss":
        raw[2900 * 16:3500 * 16] = array("h", [0] * (600 * 16))
    elif edit == "gap_loss":
        raw[1500 * 16:1900 * 16] = array("h", [0] * (400 * 16))
    elif edit == "pause":
        del raw[2900 * 16:4350 * 16]  # 550 ms between sounds is ambiguous.
    elif edit == "unstable":
        raw[2150 * 16:2190 * 16] = array("h", [5] * (40 * 16))
    elif edit == "steady":
        raw[2200 * 16:2900 * 16] = array("h", [rng.randint(-2200, 2200) for _ in range(700 * 16)])
    _write(mic, raw)
    return meta, raw


@pytest.mark.parametrize("mixed,attack", [(True, 80), (False, 30), (False, 100)])
def test_soft_first_phrase_preserves_raw_samples_and_latency(tmp_path, mixed, attack):
    meta, raw = _soft(tmp_path, mixed=mixed, attack=attack)
    timing = turn_timing(tmp_path, meta, [])
    assert timing["first_audio_ms"] is None and timing["recording_status"] == "uncertain"
    assert not timing.get("acoustic_clip_ready")
    before = deepcopy((meta, timing))
    wav, bounds = segment_clip(tmp_path, meta, timing, [])
    assert (meta, timing) == before
    assert bounds["start_ms"] == 2120 and bounds["end_ms"] == 2820 + attack
    assert "纯录音首段软起音" in bounds["end_basis"]
    with wave.open(io.BytesIO(wav)) as clip:
        assert clip.readframes(clip.getnframes()) == raw[2120 * 16:(2820 + attack) * 16].tobytes()
    with pytest.raises(ValueError):
        scored_clip(tmp_path, meta, timing)


@pytest.mark.parametrize("edit", ["cue", "quiet_loss", "gap_loss", "pause", "unstable", "steady"])
def test_ambiguous_attacks_and_background_are_not_phrases(tmp_path, edit):
    meta, _ = _soft(tmp_path, edit=edit)
    timing = turn_timing(tmp_path, meta, [])
    with pytest.raises(ValueError):
        segment_clip(tmp_path, meta, timing, [])


@pytest.mark.parametrize("options", [dict(attack=110), dict(gap=150)])
def test_weak_or_overlapping_boundaries_are_not_promoted(tmp_path, options):
    meta, _ = _soft(tmp_path, **options)
    timing = turn_timing(tmp_path, meta, [])
    with pytest.raises(ValueError):
        segment_clip(tmp_path, meta, timing, [])


def test_soft_phrase_never_bypasses_interruption_conflicts_or_hash(tmp_path):
    meta, _ = _soft(tmp_path)
    timing = turn_timing(tmp_path, meta, [])
    for update in (dict(context_reset_at=1), dict(reply_interrupted=True), dict(planned_interruption=True),
                   dict(audio_in_window=True), dict(attribution=dict(status="uncertain")),
                   dict(noise_mix={"mixedSha256": "bad"}), dict(tts_first_output=True)):
        with pytest.raises(ValueError):
            segment_clip(tmp_path, dict(meta, **update), timing, [])
    for event in ("ASR_FINAL", "TTS_FIRST_OUTPUT", "INTERRUPT_STOPPED"):
        with pytest.raises(ValueError):
            segment_clip(tmp_path, meta, timing, [{"event": event}])


def test_offline_health_distinguishes_soft_candidate_from_measured_score(tmp_path):
    case = tmp_path / "1"
    case.mkdir()
    meta, _ = _soft(case)
    write_atomic(case / "voice.json", dict(meta, case_id="1", turn=1, evidence_source="audio_only"))
    summary = score_batch(tmp_path, tmp_path / "report", None, "", "", replay_mode="offline")
    assert summary["segment_mos"]["eligible"] == 1 and summary["segment_mos"]["scored"] == 0
    assert summary["platform_health"]["measured"] == summary["first_audio_ms_count"] == 0
    assert summary["recording"]["isolated"] == 0 and not summary["metric_errors"]
