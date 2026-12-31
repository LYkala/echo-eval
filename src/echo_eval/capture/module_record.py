"""Record a module click and sample its post-dispatch screen recording."""
from __future__ import annotations

import math
import shutil
import subprocess
import time
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from echo_eval.capture.frames import FrameExtractError
from echo_eval.capture.scrcpy_record import (
    start_scrcpy_record, stop_scrcpy_record, wait_scrcpy_record, wait_scrcpy_started,
)
from echo_eval.config import CaptureConfig
from echo_eval.device.adb import AdbClient, AdbError

POST_CLICK_SECONDS = 10
# Let the encoder write frames at the end of the tenth second.
RECORDING_TAIL_SEC = 0.25
RECORDING_LIMIT_SEC = 60


@dataclass
class ModuleRecording:
    backend: str
    stop_requested: float | None = None


@contextmanager
def record_module_screen(adb: AdbClient, cfg: CaptureConfig, video: Path, ffmpeg: str):
    proc = None
    finalized = False
    remote_file = pid_file = ""
    recording = ModuleRecording("scrcpy" if cfg.use_scrcpy else "screenrecord")
    try:
        if cfg.use_scrcpy:
            args = dict.fromkeys([*cfg.scrcpy_extra_args, "--no-audio", "--no-control"])
            args.pop("--require-audio", None)
            proc, meta = start_scrcpy_record(
                video, serial=adb.serial, duration_sec=RECORDING_LIMIT_SEC,
                scrcpy_path=cfg.scrcpy_path, adb_path=adb.adb_bin, max_size=cfg.scrcpy_max_size,
                video_bit_rate=cfg.scrcpy_video_bit_rate, require_audio=False, extra_args=list(args), stop_early=True,
            )
            wait_scrcpy_started(proc, meta)
        else:
            remote_dir = cfg.remote_dir.rstrip("/")
            token = f"echo-module-{uuid4().hex}"
            remote_file, pid_file = f"{remote_dir}/{token}.mp4", f"{remote_dir}/{token}.pid"
            adb.ensure_remote_dir(remote_dir)
            proc = adb.screenrecord_start(remote_file, RECORDING_LIMIT_SEC, pid_file=pid_file, bit_rate=2_000_000)
            adb.wait_screenrecord_started(proc, remote_file)

        yield recording

        recording.stop_requested = time.monotonic()
        if proc.poll() is not None:
            raise FrameExtractError("录屏进程已提前退出，无法确认完整的点击后录屏。")
        if cfg.use_scrcpy:
            wait_scrcpy_record(proc, meta, ffmpeg_path=ffmpeg)
        else:
            if not adb.screenrecord_stop(proc, remote_path=remote_file, pid_file=pid_file):
                raise FrameExtractError("停止录屏前设备录屏进程已退出。")
            adb.screenrecord_wait(proc, duration_sec=0)
            adb.pull(remote_file, video)
        finalized = True
    finally:
        if proc is not None and proc.poll() is None:
            if cfg.use_scrcpy:
                stop_scrcpy_record(proc)
            else:
                with suppress(AdbError, OSError):
                    adb.screenrecord_stop(proc, remote_path=remote_file, pid_file=pid_file)
                with suppress(OSError, subprocess.SubprocessError):
                    proc.communicate(timeout=3)
                if proc.poll() is None:
                    with suppress(OSError):
                        proc.kill()
        for remote in (remote_file, pid_file):
            if remote:
                with suppress(AdbError, OSError):
                    adb.rm_remote(remote)
        if not finalized:
            with suppress(OSError):
                video.unlink(missing_ok=True)


def extract_post_click_frames(video: Path, frames: Path, *, post_click_sec: float, ffmpeg: str) -> tuple[list[Path], float]:
    """Align the sample window to the stop request, using the finalized video duration."""
    if not math.isfinite(post_click_sec) or post_click_sec < POST_CLICK_SECONDS:
        raise FrameExtractError("模块录屏未完成点击后的观察窗口。")
    probe = Path(ffmpeg).with_name("ffprobe" + Path(ffmpeg).suffix)
    ffprobe = str(probe) if probe.is_file() else shutil.which("ffprobe")
    if not ffprobe:
        raise FrameExtractError("未找到 ffprobe，无法定位模块录屏的点击后抽帧区间。")
    output = subprocess.check_output([
        ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", str(video),
    ], encoding="utf-8", errors="replace", stderr=subprocess.PIPE, timeout=12)
    try:
        duration = float(output.strip())
    except ValueError as error:
        raise FrameExtractError("无法读取模块录屏的视频时长。") from error
    if not math.isfinite(duration) or duration < POST_CLICK_SECONDS - RECORDING_TAIL_SEC:
        raise FrameExtractError(f"模块录屏时长不足，未覆盖点击后 {POST_CLICK_SECONDS} 秒。")
    # Sample at click-end + 1s ... + 10s. A short pad retains the final frame
    # when the tenth sample lands on the MP4 end or its last frame boundary.
    click_offset = max(0.0, duration - post_click_sec)
    first = click_offset + 1
    filter_graph = (
        f"tpad=stop_mode=clone:stop_duration={RECORDING_TAIL_SEC},"
        f"setpts=PTS-STARTPTS-{first:.6f}/TB,"
        "fps=fps=1:start_time=0:round=up:eof_action=pass,scale=w='min(1600,iw)':h=-2"
    )
    result = subprocess.run([
        ffmpeg, "-nostdin", "-v", "error", "-y", "-i", str(video), "-map", "0:v:0", "-vf", filter_graph,
        "-frames:v", str(POST_CLICK_SECONDS), "-q:v", "2", "-threads", "1", "-start_number", "1",
        str(frames / "after-%02d.jpg"),
    ], capture_output=True, encoding="utf-8", errors="replace", timeout=30, check=False)
    images = sorted(frames.glob("after-*.jpg"))
    if result.returncode or len(images) != POST_CLICK_SECONDS:
        detail = result.stderr.strip()
        raise FrameExtractError(detail or f"模块录屏只抽取到 {len(images)} 张画面，预期 {POST_CLICK_SECONDS} 张。")
    return images, click_offset


def extract_initial_frame(video: Path, image: Path, ffmpeg: str) -> None:
    result = subprocess.run([
        ffmpeg, "-nostdin", "-v", "error", "-y", "-i", str(video), "-map", "0:v:0",
        "-frames:v", "1", "-threads", "1", str(image),
    ], capture_output=True, encoding="utf-8", errors="replace", timeout=12, check=False)
    if result.returncode or not image.is_file():
        raise FrameExtractError(result.stderr.strip() or "模块录屏未生成可用画面。")


def record_view_frame(adb: AdbClient, cfg: CaptureConfig, image: Path, ffmpeg: str) -> None:
    """Acquire a navigation frame without asking Android to take a screenshot."""
    with TemporaryDirectory(prefix="echo-view-") as directory:
        video = Path(directory) / "view.mp4"
        with record_module_screen(adb, cfg, video, ffmpeg):
            time.sleep(0.6)
        extract_initial_frame(video, image, ffmpeg)
