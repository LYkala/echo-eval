"""Case-level review video. All timing here is independent of scoring."""
from __future__ import annotations

import bisect
import json
import shutil
import subprocess
import threading
import time
import wave
from contextlib import contextmanager
from pathlib import Path

from echo_eval.capture.scrcpy_record import (
    start_scrcpy_record, stop_scrcpy_record, wait_scrcpy_record, wait_scrcpy_started,
)
from echo_eval.config import load_config
from echo_eval.device.logs import write_json


def clock_ms():
    return time.monotonic_ns() // 1_000_000


def observe_writes(file, samples, stop):
    previous = 0
    while not stop.wait(0.04):
        try:
            size = file.stat().st_size
        except OSError:
            continue
        if size > previous:
            samples.append((size, clock_ms()))
            previous = size


def packet_zero(file, samples, ffprobe, launch):
    """Latest packet visible at each file write gives an upper estimate of video zero."""
    if not ffprobe or not samples:
        return {}
    cmd = [ffprobe, "-v", "error", "-select_streams", "v:0", "-show_packets",
           "-show_entries", "packet=pos,pts_time:stream=start_time", "-of", "json", str(file)]
    data = json.loads(subprocess.check_output(cmd, timeout=12, stderr=subprocess.DEVNULL))
    stream_start = float(data["streams"][0]["start_time"])
    packets = sorted((int(p["pos"]), (float(p["pts_time"])-stream_start)*1000) for p in data["packets"]
                     if p.get("pos") not in (None,"N/A") and p.get("pts_time") not in (None,"N/A"))
    positions = [pos for pos, pts in packets]
    zeros = []
    for size, observed in samples:
        index = bisect.bisect_left(positions, size) - 1
        if index >= 0:
            estimate = observed - packets[index][1]
            if estimate >= launch:
                zeros.append(estimate)
    if not zeros:
        return {}
    return dict(estimated_zero_ms=round(min(zeros)), alignment="video_packet_arrival_estimate",
                packet_observations=len(zeros), arrival_spread_ms=round(max(zeros)-min(zeros)))


def wav_tracks(folder, zero_ms):
    tracks = []
    missing = []
    for steps in sorted(p for p in folder.glob("**/steps") if p.is_dir()):
        wav = steps/"microphone.wav"
        try:
            lo, hi = json.loads(wav.with_name("microphone-clock.json").read_bytes())
            if not 0 <= lo <= hi:
                raise ValueError("invalid microphone clock")
            with wave.open(str(wav), "rb") as stream:
                frames = stream.getnframes()
                if not frames:
                    raise ValueError("empty microphone WAV")
                duration = frames / stream.getframerate()
            offset = round((lo + hi) / 2 - zero_ms)
            tracks.append(dict(file=wav.relative_to(folder).as_posix(), offset_ms=offset,
                               duration_ms=round(duration * 1000)))
        except (OSError, ValueError, TypeError, wave.Error, EOFError) as exc:
            missing.append(dict(file=wav.relative_to(folder).as_posix(), error=str(exc)))
    return sorted(tracks, key=lambda t: t["offset_ms"]), missing


def mux(folder, tracks, duration_ms, ffmpeg):
    if not tracks:
        raise ValueError("没有可定位的麦克风录音")
    cmd = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(folder/"screen.mp4")]
    filters = []
    labels = []
    for index, track in enumerate(tracks, 1):
        cmd.extend(["-i", str(folder/track["file"])])
        offset = track["offset_ms"]
        # Keep genuine gaps between turns; align even if the estimated zero is late.
        shift = f"adelay={offset}:all=1" if offset >= 0 else f"atrim=start={-offset/1000:.3f},asetpts=PTS-STARTPTS"
        filters.append(f"[{index}:a]{shift}[a{index}]")
        labels.append(f"[a{index}]")
    length = max(duration_ms, max(t["offset_ms"] + t["duration_ms"] for t in tracks))
    filters.append("".join(labels) + f"amix=inputs={len(tracks)}:normalize=0,apad=whole_dur={length/1000:.3f}[mix]")
    temp = folder/"capture.partial.mp4"
    cmd += ["-filter_complex", ";".join(filters), "-map", "0:v:0", "-map", "[mix]",
            "-c:v", "copy", "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", str(temp)]
    try:
        result = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                timeout=max(20, min(120, 15 + length/1000)), check=False)
        if result.returncode:
            raise RuntimeError(result.stderr.decode(errors="replace")[-1200:])
        probe = Path(ffmpeg).with_name("ffprobe" + Path(ffmpeg).suffix)
        ffprobe = str(probe) if probe.is_file() else shutil.which("ffprobe")
        if not ffprobe:
            raise RuntimeError("未找到 ffprobe，无法核验输出的音视频流")
        streams = json.loads(subprocess.check_output([
            ffprobe, "-v", "error", "-show_entries", "stream=codec_type,nb_frames",
            "-of", "json", str(temp)], timeout=12, stderr=subprocess.DEVNULL))["streams"]
        present = {s["codec_type"] for s in streams if str(s.get("nb_frames", "")).isdigit()
                   and int(s["nb_frames"]) > 0}
        if not {"video", "audio"}.issubset(present):
            raise ValueError("MP4 缺少有效视频帧或音频帧")
        temp.replace(folder/"capture.mp4")
    finally:
        temp.unlink(missing_ok=True)


@contextmanager
def record_case(args, directory):
    folder = directory/"screen"
    proc = None
    ready = False
    stop_observing = threading.Event()
    observer = None
    samples = []
    info = dict(status="starting", alignment="host_estimate_unverified", audio_source="existing_turn_wavs")
    try:
        folder.mkdir(parents=True, exist_ok=True)
        cfg = load_config(args.config).capture
        ffmpeg = cfg.ffmpeg_path or shutil.which("ffmpeg")
        if not ffmpeg:
            raise FileNotFoundError("未找到 ffmpeg")
        start = clock_ms()
        proc, meta = start_scrcpy_record(folder/"screen.mp4", serial=args.serial, adb_path=args.adb or "",
            scrcpy_path=cfg.scrcpy_path, duration_sec=3600, max_size=1024, video_bit_rate="2M",
            audio_codec="", audio_encoder="", require_audio=False, stop_early=True,
            extra_args=["--no-audio", "--no-control", "--max-fps=15"])
        observer = threading.Thread(target=observe_writes, args=(folder/"screen.mp4", samples, stop_observing),
                                    daemon=True)
        observer.start()
        wait_scrcpy_started(proc, meta, timeout_sec=6)
        header = clock_ms()
        # An MP4 header is an initialization sign, not a measured display timestamp.
        zero = (start + header) / 2
        info.update(launch_ms=start, header_seen_ms=header, estimated_zero_ms=zero)
        ready = True
    except Exception as exc:
        info.update(status="screen_failed", error=str(exc))
        if proc is not None:
            stop_scrcpy_record(proc)
    try:
        yield
    finally:
        stop_observing.set()
        if observer is not None:
            observer.join(timeout=1)
        try:
            if ready:
                stop = clock_ms()
                ended_early = proc.poll() is not None
                detail = wait_scrcpy_record(proc, meta, timeout_sec=6, ffmpeg_path=ffmpeg)
                info.update(stop_ms=stop, recorder_exit=detail["returncode"], ended_early=ended_early)
                if ended_early:
                    raise RuntimeError("录屏进程在用例结束前已退出，保留原始画面")
                probe = Path(ffmpeg).with_name("ffprobe" + Path(ffmpeg).suffix)
                try:
                    info.update(packet_zero(folder/"screen.mp4", samples,
                                            str(probe) if probe.is_file() else shutil.which("ffprobe"), start))
                except (OSError, ValueError, KeyError, IndexError, subprocess.SubprocessError) as exc:
                    info["alignment_warning"] = str(exc)
                zero = info["estimated_zero_ms"]
                tracks, missing = wav_tracks(directory, zero)
                info.update(tracks=tracks, missing=missing)
                # FFmpeg input paths are relative to the case, output files live under screen/.
                inputs = [dict(t, file=str(directory/t["file"])) for t in tracks]
                mux(folder, inputs, round(stop-zero), ffmpeg)
                info["size_bytes"] = (folder/"capture.mp4").stat().st_size
                info["status"] = "partial" if missing else "completed"
        except Exception as exc:
            info.update(status="screen_failed", error=str(exc))
        finally:
            if proc is not None and proc.poll() is None:
                stop_scrcpy_record(proc)
            try:
                write_json(folder/"capture-status.json", info)
            except OSError as exc:
                print(f"无法写入录屏状态：{exc}", flush=True)
            print(f"用例录屏：{info['status']} {info.get('error', '')} {folder}", flush=True)
