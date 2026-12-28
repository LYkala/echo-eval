"""Run the existing voice capture and score engines on the assigned Windows desktop."""
import argparse
from contextlib import ExitStack
from tempfile import TemporaryDirectory
import sys
from pathlib import Path

from echo_eval.cases import dialogue_noise
from echo_eval.config import REPO_ROOT, load_config
from echo_eval.judge.dialogue_quality import default_config
from echo_eval.judge.model_config import find_model_config_path
from echo_eval.runner.dialogue_barge import parse_plan
from echo_eval.runner.dialogue_voice import TURN_WAIT_SECONDS, run
from echo_eval.runner.pc2_local import voice_serial_lock


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", dest="excel", type=Path, required=True)
    parser.add_argument("--config", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--case-id")
    parser.add_argument("--voiceprint-grouping", choices=("auto", "balanced", "three-first"), default="auto")
    parser.add_argument("--voiceprint", action="store_true", help="在本机注册本批说话人的声纹")
    # Tasks queued before the wake switch used voice with an ADB fallback.
    parser.add_argument("--wake-mode", choices=("adb", "voice", "auto"), default="auto")
    parser.add_argument("--barge", type=parse_plan, help="端侧主动打断任务参数")
    parser.add_argument("--noise", type=dialogue_noise.parse_plan)
    parser.add_argument("--noise-cache", type=Path)
    args = parser.parse_args()
    if args.noise and not args.noise_cache:
        parser.error("混噪缺少素材目录")
    args.voiceprint_dir = REPO_ROOT / "artifacts" / "voiceprints" if args.voiceprint else None
    cfg = load_config(args.config)
    args.serial, args.adb = cfg.adb.resolved_serial, cfg.adb.adb_path
    args.case_video = cfg.capture.dialogue_case_video
    args.auto_disable_mic_effects = cfg.capture.dialogue_auto_disable_mic_effects
    print(f"主对话唤醒模式：{args.wake_mode}", flush=True)
    args.reply_quiet_seconds = cfg.capture.dialogue_reply_quiet_sec
    print(f"主对话：用例录屏={args.case_video}，追问静候={args.reply_quiet_seconds} 秒", flush=True)
    args.audio_dir = args.excel.parent / "audio"
    args.wake = Path(getattr(sys, "_MEIPASS", REPO_ROOT)) / "assets/wake.wav"
    args.wake_timeout, args.observe = 10, 35
    args.playback_timeout, args.ready_timeout = 180, 210
    args.playback_hard_limit = 600
    args.recover_ready_timeout = True
    args.unattended = args.wake_mode == "adb"
    # Single-turn jobs also need the device clock and the drained-track check.
    # The assistant can keep its audio player started after the last frame.
    args.turn_wait_seconds = TURN_WAIT_SECONDS
    args.wait_for_quality = True
    args.quality_model_config = find_model_config_path() or default_config()
    with voice_serial_lock(args.serial), ExitStack() as resources:
        if args.noise:
            args.mixed_dir = Path(resources.enter_context(TemporaryDirectory(prefix="mixed-", dir=args.output.parent)))
        return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
