"""Report-only checks on the original microphone PCM, in microphone milliseconds."""
from __future__ import annotations

from collections import Counter
import hashlib
import math
from operator import mul
from pathlib import Path
import sys
import wave

from echo_eval.judge.dialogue_recording import disrupted, reliable_alignment
from echo_eval.judge.voice_first_sound import HOP_MS, align_question, quantile, speech_bounds


MESSAGES = {
    "silent_input": ("整段数字静音", "检查录音输入、权限和静音开关"),
    "dropout": ("连续数字静音，疑似断流", "复听静音前后，核对录音中断或静音门限"),
    "clipping": ("输入触顶，疑似削波", "复听失真，核对麦克风增益和播放音量"),
    "low_contrast": ("问句与底噪电平接近", "核对播放音量、麦克风摆位与背景声"),
    "overlap": ("问句停顿中有额外声音", "复听该时段，排查混响、其他人声或设备抢答"),
    "echo": ("问句尾部波形疑似重复", "复听问句尾和重复段，检查回声或重复播放"),
    "multiple": ("观察窗含多段声音", "复听各段间隔，核对续播、干扰或其他说话人"),
    "interference": ("观察窗有干扰迹象", "复听背景声、瞬态声和问句音量"),
    "quiet": ("观察窗未检出持续回复", "核对等待时长、设备外放和收音"),
    "unverified_output": ("有首播记录，未确认回复声", "复听录音，核对设备播放、外放和收音"),
}
_INVALID = (OSError, ValueError, EOFError, RuntimeError, wave.Error, OverflowError)
_dot = getattr(math, "sumprod", None) or (lambda a, b: sum(map(mul, a, b)))


def _media(directory):
    root = Path(directory)
    return root / "steps" if (root / "steps").is_dir() else root


def _audio(path, limit, mix=None):
    if (not path.is_file() or path.is_symlink() or path.resolve() != path.absolute()
            or path.stat().st_size > 24 * 1024 * 1024):
        raise ValueError("音频文件不可用")
    with path.open("rb") as source:
        if mix is not None:
            digest = mix.get("mixedSha256") if isinstance(mix, dict) else None
            if not isinstance(digest, str) or hashlib.sha256(source.read()).hexdigest() != digest.lower():
                raise ValueError("混噪问句摘要未通过核验")
            source.seek(0)
        with wave.open(source, "rb") as audio:
            rate, frames = audio.getframerate(), audio.getnframes()
            if (audio.getnchannels() != 1 or audio.getsampwidth() != 2 or not 8000 <= rate <= 96000
                    or not 0 < frames <= rate * limit):
                raise ValueError("录音格式或时长不支持")
            data = audio.readframes(frames)
            if len(data) != 2 * frames:
                raise ValueError("录音数据不完整")
    pcm = memoryview(data).cast("h")
    if sys.byteorder != "little":
        from array import array
        pcm = array("h", pcm)
        pcm.byteswap()
    return pcm, rate


def _frames(pcm, rate):
    for i in range((len(pcm) * 100 + rate - 1) // rate):
        yield pcm[i * rate // 100:(i + 1) * rate // 100]


def _levels(pcm, rate):
    return [math.sqrt(_dot(frame, frame) / len(frame)) for frame in _frames(pcm, rate)]


def read_raw_levels(directory):
    """Return unfiltered 10 ms RMS in PCM16 units. Do not reuse across turns."""
    try:
        return _levels(*_audio(_media(directory) / "microphone.wav", 300))
    except _INVALID as exc:
        raise ValueError("无法读取麦克风录音") from exc


def _runs(flags):
    start = None
    for i, active in enumerate(flags):
        if active and start is None:
            start = i
        elif not active and start is not None:
            yield start, i
            start = None
    if start is not None:
        yield start, i + 1


def _dbfs(value):
    return 20 * math.log10(value / 32768)


def _input(report, pcm, rate, levels, flag):
    # Count only sample-aligned rails, before filtering. Avoid per-sample
    # Python work for the common case where the bytes never match either rail.
    rails = []
    for frame in _frames(pcm, rate):
        raw = bytes(frame)
        if sys.byteorder != "little" or b"\xff\x7f" in raw or b"\x00\x80" in raw:
            rails.append(sum(v in (-32768, 32767) for v in frame))
        else:
            rails.append(0)
    report["clipped_pct"] = round(100 * sum(rails) / len(pcm), 6)
    for a, b in _runs(n > 0 for n in rails):
        if sum(rails[a:b]) >= 3:
            flag("clipping", a, b)
    if not any(levels):
        flag("silent_input", 0, len(levels))
        return False
    for a, b in _runs(x == 0 for x in levels):
        if a and b - a >= 30:
            flag("dropout", a, b)
    return True


def _floor(levels, playback, meta):
    # A fresh capture reserves 350 ms before wake/playback. Never search a
    # response, wake prompt, or an annotated mixed lead-in for a quiet patch.
    if meta.get("barge") or meta.get("barge_output"):
        return None, "交叠采集，不能确认开头为独立底噪"
    extended = type(meta.get("pre_roll_ms")) is int and meta["pre_roll_ms"] == 850
    stop = min(80 if extended else 30, playback - 5)
    begin = 20 if extended else 5
    if stop - begin < 18:
        return None, "开播前有效底噪窗口不足 180 毫秒"
    # Some drivers fill an initial buffer with digital silence. Skip *only*
    # leading zeros, never discard quieter or louder in-window observations.
    while begin < stop and levels[begin] == 0:
        begin += 1
    sample = levels[begin:stop]
    if len(sample) < 18 or min(sample) < 1:
        return None, "开头含数字静音或电平过低，无法估算底噪"
    low, mid, high = (quantile(sample, q) for q in (.1, .5, .9))
    if high > 2.5 * low or max(sample) > 4 * mid:
        return None, "开播前电平波动过大，无法估算底噪"
    if mid >= 3276:
        return None, "开播前电平过高，请检查输入增益或其他声音"
    return mid, [begin * HOP_MS, stop * HOP_MS]


def _repeat(pcm, rate, levels, start, end, floor, flag):
    # Search for a distinctly modulated, attenuated copy of the last 240 ms.
    # An envelope match alone is too weak to mark a repeated sound.
    if end - start < 24:
        return
    template = levels[end - 24:end]
    peak = max(template)
    if peak < max(150, floor * 6) or quantile(template, .1) >= .6 * peak:
        return
    size = rate * 24 // 100
    stop = end * rate // 100
    stride = max(1, rate // 4000)
    ref = pcm[stop - size:stop:stride]
    energy = _dot(ref, ref)
    for i in range(end, min(len(levels) - 23, end + 101)):
        block = levels[i:i + 24]
        ratio = max(block) / peak
        if not .08 <= ratio <= 1.1 or max(block) < 4 * floor:
            continue
        if sum(abs(a * ratio - b) for a, b in zip(template, block)) > .18 * sum(block):
            continue
        begin = i * rate // 100
        repeated = pcm[begin:begin + size:stride]
        if (len(ref) == len(repeated) and energy
                and _dot(ref, repeated)**2 > .81 * energy * _dot(repeated, repeated)):
            flag("echo", i, i + 24)
            return


def _position(meta, timing, report, ref, ref_duration, levels):
    """Use validated timing when available. A fallback is for this report only."""
    mixed = report["mixed"]
    head, tail = timing.get("question_onset_ms"), timing.get("question_tail_ms")
    onset = meta.get("speech_onset_ms")
    if onset not in (None, "") and type(onset) in (int, float, str):
        onset = float(onset)
        if not 0 <= onset < ref_duration:
            return None
    elif mixed:
        return None
    else:
        onset = None
    if type(head) is int and type(tail) is int:
        if ((mixed and not timing.get("pcm_verified")) or not reliable_alignment(timing)
                or not 0 <= head < tail <= report["duration_ms"] or not any(ref)):
            return None
        if onset is None:
            # Keep the leading silence of an unmarked prompt out of the floor.
            onset = speech_bounds(ref)[0] * HOP_MS
        if head + 1 < onset:
            return None
        return head, tail, max(0, round(head - onset)), "timing"
    # Never override a weak or contradictory timing check. Bound the envelope
    # search and avoid using an interfering talker as a mixed-prompt anchor.
    if mixed or "alignment" in timing or "pcm_alignment" in timing or len(levels) > 3200:
        return None
    try:
        first, last = speech_bounds(ref)
        lag, score = align_question(ref, levels, first, last)
    except ValueError:
        return None
    if score < .75 or lag + last * HOP_MS > report["duration_ms"]:
        return None
    return lag + first * HOP_MS, lag + last * HOP_MS, lag, "envelope"


def _diagnose(media, meta, timing, report, pcm, rate, levels, flag):
    mixed = report["mixed"]
    if not meta.get("question_playback_completed") or meta.get("audio_import_issue"):
        report["reason"] = "问句播放或导入未确认，仅检查录音输入"
        return
    reference, ref_rate = _audio(media / "question.wav", 32, meta.get("noise_mix"))
    ref = _levels(reference, ref_rate)
    located = _position(meta, timing, report, ref, len(reference) * 1000 / ref_rate, levels)
    if not located:
        report["reason"] = "问句未可靠定位，仅检查录音输入"
        return
    head, tail, lag, source = located
    report.update(question_window_ms=[head, tail], alignment_source=source)
    playback = lag // HOP_MS
    first, last = (head + 9) // HOP_MS, tail // HOP_MS
    if last - first < 12:
        report["reason"] = "问句电平计量窗口过短"
        return
    prompt = levels[first:last]
    level = math.sqrt(_dot(prompt, prompt) / len(prompt))
    if not level:
        report["reason"] = "问句区间为数字静音"
        return
    report["question_dbfs"] = round(_dbfs(level), 2)
    floor, detail = _floor(levels, playback, meta)
    if floor is None:
        report["reason"] = detail
    else:
        contrast = _dbfs(level) - _dbfs(floor)
        report.update(noise_dbfs=round(_dbfs(floor), 2), contrast_db=round(contrast, 2),
                      noise_window_ms=detail)
        if contrast < 10:
            flag("low_contrast", first, last)
        if not mixed and contrast >= 10:
            _repeat(pcm, rate, levels, first, last, floor, flag)
            quiet = max(3, max(ref) * .015)
            for a, b in _runs(f < quiet for f in ref):
                left, right = playback + a + 6, playback + b - 5
                if first <= left < right <= last:
                    for i, j in _runs(x >= max(6 * floor, .25 * level) for x in levels[left:right]):
                        if j - i >= 10:
                            flag("overlap", left + i, left + j)
    suffix = timing.get("question_suffix_ms", 0)
    if type(suffix) is not int or suffix < 0:
        return
    after = (tail + suffix + 9) // HOP_MS
    if mixed:
        after = max(after, math.ceil(lag / HOP_MS + len(reference) * 100 / ref_rate))
    if after >= len(levels):
        return
    risk = timing.get("recording_risk")
    if risk in ("multiple", "interference"):
        flag(risk, after, len(levels))
    elif (not disrupted(meta) and timing.get("first_audio_ms") is None
          and not report["events"] and len(levels) - after >= 300):
        if (meta.get("match_status") == "matched" and meta.get("tts_first_output")
                and timing.get("recording_status") != "speech"):
            flag("unverified_output", after, len(levels))
        elif timing.get("recording_status") == "no_speech":
            flag("quiet", after, len(levels))


def inspect_environment(directory, meta, timing, *, raw_levels=None):
    """Measure the recorded input only. The caller owns all scoring decisions."""
    report = dict(version=1, status="unavailable", noise_dbfs=None, question_dbfs=None,
                  contrast_db=None, clipped_pct=None, mixed=False, reason="", events=[])
    try:
        report["mixed"] = meta.get("noise_mix") is not None
        media = _media(directory)
        pcm, rate = _audio(media / "microphone.wav", 300)
        duration = report["duration_ms"] = math.ceil(len(pcm) * 1000 / rate)
        levels = raw_levels if raw_levels is not None else _levels(pcm, rate)
        if (len(levels) != math.ceil(duration / HOP_MS)
                or any(type(v) not in (float, int) or not 0 <= v <= 32768 for v in levels)):
            raise ValueError("电平窗口无效")
        def flag(code, start, end):
            # Retain the first occurrence per category for bounded report size.
            if any(event["code"] == code for event in report["events"]):
                return
            label, advice = MESSAGES[code]
            report["events"].append(dict(code=code, label=label, advice=advice,
                                         start_ms=start * HOP_MS, end_ms=min(duration, end * HOP_MS)))
        if _input(report, pcm, rate, levels, flag):
            try:
                _diagnose(media, meta, timing, report, pcm, rate, levels, flag)
            except _INVALID:
                report["reason"] = "问句文件或混噪摘要不可用，仅检查录音输入"
        report["events"].sort(key=lambda e: e["start_ms"])
        report["status"] = "warning" if report["events"] else ("partial" if report["reason"] else "ok")
    except MemoryError:
        raise
    except Exception:
        report["reason"] = "录音或定位信息不可用，环境检查未完成"
    return report


def aggregate(records):
    """Count each issue once per analyzed turn, with a fixed first valid floor."""
    turns = [record.get("environment") for record in records if record.get("played")]
    if not turns:
        return None
    states, issues = Counter(), Counter()
    floors = []
    for r in turns:
        if (not isinstance(r, dict) or r.get("version") != 1
                or r.get("status") not in ("ok", "warning", "partial", "unavailable")
                or not isinstance(r.get("events"), list)):
            return None
        states[r["status"]] += 1
        issues.update({item["code"] for item in r["events"] if isinstance(item, dict)
                       and isinstance(item.get("code"), str) and item["code"] in MESSAGES})
        floor = r.get("noise_dbfs")
        if r["status"] != "unavailable" and type(floor) in (float, int) and -160 <= floor <= 0:
            floors.append(floor)
    return dict(version=1, played=len(turns), analyzed=len(turns) - states["unavailable"],
                warning=states["warning"], partial=states["partial"], unavailable=states["unavailable"],
                baseline_dbfs=floors[0] if floors else None, noise_rise=sum(x - floors[0] >= 6 for x in floors),
                baseline_count=len(floors), issues=dict(issues))
