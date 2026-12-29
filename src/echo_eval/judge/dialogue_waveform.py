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


def _peak(ref, mic, lo, hi, *, minimum=.09):
    # Predicted device time only limits the search. Locate each speech section
    # independently, then verify the best and competing peaks at full resolution.
    dot = getattr(math, "sumprod", None) or (lambda a, b: sum(map(mul, a, b)))
    # A narrow shortlist is cheap to check without decimation, which can
    # otherwise select a neighbouring echo in a strongly filtered room.
    stride = 1 if hi-lo <= 64 else max(1, len(ref)//1600)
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
    if peak < minimum or peak < 2*rival:
        raise ValueError("波形相关峰过弱或多处匹配")
    return lag, peak


def _sign_lags(samples, recording, limit):
    """Shortlist offsets without a device clock. Verify amplitudes separately.

    One bit per 4 kHz first difference keeps a full search affordable on the
    portable runtime. Padding and near-zero samples vote for neither polarity.
    """
    def bits(values, threshold):
        return int("".join("1" if v > threshold else "0" for v in reversed(values)), 2)

    n = len(samples)
    gate = math.sqrt(sum(x*x for x in samples)/n) * .12
    mask = bits([abs(v) for v in samples], gate)
    count = getattr(int, "bit_count", lambda x: bin(x).count("1"))
    active = count(mask)
    if active < 360:
        raise ValueError("有效问句波形过短")
    sign = bits(samples, 0)
    # Bound the integer size even for recordings with a long reply.
    scores = []
    for i in range(0, limit+1, 8192):
        chunk = bits(recording[i:i+n+8192], 0)
        scores.extend(abs(active - 2*count(((chunk >> j) ^ sign) & mask))
                      for j in range(min(8192, limit+1-i)))
    best = scores.index(max(scores))
    rival = max((i for i in range(len(scores)) if abs(i-best) > 400),
                key=scores.__getitem__, default=None)
    return best, rival


def _spectral_match(ref, mic):
    """Compare changing speech spectra, independent of gain and room colour.

    A shared noise track (e.g. a vacuum cleaner) can reproduce both PCM
    peaks for a different question. Subtract frame and frequency means so
    neither AGC nor stationary interference can dominate this check.
    """
    window = [.5-.5*math.cos(2*math.pi*i/128) for i in range(128)]
    coeff = [2*math.cos(2*math.pi*i/128) for i in range(3,27)]
    def features(values):
        rows = []
        # 32 ms Hann windows, normally 20 ms apart. Bound long prompts.
        for i in range(0,len(values)-127,max(80,len(values)//400)):
            samples = [x*w for x,w in zip(values[i:i+128],window)]
            row = []
            for c in coeff:
                u = v = 0.
                for x in samples:
                    u,v = x+c*u-v,u
                row.append(math.log1p(u*u+v*v-c*u*v))
            avg = sum(row)/len(row)
            rows.append([x-avg for x in row])
        means = [sum(column)/len(rows) for column in zip(*rows)]
        return [x-m for row in rows for x,m in zip(row,means)]
    a,b = features(ref),features(mic)
    return sum(x*y for x,y in zip(a,b))/math.sqrt(max(1.,sum(x*x for x in a)*sum(x*x for x in b)))


def acoustic_lag(media, first, last):
    """Align actual playback to the microphone, independently at both ends.

    This fallback uses neither RMS modulation (weak for stationary mixtures)
    nor SDK timestamps. A sign match alone never authorizes a measurement.
    """
    ref = _pcm(media/"question.wav", 32)
    mic = _pcm(media/"microphone.wav", 240)
    limit = len(mic)-len(ref)
    if limit < 0:
        raise ValueError("录音长度不足或超出独立波形定位范围")
    left, right = first*40, min(last*40, len(ref))
    width = min((right-left)*2//5, 12000)
    if width < 400:
        raise ValueError("问句首尾可核验波形不足")
    peaks = []
    for offset in (left, right-width):
        section = ref[offset:offset+width]
        best, rival = _sign_lags(section, mic[offset:], limit)
        def verify(lag):
            return _peak(section, mic, offset+max(0, lag-24), offset+min(limit, lag+24), minimum=0)
        pos, score = verify(best)
        if rival is not None:
            _, other = verify(rival)
            if score < 1.6*other:
                raise ValueError("录音中多处匹配同一问句")
        peaks.append((pos-offset, score))
    mismatch = abs(peaks[0][0]-peaks[1][0])
    if 8*4 < mismatch <= 32*4:
        # Reflections can outrank the direct path in the sign shortlist.
        # Only replace a peak with a *stronger* full-precision match.
        for index,offset in enumerate((left,right-width)):
            other = peaks[1-index][0]
            pos,score = _peak(ref[offset:offset+width],mic,offset+max(0,other-32),
                              offset+min(limit,other+32),minimum=0)
            if score > peaks[index][1]:
                peaks[index] = pos-offset,score
    if abs(peaks[0][0]-peaks[1][0]) > 8*4:
        raise ValueError("录音中问句首尾波形偏移不一致")
    lag = round(sum(p for p,_ in peaks)/2)
    spectral = _spectral_match(ref[left:right], mic[lag+left:lag+right])
    return round(lag/4), min(s for _,s in peaks), spectral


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
