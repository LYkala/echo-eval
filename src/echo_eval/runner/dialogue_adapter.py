"""One local acoustic turn. No ADB, device logs, grading or device verdicts."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import re
import sys
import time
import wave
from contextlib import contextmanager
from pathlib import Path
from typing import ContextManager, Protocol

from echo_eval.runner.pcm_microphone import ReplyLevels


# Keep a pause inside an answer. The recorded interval remains a candidate for
# offline analysis, even when an uninterrupted quiet tail is observed here.
TAIL_SECONDS = 2.5


class DialogueAdapter(Protocol):
    """Trusted implementations run locally. Only confirmed, synchronous playback returns True."""

    def wake(self, wav: bytes | None) -> None: ...
    def record(self, path: Path) -> ContextManager[ReplyLevels | None]: ...
    def play(self, wav: bytes) -> bool: ...


class WindowsSoundCard:
    """Reuse the Agent's default Windows microphone and speaker."""

    def wake(self, wav):
        if wav is not None:
            self.play(wav)

    @contextmanager
    def record(self, path):
        from echo_eval.runner.voice_capture import WindowsMicrophone
        with WindowsMicrophone(path) as mic:
            if getattr(mic, "rate", None) not in (None, 16000, 24000, 48000):
                raise RuntimeError("默认麦克风采样率不受支持，请改用 16、24 或 48 kHz")
            yield getattr(mic, "levels", None)

    def play(self, wav):
        import winsound
        winsound.PlaySound(wav, winsound.SND_MEMORY | winsound.SND_NODEFAULT)
        return True


def _local(path: Path) -> Path:
    path = path.absolute()
    if (path.drive.startswith("\\\\") or any(":" in p or '"' in p for p in path.parts[1:])
            or path.is_symlink() or path.resolve() != path):
        raise ValueError("请使用本地普通路径，不经过共享目录、链接或目录联接")
    return path


def _audio(path, seconds):
    path = _local(path)
    if not path.is_file() or path.stat().st_size > 24 * 1024 * 1024:
        raise ValueError(f"{path.name} 不存在或超过 24 MiB")
    data = path.read_bytes()
    try:
        with wave.open(io.BytesIO(data), "rb") as wav:
            rate, frames = wav.getframerate(), wav.getnframes()
            if (rate not in (16000, 24000, 48000) or wav.getsampwidth() != 2 or wav.getnchannels() != 1
                    or not 0 < frames <= seconds * rate or len(wav.readframes(frames)) != frames * 2):
                raise wave.Error()
    except (wave.Error, EOFError, RuntimeError, OverflowError):
        raise ValueError(f"{path.name} 须为完整的单声道 PCM16 WAV，16、24 或 48 kHz，最长 {seconds} 秒") from None
    return data, frames * 1000 // rate


def _manifest_row(args, question, duration):
    if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", args.case_id)
            or re.fullmatch(r"CON|AUX|NUL|PRN|COM[0-9]|LPT[0-9]", args.case_id, re.I)
            or not 1 <= args.turn <= 999999):
        raise ValueError("用例 ID 或轮次无效")
    if not 3 <= args.observe <= 180 or not 0 <= args.wake_delay <= 30:
        raise ValueError("观察时间须为 3–180 秒，唤醒后等待须为 0–30 秒")
    if args.max_observe is not None and not args.observe <= args.max_observe <= 180:
        raise ValueError("最长观察时间应不短于观察时间，且不超过 180 秒")
    row = dict(case_id=args.case_id, turn=args.turn, played=False, mixed=args.mixed, interrupted=True,
               capture_status="failed", reply_end="unknown")
    start, end = args.speech_onset_ms, args.speech_offset_ms
    if args.mixed or start is not None or end is not None:
        if start is None or end is None or not 0 <= start < end <= duration:
            raise ValueError("请同时标注问句文件中的人声起止毫秒，混噪时必填")
        row.update(speech_onset_ms=start, speech_offset_ms=end)
    if args.mixed:
        row["mixed_sha256"] = hashlib.sha256(question).hexdigest()
    for key in ("expected_text", "expected_answer"):
        value = getattr(args, key)
        if value is not None:
            value = value.strip()
            if not 1 <= len(value) <= 4096 or "\0" in value:
                raise ValueError("参考文本应为 1–4096 个有效字符")
            value.encode("utf-8")
            row[key] = value
    if "expected_answer" in row and "expected_text" not in row:
        raise ValueError("提供参考答案时请同时提供参考问句")
    return row


def _observe(meter, floor, minimum, maximum):
    """Use actual elapsed time for the deadline, not the number of audio buffers."""
    if floor is None:
        time.sleep(minimum)
        return minimum, "fixed_fallback", None
    # Skip the buffer straddling the end of synchronous playback.
    mark = meter.mark() + 1
    start = time.monotonic()
    time.sleep(minimum)
    while True:
        quiet = meter.activity_tail(mark, floor)
        elapsed = time.monotonic() - start
        if quiet is None or quiet >= TAIL_SECONDS:
            return elapsed, "quiet_tail" if quiet is not None else "no_activity", quiet
        if elapsed >= maximum - 1e-6:
            return elapsed, "active_at_limit", quiet
        time.sleep(min(.1, maximum - elapsed))


def _input_report(wav, pre_roll):
    """Report raw mic levels. Never measure clipping on the high-passed signal."""
    with wave.open(io.BytesIO(wav), "rb") as reader:
        samples = memoryview(reader.readframes(reader.getnframes())).cast("h")
        before = samples[:round(reader.getframerate() * pre_roll)]
    rms = math.sqrt(sum(x*x for x in before) / len(before))
    peak = max(max(samples), -min(samples))
    clipped = sum(1 for x in samples if x == -32768 or x == 32767)
    return dict(pre_roll_ms=round(pre_roll * 1000),
                baseline_dbfs=round(20*math.log10(rms / 32768), 2) if rms else None,
                peak_pcm=peak, clipped_samples=clipped, clipped_fraction=clipped / len(samples))


def capture_once(args, adapter: DialogueAdapter):
    question, duration = _audio(args.question, 32)
    wake = _audio(args.wake, 32)[0] if args.wake else None
    row = _manifest_row(args, question, duration)
    root = _local(args.output)
    root.mkdir()  # Exclusive. Never replace an existing run, even after an interruption.
    folder = root / args.case_id / f"turn-{args.turn}"
    folder.mkdir(parents=True)
    (folder / "question.wav").write_bytes(question)
    mic = folder / "microphone.wav"
    maximum = args.max_observe if args.max_observe is not None else args.observe
    details = dict(observe_seconds=args.observe, max_observe_seconds=maximum)
    try:
        adapter.wake(wake)
        if wake is not None:
            time.sleep(args.wake_delay)
        with adapter.record(mic) as meter:
            live = isinstance(meter, ReplyLevels)
            pre_roll = .85 if live else .35
            if live:
                row["pre_roll_ms"] = 850
            time.sleep(pre_roll)
            floor = meter.ambient_floor() if live else None
            details["activity_floor_rms"] = floor
            if floor is None and maximum > args.observe:
                print("实时音量不可用或环境基线不稳定，已回退至固定观察时间。", file=sys.stderr)
            if adapter.play(question) is not True:
                raise RuntimeError("未确认问句完整播放")
            row["played"] = True
            observed, reason, quiet = _observe(meter, floor, args.observe, maximum)
            details.update(observed_ms=round(observed * 1000), stop_reason=reason,
                           tail_quiet_ms=None if quiet is None else round(quiet * 1000))
        audio, recorded = _audio(mic, 300)
        # Allow one PCM block of jitter, but never silently accept a lost response window.
        if recorded < duration + round((pre_roll + observed) * 1000) - 100:
            raise RuntimeError("录音短于本轮播放及观察窗口，请检查麦克风")
        details.update(_input_report(audio, pre_roll))
        if not details["peak_pcm"]:
            raise RuntimeError("问句播出但整轮录音均为数字静音，请检查麦克风通道、静音设置和增益")
        if details["clipped_samples"]:
            print("现场录音有满幅样本，请检查输入增益和削波。", file=sys.stderr)
        if reason == "active_at_limit":
            row["capture_status"] = "truncated"
            print("观察时间达到上限，未获得足够尾部静音。已标记可能截断，请回听。", file=sys.stderr)
        else:
            row.update(capture_status="complete", interrupted=False)
    finally:
        # Publish only after closing the input stream. A partial reply can still provide onset evidence.
        pending = root / "manifest.tmp"
        pending.write_text(json.dumps([row], ensure_ascii=False, indent=2), encoding="utf-8")
        pending.replace(root / "manifest.json")
        details.update(capture_status=row["capture_status"], reply_end=row["reply_end"])
        try:
            (folder / "capture.json").write_text(json.dumps(details, indent=2), encoding="utf-8")
        except OSError:
            print("采集诊断文件写入失败，已保留采集清单。", file=sys.stderr)
    return row


def main(argv=None, *, adapter=None):
    parser = argparse.ArgumentParser(description="单轮本机声卡采集，生成无设备日志的离线评测清单", allow_abbrev=False)
    parser.add_argument("--question", type=Path, required=True, help="实际播放的本地问句 WAV")
    parser.add_argument("--output", type=Path, required=True, help="全新采集目录，父目录须已存在")
    parser.add_argument("--wake", type=Path, help="可选唤醒 WAV，省略时请事先唤醒设备")
    parser.add_argument("--wake-delay", type=float, default=1, help="唤醒音结束后的等待秒数，默认 1")
    parser.add_argument("--observe", type=float, default=12, help="问句播完后至少录音的秒数，默认 12")
    parser.add_argument("--max-observe", type=float, help="启用动态延长，观察上限 180 秒。省略时固定时长")
    parser.add_argument("--case-id", default="demo")
    parser.add_argument("--turn", type=int, default=1)
    parser.add_argument("--mixed", action="store_true", help="实际播放文件已经混噪，须提供人声起止毫秒")
    parser.add_argument("--speech-onset-ms", type=int)
    parser.add_argument("--speech-offset-ms", type=int)
    parser.add_argument("--expected-text", help="可选参考问句")
    parser.add_argument("--expected-answer", help="可选参考答案，须同时提供参考问句")
    args = parser.parse_args(argv)
    try:
        if adapter is None:
            if sys.platform != "win32":
                raise RuntimeError("默认声卡采集仅支持 Windows")
            from echo_eval.runner.pc2_local import voice_serial_lock
            with voice_serial_lock("local-default-soundcard"):
                capture_once(args, WindowsSoundCard())
        else:
            capture_once(args, adapter)
    except KeyboardInterrupt:
        print("采集已中断，已播状态以清单为准。", file=sys.stderr)
        return 130
    except (OSError, RuntimeError, ValueError, wave.Error, EOFError) as exc:
        print(f"声卡采集未完成：{exc}", file=sys.stderr)
        return 2
    print(f"已保存问句、现场录音和清单至 {args.output}。请回听确认设备回复。")
    return 0
