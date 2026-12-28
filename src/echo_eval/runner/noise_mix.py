"""Deterministic PCM16 mixing. No extra binary dependencies on portable Windows."""
import math
import sys
import wave
from array import array


def read_pcm(path, *, noise=False):
    with wave.open(str(path), "rb") as f:
        rate = f.getframerate()
        if (f.getnchannels() != 1 or f.getsampwidth() != 2 or rate not in (16000, 24000)
                or (noise and rate != 16000) or not 0 < f.getnframes() <= 300 * rate):
            raise ValueError("请使用 5 分钟以内、16 或 24 kHz 的单声道 PCM16 音频")
        data = array("h", f.readframes(f.getnframes()))
        if len(data) != f.getnframes():
            raise ValueError("音频不完整")
        if sys.byteorder != "little":
            data.byteswap()
        return data, rate


def background(noise, frames, rate):
    # Preserve the original English 24 kHz speech and its annotations. Interpolate
    # only the 16 kHz background, in groups of 2 input to 3 output samples.
    if rate == 16000:
        return (noise * math.ceil(frames / len(noise)))[:frames]
    length = (frames + 2) // 3 * 2 + 1
    raw = noise * math.ceil(length / len(noise))
    out = array("h")
    for i in range(0, length - 1, 2):
        a, b, c = raw[i], raw[i + 1], raw[i + 2]
        out.extend((a, round((a + 2*b) / 3), round((2*b + c) / 3)))
    return out[:frames]


def speech_region(meta, frames, rate):
    start, end = meta.get("speechOnsetMs"), meta.get("speechOffsetMs")
    if start in ("", None) or end in ("", None):
        return 0, frames, "whole_recording"
    try:
        left, right = (round(float(v) * rate / 1000) for v in (start, end))
    except (ValueError, TypeError, OverflowError):
        raise ValueError("问句时间标注格式错误") from None
    if not 0 <= left < right <= frames:
        raise ValueError("问句时间标注越界")
    return left, right, "annotated_speech"


def mix(source, output, noise, meta, snr):
    speech, rate = read_pcm(source)
    lo, hi, region = speech_region(meta, len(speech), rate)
    bed = background(noise, len(speech), rate)
    voice_energy = sum(x*x for x in speech[lo:hi])
    ambient_energy = sum(x*x for x in bed[lo:hi])
    if not voice_energy or not ambient_energy:
        raise ValueError("问句或干扰音在计量区间为静音")
    ratio = math.sqrt(voice_energy / ambient_energy) * 10 ** (-snr / 20)
    # Same conservative peak bound as VoxTest. Always attenuate both sources
    # together. Preserve this gain in the report for loudness comparisons.
    gain = min(1.0, 32767 / (max(map(abs, speech)) + ratio * max(map(abs, bed))))
    scaled = ratio * gain
    mixed = array("h", (round(x*gain + y*scaled) for x, y in zip(speech, bed)))
    residual = sum((m - x*gain)**2 for x, m in zip(speech[lo:hi], mixed[lo:hi]))
    if not residual:
        raise ValueError("噪声低于量化精度")
    measured = 10 * math.log10(voice_energy * gain**2 / residual)
    if abs(measured - snr) > 0.1:
        raise ValueError("合成信噪比误差超过 0.1 dB，请检查素材电平")
    if sys.byteorder != "little":
        mixed.byteswap()
    with wave.open(str(output), "wb") as f:
        f.setparams((1, 2, rate, 0, "NONE", ""))
        f.writeframes(mixed.tobytes())
    return dict(measuredSnrDb=round(measured, 3), region=region, noiseGain=ratio,
                mixGain=gain, gainDb=round(20*math.log10(gain), 3), sampleRate=rate)
