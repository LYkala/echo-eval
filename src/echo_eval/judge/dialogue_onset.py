"""Conservative checks for the first audible phrase without playback events."""
from array import array
from math import sqrt
from operator import mul
import sys
import wave

from echo_eval.judge.voice_first_sound import quantile


def _pitch(frame):
    """Find a repeating, non-sinusoidal cycle in a 40 ms, 4 kHz frame."""
    # Differencing removes DC and reduces low-frequency room rumble. A single
    # tone satisfies a second-order recurrence even if its amplitude is high.
    x = [b - a for a, b in zip(frame, frame[1:])]
    energy = sum(v * v for v in x[1:-1])
    if not energy:
        return None
    adjacent = [a + b for a, b in zip(x, x[2:])]
    scale = sum(map(mul, adjacent, x[1:-1])) / energy
    if sum((v - scale * u) ** 2 for v, u in zip(adjacent, x[1:-1])) < .04 * energy:
        return None
    # The earliest strong autocorrelation peak corresponds to a fundamental
    # between 80 and 400 Hz. Reject aperiodic noise, irrespective of volume.
    scores = []
    for lag in range(9, 52):
        a, b = x[:-lag], x[lag:]
        norm = sqrt(sum(map(mul, a, a)) * sum(map(mul, b, b)))
        scores.append(sum(map(mul, a, b)) / norm if norm else 0.)
    return next((i for i, (a, b, c) in enumerate(zip(scores, scores[1:], scores[2:]), 10)
                 if b >= .55 and a < b >= c), None)


def voiced_head(path, levels, gate, start, onset):
    """Require a clean separation and several pitched frames within the first sound."""
    i = onset // 10
    gap = levels[start // 10:i]
    if len(gap) < 18 or quantile(gap, .15) < 1 or max(gap[-15:]) >= gate:
        return False
    # Never allow a sustained earlier sound to be skipped in favour of a later one.
    if any(sum(v >= gate for v in gap[j:j+10]) >= 4 for j in range(len(gap))):
        return False
    head = levels[i:i+50]
    active = [v for v in head if v >= gate]
    if (len(active) < 32 or quantile(active, .9) < 3 * max(gate, quantile(active, .1))
            or any(max(head[k:k+8]) < gate for k in range(30))):
        return False
    with wave.open(str(path), "rb") as mic:
        rate = mic.getframerate()
        if mic.getnchannels() != 1 or mic.getsampwidth() != 2 or rate not in (16000, 24000, 48000):
            return False
        mic.setpos(rate * onset // 1000)
        raw = array("h", mic.readframes(rate // 2))
    if sys.byteorder != "little":
        raw.byteswap()
    block = rate // 4000
    pcm = [sum(raw[k:k+block]) for k in range(0, len(raw), block)]
    pitches = [_pitch(pcm[k:k+160]) for k in range(0, len(pcm)-159, 80)
               if min(head[k//40:k//40+4]) >= gate]
    voiced = [v for v in pitches if v is not None]
    return len(voiced) >= 5 and len(set(voiced)) >= 2
