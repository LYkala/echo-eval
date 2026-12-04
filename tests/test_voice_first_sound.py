import json
import math
import wave
from array import array

import pytest

from echo_eval.judge.voice_first_sound import analyze, confirm, estimate, played


def wav(path, levels):
    with wave.open(str(path), "wb") as w:
        w.setparams((1, 2, 8000, 0, "NONE", "PCM"))
        pcm = array("h", (round(level * math.sin(2*math.pi*i/16))
                          for level in levels for i in range(80)))
        w.writeframes(pcm.tobytes())


def sample(tmp_path, before=None):
    steps = tmp_path / "steps"
    steps.mkdir()
    question = [0]*20 + [250 + (i*271 % 3200) for i in range(80)] + [0]*30
    mic = [0]*400
    mic[100:230] = question
    mic[250:285] = [2400]*35
    if before:
        mic[before:before+10] = [900]*10
    wav(steps/"question.wav", question)
    wav(steps/"microphone.wav", mic)
    return dict(case_id="example", question_playback_completed=True, tts_first_output=True, actions=[
        dict(action="已确认唤醒，播放问句", pc_monotonic_ms=600, pc_wall_ms=20000),
        dict(action="已匹配正文首个播报输出，等待录音", pc_monotonic_ms=2100, pc_wall_ms=1000)])


def test_actual_word_bounds_and_signed_review(tmp_path):
    result = sample(tmp_path)
    auto = analyze(tmp_path, result)
    assert auto["status"] == "candidate"
    assert (auto["question_end_ms"], auto["reply_start_ms"], auto["latency_ms"]) == (2000, 2500, 500)
    request = dict(token=auto["recording"]["token"], question_end_ms=2000, reply_start_ms=1900)
    assert confirm(tmp_path, request, result)["latency_ms"] == -100
    for val in (-1, float("nan"), 5000, True):
        with pytest.raises(ValueError):
            confirm(tmp_path, dict(request, reply_start_ms=val), result)
    wav(tmp_path/"steps/microphone.wav", [100]*400)
    with pytest.raises(ValueError, match="变化"):
        confirm(tmp_path, request, result)
    assert json.loads((tmp_path/"first_sound_review.json").read_text())["latency_ms"] == -100


def test_silence_ambiguity_and_missing_log(tmp_path):
    result = sample(tmp_path)
    wav(tmp_path/"steps/microphone.wav", [0]*400)
    assert estimate(tmp_path, result)["status"] == "review"
    assert "latency_ms" not in estimate(tmp_path, result)
    assert not played(dict(question_playback_completed=False, actions=[dict(action="问句文件播放完毕")]))
    assert played(dict(actions=[dict(action="问句文件播放完毕，继续采集 S50 回复")]))
    assert estimate(tmp_path, dict(question_playback_completed=False))["status"] == "unavailable"


def test_duplicate_template_and_unlinked_reply(tmp_path):
    result = sample(tmp_path)
    assert "latency_ms" not in estimate(tmp_path, dict(result, tts_first_output=False))
    with wave.open(str(tmp_path/"steps/question.wav")) as w:
        q = w.readframes(w.getnframes())
    with wave.open(str(tmp_path/"steps/microphone.wav"), "wb") as w:
        w.setparams((1, 2, 8000, 0, "NONE", "PCM"))
        w.writeframes(q + bytes(3200) + q)
    assert "多个相似位置" in estimate(tmp_path, result)["reason"]
