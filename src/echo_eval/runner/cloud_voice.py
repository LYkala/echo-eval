"""Run the existing voice capture and score engines on the assigned Windows desktop."""
import argparse
import sys
from pathlib import Path

from echo_eval.config import REPO_ROOT, load_config
from echo_eval.judge.dialogue_quality import default_config
from echo_eval.judge.model_config import find_model_config_path
from echo_eval.runner.dialogue_voice import run
from echo_eval.runner.pc2_local import voice_serial_lock


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", dest="excel", type=Path, required=True)
    parser.add_argument("--config", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--case-id")
    args = parser.parse_args()
    cfg = load_config(args.config)
    args.serial, args.adb = cfg.adb.resolved_serial, cfg.adb.adb_path
    args.case_video = cfg.capture.dialogue_case_video
    args.reply_quiet_seconds = cfg.capture.dialogue_reply_quiet_sec
    print(f"主对话：用例录屏={args.case_video}，追问静候={args.reply_quiet_seconds} 秒", flush=True)
    args.audio_dir = args.excel.parent / "audio"
    args.wake = Path(getattr(sys, "_MEIPASS", REPO_ROOT)) / "assets/wake.wav"
    args.wake_timeout, args.observe = 10, 35
    args.playback_timeout, args.ready_timeout = 180, 210
    args.recover_ready_timeout = True
    args.wait_for_quality = True
    args.quality_model_config = find_model_config_path() or default_config()
    with voice_serial_lock(args.serial):
        return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
