"""A clean first phrase may be measurable even when the entire reply is not."""
from array import array
from copy import deepcopy
import io
import random
import wave

import pytest

from echo_eval.judge.dialogue_evidence import scored_clip
from echo_eval.judge.dialogue_segment import segment_clip
from echo_eval.judge.dialogue_timing import turn_timing
from test_dialogue_acoustic import _capture, _write
from test_dialogue_recording import _read


@pytest.mark.parametrize("mixed,reset", [(True, False), (False, True)])
def test_first_isolated_phrase_preserves_raw_audio_and_whole_turn_failure(tmp_path, mixed, reset):
    steps = tmp_path / "steps"
    steps.mkdir()
    meta = _capture(steps, mixed=mixed, response="two", silence=40)
    if reset:
        meta["context_reset_at"] = 2
    timing = turn_timing(tmp_path, meta, [])
    assert timing["acoustic_onset_ms"] == 2120 and "尾界" in timing["acoustic_reason"]
    before = deepcopy((meta, timing))
    wav, bounds = segment_clip(tmp_path, meta, timing, [])
    assert (meta, timing) == before
    assert bounds["start_ms"] == 2120 and bounds["end_ms"] == 2820
    assert "首段" in bounds["end_basis"]
    with wave.open(str(steps / "microphone.wav")) as src, wave.open(io.BytesIO(wav)) as clip:
        src.setpos(2120 * 16)
        assert clip.getnframes() == 700 * 16
        assert src.readframes(700 * 16) == clip.readframes(700 * 16)
    with pytest.raises(ValueError):
        scored_clip(tmp_path, meta, timing)


def _linked(tmp_path):
    wake = dict(request_id="r", generation=3, session_id="s", run="boot")
    out = dict(wake, event="TTS_FIRST_OUTPUT", record_seq=5, request_turn="u", output_epoch=2)
    meta = dict(_capture(tmp_path), turn=2, context_reset_at=2, match_status="matched", asr_turn="u",
                asr_text="错", tts_first_output=True, wake_event=wake, playback_end_confirmed=False,
                attribution={"outputs": [dict(out, source_turn=2)]})
    return meta, out


def test_owned_output_needs_no_drain_or_correct_transcript(tmp_path):
    meta, out = _linked(tmp_path)
    timing = turn_timing(tmp_path, meta, [out])
    assert not timing.get("linked_clip_end_ms")
    before = deepcopy((meta, timing, out))
    assert segment_clip(tmp_path, meta, timing, [out])[1]["end_ms"] == 2820
    assert (meta, timing, out) == before
    for rows in ([], [dict(out, request_turn="prior")], [dict(out, suppressed=True)],
                 [dict(out, request_id="other")], [out, dict(out, record_seq=6)],
                 [out, {"event": "INTERRUPT_STOPPED"}]):
        with pytest.raises(ValueError):
            segment_clip(tmp_path, meta, timing, rows)
    meta["attribution"]["outputs"][0]["source_turn"] = 1
    with pytest.raises(ValueError):
        segment_clip(tmp_path, meta, timing, [out])


def test_two_owned_outputs_for_distinct_requests_must_not_be_joined(tmp_path):
    meta, out = _linked(tmp_path)
    second = dict(out, record_seq=6, request_turn="other")
    meta["attribution"].update(asr_turns=["u", "other"],
                               outputs=[dict(o, source_turn=2) for o in (out, second)])
    timing = turn_timing(tmp_path, meta, [out, second])
    assert timing["acoustic_onset_ms"] == 2120
    with pytest.raises(ValueError, match="归属"):
        segment_clip(tmp_path, meta, timing, [out, second])


def test_gradual_attack_needs_consistent_thresholds_and_owned_onset(tmp_path):
    meta, out = _linked(tmp_path)
    meta["voice_metrics"] = {"version": 2, "first_output_from_tail_ms": 1060}
    mic = tmp_path / "microphone.wav"
    raw = _read(mic)
    rng = random.Random(911)
    raw[2120 * 16:2120 * 16] = array("h", [rng.randint(-82, 82) for _ in range(480)])
    _write(mic, raw)
    timing = turn_timing(tmp_path, meta, [out])
    assert timing["onset_candidates_ms"] == [2120, 2150, 2150]
    assert segment_clip(tmp_path, meta, timing, [out])[1]["start_ms"] == 2120
    with pytest.raises(ValueError):
        segment_clip(tmp_path, meta, dict(timing, onset_candidates_ms=[2120, 2120, 2150]), [out])


def test_no_joining_over_ambiguous_gap_or_arbitrary_cut_to_length(tmp_path):
    mic = tmp_path / "microphone.wav"
    meta = _capture(tmp_path, response="two")
    raw = _read(mic)
    del raw[2820 * 16:4270 * 16]  # Leave only 550 ms between two phrases.
    _write(mic, raw)
    timing = turn_timing(tmp_path, meta, [])
    assert timing["acoustic_onset_ms"] == 2120
    with pytest.raises(ValueError):
        segment_clip(tmp_path, meta, timing, [])
    meta = _capture(tmp_path, silence=8000)
    raw = _read(mic)
    raw[2120 * 16:2820 * 16] *= 43  # 30.1 s uninterrupted phrase.
    _write(mic, raw)
    timing = turn_timing(tmp_path, meta, [])
    assert timing["acoustic_onset_ms"] == 2120
    with pytest.raises(ValueError):
        segment_clip(tmp_path, meta, timing, [])


@pytest.mark.parametrize("options", [
    dict(response="tone"), dict(response="echo"), dict(response="fan"), dict(response="different"),
    dict(response="cue"), dict(response="none"), dict(response="early"), dict(gap=0), dict(silence=590),
])
def test_no_promotion_of_unclear_or_truncated_first_sound(tmp_path, options):
    meta = _capture(tmp_path, **options)
    timing = turn_timing(tmp_path, meta, [])
    with pytest.raises(ValueError):
        segment_clip(tmp_path, meta, timing, [])


def test_turn_conflicts_and_changed_evidence_fail_closed(tmp_path):
    meta = _capture(tmp_path, response="two")
    timing = turn_timing(tmp_path, meta, [])
    for change in (dict(question_playback_completed=False), dict(reply_interrupted=True),
                   dict(planned_interruption=True), dict(barge=True), dict(barge_output=True),
                   dict(match_status="ambiguous"), dict(match_exclusion="previous_turn_only"),
                   dict(attribution={"reply_reassigned": True}), dict(attribution={"mixed_finals": True}),
                   dict(outcome="capture_error"), dict(noise_mix={"mixedSha256": "bad"})):
        with pytest.raises(ValueError):
            segment_clip(tmp_path, dict(meta, **change), timing, [])
    for event in ("TTS_FIRST_OUTPUT", "WAKE_REQUESTED", "INTERRUPT_REQUESTED"):
        with pytest.raises(ValueError):
            segment_clip(tmp_path, meta, timing, [{"event": event}])
    for change in (dict(acoustic_onset_ms=4820), dict(pcm_verified=False), dict(question_tail_ms=2100),
                   dict(recording_status="no_speech"), dict(spectral_alignment=.1)):
        with pytest.raises(ValueError):
            segment_clip(tmp_path, meta, dict(timing, **change), [])
    _write(tmp_path / "microphone.wav", [0] * 16000)
    with pytest.raises(ValueError):
        segment_clip(tmp_path, meta, timing, [])
    (tmp_path / "microphone.wav").unlink()
    with pytest.raises(ValueError) as exc:
        segment_clip(tmp_path, meta, timing, [])
    assert str(tmp_path) not in str(exc.value)
