"""PyInstaller entry point for the desktop GUI and its child processes."""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from echo_eval.desktop_session import RUNTIME_ROOT_ENV


def runtime_locations() -> tuple[Path, Path]:
    if not getattr(sys, "frozen", False):
        project = Path(__file__).resolve().parents[1]
        return project, project
    resources = Path(sys._MEIPASS)
    for folder in Path(sys.executable).resolve().parents:
        if (folder / "start-agent.cmd").is_file() and (folder / "src" / "echo_eval").is_dir():
            return folder, resources
    local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    return local / "EchoEvalAgent", resources


def prepare_runtime(root: Path, resources: Path) -> None:
    for relative in ("configs/device.yaml.example", "configs/packages.yaml", "assets/audio/beep_1s.wav"):
        source = resources / relative
        target = root / relative
        if source.is_file() and not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                with target.open("xb") as out, source.open("rb") as incoming:
                    shutil.copyfileobj(incoming, out)
            except FileExistsError:
                continue


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode == "--internal-scrcpy-stop":
        from echo_eval.capture.scrcpy_record import signal_windows_capture

        signal_windows_capture(int(sys.argv[2]))
        return 0
    if mode in {"--internal-agent", "--internal-worker", "--internal-voice", "--internal-voice-quality", "--internal-agent-task"}:
        with open(sys.argv[2], "a", encoding="utf-8", buffering=1) as log:
            sys.stdout = sys.stderr = log
            sys.argv[1:3] = []
            try:
                if mode == "--internal-agent":
                    from echo_eval.cloud_agent import main as agent_main

                    agent_main()
                    return 0
                if mode == "--internal-voice":
                    from echo_eval.runner.cloud_voice import main as voice_main
                    return voice_main()
                if mode == "--internal-voice-quality":
                    from echo_eval.judge.dialogue_quality import main as quality_main
                    return quality_main()
                if mode == "--internal-agent-task":
                    from echo_eval.runner.agent_task import main as task_main
                    return task_main()
                from echo_eval.cli import main as worker_main

                return worker_main()
            except SystemExit as exit_info:
                if isinstance(exit_info.code, str):
                    print(exit_info.code, file=log)
                    return 1
                return int(exit_info.code or 0)
            except Exception:
                import traceback

                traceback.print_exc(file=log)
                return 1

    root, resources = runtime_locations()
    os.environ[RUNTIME_ROOT_ENV] = str(root)
    prepare_runtime(root, resources)
    from echo_eval.agent_gui import run_desktop

    run_desktop(root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
