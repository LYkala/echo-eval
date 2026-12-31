"""Only generated PCM, no hardware or scoring services."""
from copy import deepcopy
import hashlib
import json
import math
import struct
import wave

import pytest

from echo_eval.judge import dialogue_environment as env
from echo_eval.judge.voice_first_sound import read_levels


def write(path, blocks, rate=16000):
    with wave.open(str(path), "wb") as f:
        f.setparams((1, 2, rate, 0, "NONE", ""))
        # Each 10 ms block has exactly the specified absolute amplitude.
        f.writeframes(b"".join(struct.pack("<hh", n, -n if n != -32768 else n) * (rate // 200)
                               for n in blocks))


def pair(tmp_path, *, before=None, prompt=None, captured=None, after=None, rate=16000):
    before = [32] * 35 if before is None else before
    prompt = [1024] * 55 if prompt is None else prompt
    after = [32] * 50 if after is None else after
    captured = prompt if captured is None else captured
    write(tmp_path / "question.wav", prompt, rate)
    write(tmp_path / "microphone.wav", before + captured + after, rate)
    return (dict(question_playback_completed=True, speech_onset_ms=0, speech_offset_ms=len(prompt)*10),
            dict(question_onset_ms=len(before)*10, question_tail_ms=(len(before)+len(prompt))*10,
                 alignment=.92))


def codes(report):
    return {item["code"] for item in report["events"]}


def test_reserved_pre_roll_discards_startup_and_never_samples_playback(tmp_path):
    meta, timing = pair(tmp_path, before=[900]*20 + [32]*60 + [4000]*5)
    meta["pre_roll_ms"] = 850
    health = env.inspect_environment(tmp_path,meta,timing)
    assert health["noise_window_ms"] == [200,800]
    assert health["noise_dbfs"] == pytest.approx(-60.21,abs=.01)
    assert health["contrast_db"] == pytest.approx(30.1,abs=.01)
    timing.update(question_onset_ms=320,question_tail_ms=870)
    assert env.inspect_environment(tmp_path,meta,timing)["noise_dbfs"] is None


@pytest.mark.parametrize("rate", [16000, 24000, 48000])
def test_raw_original_and_reused_rms(tmp_path, rate):
    folder = tmp_path / "steps"
    folder.mkdir()
    meta, timing = pair(folder, rate=rate)
    prior = deepcopy((meta, timing))
    levels = env.read_raw_levels(tmp_path)
    assert levels == read_levels(folder / "microphone.wav")[0]
    report = env.inspect_environment(tmp_path, meta, timing)
    assert report == env.inspect_environment(tmp_path, meta, timing, raw_levels=levels)
    assert report["status"] == "ok" and not report["events"]
    assert report["clipped_pct"] == 0
    assert report["noise_dbfs"] == pytest.approx(20 * math.log10(32/32768), abs=.01)
    assert report["question_dbfs"] == pytest.approx(20 * math.log10(1024/32768), abs=.01)
    assert report["contrast_db"] == pytest.approx(20 * math.log10(32), abs=.01)
    assert report["noise_window_ms"] == [50, 300]
    assert prior == (meta, timing)
    json.dumps(report, allow_nan=False)


@pytest.mark.parametrize("before", [[35]*12, [0]*35, [10000]*35, [10, 1024]*18])
def test_no_floor_when_short_digital_silence_unstable_or_loud(tmp_path, before):
    meta, timing = pair(tmp_path, before=before, after=[12]*400)
    report = env.inspect_environment(tmp_path, meta, timing)
    assert report["status"] == "partial" and report["reason"]
    assert report["noise_dbfs"] is None and report["contrast_db"] is None
    assert report["question_dbfs"] is not None


def test_wake_and_reply_do_not_enter_baseline(tmp_path):
    meta, timing = pair(tmp_path, before=[42]*35+[1500]*80, after=[1]*170+[400]*100)
    report = env.inspect_environment(tmp_path, meta, timing)
    assert report["noise_dbfs"] == pytest.approx(20*math.log10(42/32768), abs=.01)
    assert env.inspect_environment(tmp_path, dict(meta, barge=True), timing)["noise_dbfs"] is None


def test_only_leading_digital_silence_can_be_skipped(tmp_path):
    meta, timing = pair(tmp_path, before=[0]*10+[32]*25)
    report = env.inspect_environment(tmp_path, meta, timing)
    assert report["noise_window_ms"] == [100, 300]
    pair(tmp_path, before=[32]*9+[0]+[32]*25)
    assert env.inspect_environment(tmp_path, meta, timing)["noise_dbfs"] is None


def test_extended_preroll_is_explicit_and_stops_before_file_playback(tmp_path):
    meta, timing = pair(tmp_path, before=[0]*18+[40]*67)
    for value in (None, 350, "850", 850.0, 9999):
        report = env.inspect_environment(tmp_path, dict(meta, pre_roll_ms=value), timing)
        assert report["noise_dbfs"] is None and "数字静音" in report["reason"]
    meta.update(pre_roll_ms=850)
    report = env.inspect_environment(tmp_path, meta, timing)
    assert report["noise_window_ms"] == [200, 800]
    assert report["noise_dbfs"] == pytest.approx(20*math.log10(40/32768), abs=.01)
    timing.update(question_onset_ms=730)
    assert env.inspect_environment(tmp_path, meta, timing)["noise_window_ms"] == [200, 680]


def test_envelope_fallback_is_local_and_never_overrides_weak_alignment(tmp_path):
    phrase = [0]*6 + [100 + (i*137 % 823) for i in range(65)] + [0]*4
    meta, _ = pair(tmp_path, prompt=phrase)
    timing = {"status": "error"}
    report = env.inspect_environment(tmp_path, meta, timing)
    assert report["alignment_source"] == "envelope" and report["noise_dbfs"] is not None
    assert timing == {"status": "error"}
    for rejected in (dict(alignment=.42), dict(pcm_alignment=.06)):
        assert env.inspect_environment(tmp_path, meta, rejected)["noise_dbfs"] is None


def test_decimal_onset_is_respected_even_if_read_from_a_table(tmp_path):
    meta, timing = pair(tmp_path, prompt=[0]*15 + [900]*30)
    meta["speech_onset_ms"] = "150.0"
    timing["question_onset_ms"] = 500
    assert env.inspect_environment(tmp_path, meta, timing)["noise_window_ms"] == [50, 300]
    meta["speech_onset_ms"] = "NaN"
    assert env.inspect_environment(tmp_path, meta, timing)["noise_dbfs"] is None


def test_mix_requires_verified_pcm_and_digest_and_excludes_lead_in(tmp_path):
    meta, timing = pair(tmp_path, before=[32]*13, prompt=[768]*30+[1024]*50)
    digest = hashlib.sha256((tmp_path / "question.wav").read_bytes()).hexdigest()
    meta.update(noise_mix=dict(mixedSha256=digest, measuredSnrDb=10), speech_onset_ms=300)
    timing.update(question_onset_ms=430)
    assert env.inspect_environment(tmp_path, meta, timing)["question_dbfs"] is None
    timing.update(pcm_verified=True, pcm_alignment=.79, spectral_alignment=.87)
    report = env.inspect_environment(tmp_path, meta, timing)
    assert report["mixed"] and report["question_dbfs"] is not None
    assert report["noise_dbfs"] is None and "snr" not in json.dumps(report).lower()
    meta["noise_mix"]["mixedSha256"] = "a"*64
    invalid = env.inspect_environment(tmp_path, meta, timing)
    assert invalid["status"] == "partial" and invalid["question_dbfs"] is None


def test_single_microphone_reports_mix_to_floor_contrast_only(tmp_path):
    meta, timing = pair(tmp_path, before=[500]*35)
    digest = hashlib.sha256((tmp_path / "question.wav").read_bytes()).hexdigest()
    meta.update(noise_mix=dict(mixedSha256=digest, measuredSnrDb=10))
    timing.update(pcm_verified=True, pcm_alignment=.79, spectral_alignment=.87)
    report = env.inspect_environment(tmp_path, meta, timing)
    assert report["contrast_db"] == pytest.approx(6.23, abs=.01)
    assert report["mixed"] and "snr" not in json.dumps(report).lower()
    assert codes(report) == {"low_contrast"}


def test_clipping_and_dropouts_remain_visible_when_reference_not_aligned(tmp_path):
    meta, timing = pair(tmp_path, after=[10]*5 + [0]*35 + [-32768]*2 + [50]*10)
    timing["alignment"] = .4
    report = env.inspect_environment(tmp_path, meta, timing)
    assert report["status"] == "warning" and report["question_dbfs"] is None
    assert report["clipped_pct"] == pytest.approx(200/142)
    assert [(x["code"], x["start_ms"], x["end_ms"]) for x in report["events"]] == [
        ("dropout", 950, 1300), ("clipping", 1300, 1320)]
    assert all(x["advice"] and x["label"] for x in report["events"])


def test_silent_input_not_no_reply(tmp_path):
    meta, timing = pair(tmp_path, before=[0]*35, captured=[0]*55, after=[0]*600)
    timing["recording_status"] = "no_speech"
    report = env.inspect_environment(tmp_path, meta, timing)
    assert codes(report) == {"silent_input"}
    assert report["noise_dbfs"] is None


def test_modulated_delayed_question_copy_and_unrelated_reply(tmp_path):
    phrase = [256, 1024, 2048, 128]*6
    meta, timing = pair(tmp_path, prompt=phrase, after=[32]*10 + [v//2 for v in phrase])
    report = env.inspect_environment(tmp_path, meta, timing)
    assert codes(report) == {"echo"} and report["events"][0]["start_ms"] == 690
    pair(tmp_path, prompt=phrase, after=[32]*10 + [1200]*28)
    assert "echo" not in codes(env.inspect_environment(tmp_path, meta, timing))


def test_only_unexpected_gap_activity_marked_as_possible_overlap(tmp_path):
    phrase = [1000]*12 + [0]*35 + [1000]*13
    meta, timing = pair(tmp_path, prompt=phrase, captured=[1000]*60)
    report = env.inspect_environment(tmp_path, meta, timing)
    assert codes(report) == {"overlap"}
    assert report["events"][0]["start_ms"] == 530
    pair(tmp_path, prompt=phrase, captured=[1000]*12 + [32]*35 + [1000]*13)
    assert not codes(env.inspect_environment(tmp_path, meta, timing))


@pytest.mark.parametrize("key", ["multiple", "interference", "quiet", "unverified_output"])
def test_response_observation_preserves_ambiguity(tmp_path, key):
    meta, timing = pair(tmp_path, after=[32]*400)
    if key == "quiet":
        timing.update(recording_status="no_speech")
    elif key == "unverified_output":
        meta.update(match_status="matched", tts_first_output=True)
    else:
        timing["recording_risk"] = key
    report = env.inspect_environment(tmp_path, meta, timing)
    assert codes(report) == {key}
    assert report["events"][0]["start_ms"] == 900
    assert report["events"][0]["end_ms"] == 4900
    if key in ("quiet", "unverified_output"):
        assert not codes(env.inspect_environment(tmp_path, dict(meta, reply_interrupted=True), timing))


def test_invalid_audio_and_optional_input_are_bounded(tmp_path):
    for content in (None, b"not-wave", b"RIFF\x00\x00\x00\x00WAVE"):
        if content:
            (tmp_path / "microphone.wav").write_bytes(content)
        report = env.inspect_environment(tmp_path, {}, {})
        assert report["status"] == "unavailable" and str(tmp_path) not in str(report)
        with pytest.raises(ValueError):
            env.read_raw_levels(tmp_path)
    meta, timing = pair(tmp_path)
    assert env.inspect_environment(tmp_path, meta, timing, raw_levels=[float("nan")]*140)["status"] == "unavailable"
    (tmp_path / "question.wav").unlink()
    assert env.inspect_environment(tmp_path, meta, timing)["status"] == "partial"
    path = tmp_path / "microphone.wav"
    path.write_bytes(path.read_bytes()[:-2])
    assert env.inspect_environment(tmp_path, meta, timing)["status"] == "unavailable"


def test_summary_keeps_first_valid_floor_and_counts_turns(tmp_path):
    assert env.aggregate([]) is None and env.aggregate([{"played":True}]) is None
    assert env.aggregate([dict(played=True, environment={"version":1})]) is None
    records = [dict(played=False)]
    for before, after in ((None, None), (30, 10), (90, 32767), (100, 80)):
        if before:
            meta, timing = pair(tmp_path, before=[before]*35, after=[after]*30 + [100]*10 + [after]*10)
        else:
            meta, timing = {}, {}
        records.append(dict(played=True, environment=env.inspect_environment(tmp_path, meta, timing)))
    summary = env.aggregate(records)
    assert summary["played"] == 4 and summary["analyzed"] == 3
    assert summary["baseline_dbfs"] == records[2]["environment"]["noise_dbfs"]
    assert summary["noise_rise"] == 2
    assert summary["warning"] == 1 and summary["unavailable"] == 1
    assert summary["issues"] == {"clipping": 1}
