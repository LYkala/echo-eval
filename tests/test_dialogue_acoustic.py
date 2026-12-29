"""Clock-free prompt alignment and audio-only reply boundaries."""
from array import array
from datetime import datetime,timezone
import hashlib
import io
import math
import random
import wave

import pytest

from echo_eval.judge import dialogue_qa
from echo_eval.judge.dialogue_evidence import asr_score, scored_clip
from echo_eval.judge.dialogue_timing import turn_timing


def _write(path, data, rate=16000):
    with wave.open(str(path), "wb") as out:
        out.setparams((1, 2, rate, 0, "NONE", ""))
        out.writeframes(array("h", data).tobytes())


def _capture(path, *, mixed=True, response="speech", silence=800, gap=800, rate=16000):
    rng = random.Random(87)
    # Constant per-frame RMS defeats envelope-only matching. The sign sequence
    # remains recognizable at both ends, even with different sample rates.
    prompt = [rng.choice((-3000,3000)) for _ in range(4000)]
    reference = path/"question.wav"
    _write(reference, [v for v in prompt for _ in range(rate//4000)], rate)
    playback = [v//2 for v in prompt for _ in range(4)]
    reply = [rng.randint(-a, a) for a in (4400, 1200, 4400, 1200, 4400, 1200, 4400)
             for _ in range(1600)]
    if response == "none":
        reply = []
    elif response == "echo":
        reply = playback
    elif response == "tone":
        reply = [int(2400*math.sin(i*math.pi/8)) for i in range(len(reply))]
    elif response == "fan":
        reply = [rng.randint(-2500,2500) for _ in reply]
    elif response == "two":
        reply.extend([0]*32000 + reply)
    elif response == "cue":
        reply = reply[:6400] + [0]*40000 + reply
    elif response == "early":
        reply = [rng.randint(-500,500) for _ in range(3840)] + [0]*16000 + reply
    elif response == "different":
        playback.reverse()
    mic = [0]*5120 + playback + [0]*(16*gap) + reply + [0]*(16*silence)
    _write(path/"microphone.wav", [v+rng.randint(-24,24) for v in mic])
    meta = dict(question_playback_completed=True, speech_onset_ms=20, speech_offset_ms=720,
                match_status="no_asr", question_event_index=0)
    if mixed:
        meta["noise_mix"] = dict(mixedSha256=hashlib.sha256(reference.read_bytes()).hexdigest())
    return meta


@pytest.mark.parametrize("mixed,rate", [(True,16000), (True,24000), (False,16000)])
def test_no_clock_no_asr(tmp_path, mixed, rate):
    meta = _capture(tmp_path, mixed=mixed, rate=rate)
    timing = turn_timing(tmp_path, meta, [])
    assert timing["pcm_verified"] and timing["pcm_alignment"] >= .9 and timing["spectral_alignment"] >= .9
    assert (timing["question_onset_ms"], timing["question_tail_ms"]) == (340,1040)
    assert timing["first_audio_ms"] == 1080 and timing["asr_first_ms"] is None
    assert timing["acoustic_clip_ready"]
    if mixed:
        assert timing["question_suffix_ms"] == 280
    wav, info = scored_clip(tmp_path, meta, timing)
    assert (info["start_ms"], info["end_ms"]) == (2120,2820)
    with wave.open(io.BytesIO(wav)) as clip:
        assert clip.getnframes() == 11200
    assert "linked_clip_end_ms" not in timing and "acoustic_reason" not in timing
    # A later truncated file must not be scored against an earlier measurement.
    _write(tmp_path/"microphone.wav", [0]*16000)
    with pytest.raises(ValueError, match="超出录音"):
        scored_clip(tmp_path, meta, timing)


@pytest.mark.parametrize("response", ["none", "echo", "tone", "different", "fan", "cue"])
def test_noise_and_duplicate_prompts_are_not_replies(tmp_path, response):
    meta = _capture(tmp_path, response=response)
    timing = turn_timing(tmp_path, meta, [])
    assert timing["first_audio_ms"] is None and timing["acoustic_reason"]
    assert not timing.get("acoustic_clip_ready")
    with pytest.raises(ValueError):
        scored_clip(tmp_path, meta, timing)


@pytest.mark.parametrize("options", [dict(silence=40), dict(response="two")])
def test_onset_survives_unreliable_tail(tmp_path, options):
    meta = _capture(tmp_path, **options)
    timing = turn_timing(tmp_path, meta, [])
    assert timing["first_audio_ms"] == 1080
    assert "尾界" in timing["acoustic_reason"] and not timing.get("acoustic_clip_ready")


def test_mixed_reference_and_ownership_checks(tmp_path):
    meta = _capture(tmp_path)
    for change in (dict(attribution={"status": "uncertain"}), dict(match_status="ambiguous"),
                   dict(match_exclusion="mixed_final"), dict(question_playback_completed=False),
                   dict(noise_mix={"mixedSha256":"bad"})):
        timing = turn_timing(tmp_path, dict(meta, **change), [])
        assert timing["first_audio_ms"] is None and timing["acoustic_reason"]
        assert not timing.get("acoustic_clip_ready")
    for change in (dict(planned_interruption=True), dict(reply_interrupted=True),
                   dict(barge_output=True), dict(context_reset_at=2)):
        timing = turn_timing(tmp_path, dict(meta, **change), [])
        assert not timing.get("acoustic_clip_ready")
    assert turn_timing(tmp_path, _capture(tmp_path, gap=0), [])["first_audio_ms"] is None


def test_empty_recognition_does_not_mask_recording_or_upgrade_qa(tmp_path):
    meta = dict(_capture(tmp_path), expected_text="天气", match_status="empty_asr",
                missing_asr_kind="empty_final", match_exclusion="empty_final",
                attribution={"status":"empty_in_window"})
    timing = turn_timing(tmp_path, meta, [])
    assert timing["first_audio_ms"] == 1080 and timing["acoustic_clip_ready"]
    assert timing["asr_first_ms"] is None
    score = asr_score(meta, [])
    assert score["accuracy"] == 0 and score["errors"] == score["reference_units"]
    assert dialogue_qa.decide(meta, score, timing) == ("失败", "空识别")
    assert dialogue_qa.interaction(meta, score, timing) == ("失败", "空识别")
    for conflict in (dict(asr_text="天气"), dict(tts_first_output=True)):
        assert turn_timing(tmp_path, dict(meta, **conflict), [])["first_audio_ms"] is None


def test_mixed_linked_clip_does_not_require_device_clock(tmp_path):
    wake = dict(request_id="r", generation=3, session_id="s", run="boot")
    output = dict(wake, event="TTS_FIRST_OUTPUT", record_seq=5, request_turn="u", output_epoch=2)
    meta = dict(_capture(tmp_path), turn=1, match_status="matched", asr_turn="u", asr_text="错",
                tts_first_output=True, wake_event=wake, playback_end_confirmed=True,
                attribution={"outputs":[dict(output,source_turn=1)]})
    timing = turn_timing(tmp_path, meta, [output])
    assert timing["first_audio_ms"] == 1080 and timing["linked_clip_end_ms"] == 2820
    assert not timing.get("local_drain_quiet_ms") and not timing.get("acoustic_clip_ready")
    assert scored_clip(tmp_path, meta, timing)[1]["start_ms"] == 2120
    many = turn_timing(tmp_path, meta, [output,dict(output,record_seq=6)])
    with pytest.raises(ValueError):
        scored_clip(tmp_path, meta, many)
    bad = dict(meta, noise_mix={"mixedSha256":"bad"})
    timing = turn_timing(tmp_path,bad,[output])
    assert timing["first_audio_ms"] is None and not timing.get("waveform_review")
    with pytest.raises(ValueError, match="播放文件不符"):
        scored_clip(tmp_path,bad,timing)


@pytest.mark.parametrize("response", ["speech", "fan", "none", "early", "truncated"])
def test_rumble_recovery_uses_original_audio_without_logs(tmp_path,response):
    meta = _capture(tmp_path, response=response, silence=40 if response=="truncated" else 800)
    path = tmp_path/"microphone.wav"
    with wave.open(str(path)) as source:
        samples = array("h",source.readframes(source.getnframes()))
    raw = [v+round(1200*math.sin(2*math.pi*21*i/16000)) for i,v in enumerate(samples)]
    _write(path,raw)
    timing = turn_timing(tmp_path, meta, [])
    if response == "truncated":
        assert timing["first_audio_ms"] == 1080 and not timing.get("acoustic_clip_ready")
        return
    if response != "speech":
        assert timing["first_audio_ms"] is None and not timing.get("acoustic_clip_ready")
        return
    assert timing["first_audio_ms"] == 1080 and "高通复核" in timing["audio_source"]
    wav,info = scored_clip(tmp_path,meta,timing)
    with wave.open(io.BytesIO(wav)) as clip:
        assert list(array("h",clip.readframes(clip.getnframes()))) == raw[info["start_ms"]*16:info["end_ms"]*16]


def test_same_background_different_speech_is_not_a_match(tmp_path):
    # The identical high-frequency background generates strong PCM peaks
    # for both anchors. The changing voice-band spectra do not correspond.
    from echo_eval.judge.dialogue_waveform import acoustic_lag
    rng = random.Random(41)
    def signal(seed):
        generator = random.Random(seed)
        return [round(4800*math.sin(2*math.pi*f*i/16000))
                for f in [generator.randint(130,680) for _ in range(24)] for i in range(1600)]
    a,b = signal(11),signal(12)
    noise = [rng.randint(-2000,2000) for _ in range(len(a)//4+1)]
    bed = [x-y for x,y in zip(noise,noise[1:]) for _ in range(4)]
    _write(tmp_path/"question.wav",[x+y for x,y in zip(a,bed)])
    _write(tmp_path/"microphone.wav",[0]*5120 + [x+y for x,y in zip(b,bed)] + [0]*20000)
    lag,peak,spectral = acoustic_lag(tmp_path,0,240)
    assert lag == 320 and peak >= .3 and spectral < .25
    timing = turn_timing(tmp_path,dict(question_playback_completed=True,noise_mix={"kind":"vacuum-cleaner"}),[])
    assert "频谱" in timing["acoustic_reason"] and not timing.get("pcm_verified")


@pytest.mark.parametrize("outputs,reason", [([900,1600],"重叠"),([5400],"早于")])
def test_verified_clock_vetoes_conflicts_without_replacing_onset(tmp_path,outputs,reason):
    wake = dict(request_id="r", generation=3, session_id="s", run="boot")
    events = [dict(wake,event="TTS_FIRST_OUTPUT",request_turn="u",record_seq=i+1,output_epoch=i+2,
                   time=datetime.fromtimestamp(t/1000,timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f %z"))
              for i,t in enumerate(outputs)]
    meta = dict(_capture(tmp_path),turn=1,match_status="matched",asr_turn="u",asr_text="错",
                tts_first_output=True,wake_event=wake,question_device_start_ms=320,
                mic_start_device_bounds_ms=[0,0],playback_end_confirmed=True,
                attribution={"outputs":[dict(e,source_turn=1,output_ms=t) for e,t in zip(events,outputs)]})
    result = turn_timing(tmp_path,meta,events)
    assert result["first_audio_ms"] is None and reason in result["acoustic_reason"]
    assert not result.get("linked_clip_end_ms")


def test_poor_single_final_can_only_corroborate_acoustic_onset(tmp_path):
    wake = dict(request_id="r", generation=3, session_id="s", run="boot")
    events = [dict(wake,event="ASR_FINAL",turn="u",complete=True,text="错"),
              dict(wake,event="TTS_FIRST_OUTPUT",request_turn="u",record_seq=2,output_epoch=3)]
    meta = dict(_capture(tmp_path),wake_event=wake)
    result = turn_timing(tmp_path,meta,events)
    assert result["first_audio_ms"]==1080 and result["asr_first_ms"] is None
    assert not result.get("acoustic_clip_ready") and not result.get("linked_clip_end_ms")
    assert turn_timing(tmp_path,meta,[dict(events[0],turn="other"),events[1]])["first_audio_ms"] is None
