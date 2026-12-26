"""Bounded PCM cross-check for missing dialogue question marks, including overlapping speech."""
from array import array
import math
from operator import mul
import sys
import wave


def _pcm(path, limit, read_ms=None):
    with wave.open(str(path), "rb") as stream:
        rate = stream.getframerate()
        if (stream.getsampwidth() != 2 or stream.getnchannels() != 1
                or rate not in (16000, 24000, 48000) or stream.getnframes() > limit * rate):
            raise ValueError("需要长度受限的单声道 PCM16")
        data = array("h")
        frames = stream.getnframes()
        if read_ms is not None:
            frames = min(frames, math.ceil(read_ms*rate/1000))
        data.frombytes(stream.readframes(frames))
        if len(data) != frames:
            raise ValueError("录音不完整")
        if sys.byteorder != "little":
            data.byteswap()
    # Same 4 kHz time base for 16/24 kHz material and recordings. Suppress rumble.
    block = rate // 4000
    bins = [sum(data[i:i+block]) for i in range(0, len(data)-block+1, block)]
    return [b-a for a, b in zip(bins, bins[1:])]


def _peak(ref, mic, lo, hi):
    # Predicted device time only limits the search. Locate each speech section
    # independently, then verify the best and competing peaks at full resolution.
    dot = getattr(math, "sumprod", None) or (lambda a, b: sum(map(mul, a, b)))
    stride = max(1, len(ref)//1600)
    template = ref[::stride]
    if len(template) < 400:
        raise ValueError("问句有效语音过短")
    power = dot(template, template)
    if power == 0:
        raise ValueError("问句无声音")
    def score(i, step, samples, energy):
        y = mic[i:i+len(ref):step]
        return abs(dot(samples, y)) / math.sqrt(max(1, energy * dot(y, y)))
    scores = [score(i, stride, template, power) for i in range(lo, hi+1)]
    lag = lo + scores.index(max(scores))
    other = max((i for i in range(lo, hi+1) if abs(i-lag)>400),
                key=lambda i: scores[i-lo], default=None)
    power = dot(ref, ref)
    peak = score(lag, 1, ref, power)
    rival = score(other, 1, ref, power) if other is not None else 0
    if peak < .09 or peak < 2*rival:
        raise ValueError("波形相关峰过弱或多处匹配")
    return lag, peak


def locate(media, meta):
    bounds = meta.get("mic_start_device_bounds_ms")
    start, end = meta.get("speech_onset_ms"), meta.get("speech_offset_ms")
    stamp = meta.get("question_device_start_ms")
    if (not isinstance(bounds, (list, tuple)) or len(bounds) != 2
            or not all(type(x) in (int, float) and math.isfinite(x) for x in (*bounds, stamp))
            or not 0 <= bounds[1]-bounds[0] <= 250):
        raise ValueError("缺少可靠的设备校时")
    start, end = float(start), float(end)
    if not 0 <= start < end <= 30000:
        raise ValueError("问句标注无效")
    expected = stamp-sum(bounds)/2
    ref = _pcm(media/"question.wav", 32)
    if not -500 <= expected <= 240000:
        raise ValueError("预计问句起点超出录音范围")
    mic = _pcm(media/"microphone.wav", 240, expected+501+len(ref)/4)
    lo = max(0, math.ceil(4*(expected-500)))
    hi = min(len(mic)-len(ref), math.floor(4*(expected+500)))
    if hi < lo or end*4 > len(ref)+4:
        raise ValueError("素材超出录音或标注范围")
    left, right = round(start*4), min(len(ref), round(end*4))
    width = round(.4*(right-left))
    peaks = []
    for a,b in ((left,left+width), (right-width,right), (left,right)):
        pos, score = _peak(ref[a:b], mic, lo+a, hi+a)
        peaks.append(((pos-a)/4, score))
    lag = peaks[-1][0]
    if any(abs(p-lag) > 10 for p,_ in peaks):
        raise ValueError("问句首尾定位不一致")
    return dict(lag_ms=lag, min_peak=round(min(s for _,s in peaks), 4),
                question_onset_ms=round(lag+start), question_tail_ms=round(lag+end))
