"""Run a screenshot-driven S50 task and stream JSONL events to the console."""
from __future__ import annotations

import argparse
import json
import sys
import time
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Callable

from echo_eval.config import AppConfig, load_config
from echo_eval.device.adb import AdbClient, AdbError
from echo_eval.device.launch_ads import foreground_package
from echo_eval.judge.client import JudgeClientError, chat_vision
from echo_eval.judge.gui_poll import encode_image
from echo_eval.judge.model_config import ModelConfigError, load_vl_eval_config
from echo_eval.judge.schema import parse_json_content
from echo_eval.runner.agent_coverage import CoverageError, ModelResponseError, run_coverage
from echo_eval.runner.agent_scope import AgentScopeError, configured_agent_apps, resolve_agent_scope
from echo_eval.stimulus.audio import AudioPlayError, play_audio_file
from echo_eval.stimulus.tts import DEFAULT_EDGE_VOICE, TtsError, synthesize_with_library
from echo_eval.stimulus.wake_audio import require_wake_audio, select_wake_audio
from echo_eval.time_display import beijing_iso


Event = dict[str, Any]
_MODEL_STAGES = {
    "[S50_COVERAGE_READY]": ("ready", "确认页面就绪", 512),
    "[S50_COVERAGE_DISCOVER]": ("discovery", "识别页面控件", 4096),
    "[S50_COVERAGE_VERIFY]": ("verification", "验证操作结果", 512),
}


class AgentTaskError(RuntimeError):
    """A worker, device or model configuration failure."""


def _report_error(reason: str, started: float) -> None:
    _print_event({
        "type": "result",
        "at": beijing_iso(timespec="milliseconds"),
        "outcome": "error",
        "elapsedMs": round((time.monotonic() - started) * 1000),
        "reason": reason,
    })


def _capture_png(adb: AdbClient, path: Path) -> None:
    png = adb.run(["-s", adb.serial, "exec-out", "screencap", "-p"], timeout=15, text=False).stdout
    if not png.startswith(b"\x89PNG\r\n\x1a\n") or png[-8:-4] != b"IEND":
        raise AgentTaskError("S50 的 ADB 接口未返回完整的 PNG 截图。")
    path.write_bytes(png)


def _model_failure_reason(error: JudgeClientError) -> str:
    cause = error.__cause__
    status = getattr(cause, "status_code", None) or getattr(cause, "code", None)
    if isinstance(status, int):
        return f"模型服务返回 HTTP {status}"
    if (
        isinstance(cause, TimeoutError)
        or isinstance(getattr(cause, "reason", None), TimeoutError)
        or type(cause).__name__ == "APITimeoutError"
    ):
        return "模型请求超时"
    if cause and type(cause).__name__ in ("APIConnectionError", "URLError"):
        return "连接模型服务失败"
    return "模型请求失败"


def _vision_request_config(config: dict[str, Any], stage: str) -> dict[str, Any]:
    model = str(config.get("model_id") or "").casefold().replace(".", "-")
    if stage != "discovery" or not model.startswith("doubao-seed-2-1-"):
        return config
    extra = config.get("extra_body")
    extra = extra if isinstance(extra, dict) else {}
    if "thinking" in extra:
        return config
    return {**config, "extra_body": {**extra, "thinking": {"type": "disabled"}}}


def _ask_vision(config: dict[str, Any], prompt: str, context: dict[str, Any], images: list[Path]) -> dict[str, Any]:
    stage, label, max_tokens = _MODEL_STAGES[prompt.split("\n", 1)[0]]
    started = time.monotonic()
    step = context.get("step")
    fields = {"step": step} if isinstance(step, int) else {}

    def progress(state: str, **extras: Any) -> None:
        _print_event({
            "type": "model", "at": beijing_iso(timespec="milliseconds"), "stage": stage, "state": state,
            "elapsedMs": round((time.monotonic() - started) * 1000), **fields, **extras,
        })

    content = [{"type": "text", "text": json.dumps(context, ensure_ascii=False)}]
    content.extend(
        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{encode_image(str(path))}"}}
        for path in images
    )
    timeout = min(120.0, max(5.0, float(config.get("timeout_sec") or config.get("timeout") or 75)))
    progress("started")
    try:
        response = chat_vision(
            _vision_request_config(config, stage),
            [{"role": "system", "content": prompt}, {"role": "user", "content": content}],
            max_tokens=max_tokens,
            timeout_sec=timeout,
        )
    except JudgeClientError as exc:
        reason = _model_failure_reason(exc)
        progress("failed", reason=reason)
        raise AgentTaskError(f"{label}失败：{reason}。") from exc
    data = parse_json_content(response)
    if not isinstance(data, dict):
        reason = "模型未返回有效的 JSON 对象"
        progress("failed", reason=reason)
        raise ModelResponseError(f"{label}失败：{reason}。")
    progress("finished")
    return data


def _print_event(event: Event) -> None:
    sys.stdout.buffer.write(json.dumps(event, ensure_ascii=False).encode("utf-8") + b"\n")
    sys.stdout.buffer.flush()


def _voice_callbacks(
    cfg: AppConfig, audio_dir: Path, run_dir: Path,
) -> tuple[Callable[[str], None], Callable[[str], None]]:
    if cfg.run.wake_enabled:
        require_wake_audio()
    # Exploration generates previously unknown phrases, so a file-only backend
    # cannot supply all stimuli.
    backend = cfg.tts.backend if cfg.tts.backend in ("edge", "sapi") else "edge"
    voice = cfg.tts.voice if backend == cfg.tts.backend else DEFAULT_EDGE_VOICE
    ffmpeg_path = cfg.capture.ffmpeg_path
    stop_requested = run_dir / "stop.requested"
    audio_by_utterance: dict[str, Path] = {}

    def prepare(utterance: str) -> None:
        if utterance not in audio_by_utterance:
            audio_file = audio_dir / f"utterance-{len(audio_by_utterance) + 1:02}.wav"
            # Keep TTS library and fallback diagnostics out of the JSONL stream.
            with redirect_stdout(sys.stderr):
                result = synthesize_with_library(
                    utterance, audio_file, backend=backend, voice=voice, rate=cfg.tts.rate,
                    ffmpeg_path=ffmpeg_path, fallback_sapi=cfg.tts.fallback_sapi,
                    prefer_library=cfg.tts.prefer_library, library_dir=cfg.tts.library_dir,
                )
            if result.backend == "sapi_fallback_beep":
                raise TtsError("当前设备无法使用 Windows SAPI 合成语音，请在系统配置中选择 Edge TTS。")
            audio_by_utterance[utterance] = Path(result.path)
        if cfg.run.wake_enabled and not stop_requested.is_file():
            recording = select_wake_audio(audio_dir / "wake.wav")
            play_audio_file(recording["path"], ffmpeg_path=ffmpeg_path)
            time.sleep(max(0.0, cfg.run.wake_wait_sec))

    def play(utterance: str) -> None:
        play_audio_file(audio_by_utterance[utterance], ffmpeg_path=ffmpeg_path)

    return prepare, play


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--run-dir", type=Path)
    mode.add_argument("--list-apps", action="store_true")
    args = parser.parse_args()
    if args.list_apps:
        sys.stdout.buffer.write(json.dumps(configured_agent_apps(), ensure_ascii=False).encode("utf-8") + b"\n")
        return 0

    started = time.monotonic()
    try:
        payload = json.load(sys.stdin.buffer)
        if not isinstance(payload, dict):
            raise AgentTaskError("任务输入须为 JSON 对象。")
        text_mode = payload.get("useTextInterface", True)
        if type(text_mode) is not bool:
            raise AgentTaskError("请选择有效的输入方式。")
        goal = payload.get("goal", "")
        if not isinstance(goal, str) or len(goal.strip()) > 500:
            raise AgentTaskError("任务目标最多填写 500 个字符。")

        model_cfg = load_vl_eval_config()
        model_cfg["max_retries"] = min(1, int(model_cfg.get("max_retries") or 0))
        cfg = load_config()
        adb_cfg = cfg.adb
        adb = AdbClient(adb_cfg.resolved_serial, adb_cfg.adb_path)
        state = adb.device_state()
        if not state or not state.ok:
            if ":" not in adb.serial:
                raise AgentTaskError("S50 的 ADB 连接未就绪，请在环境检查中确认设备状态。")
            adb.connect(timeout_sec=adb_cfg.connect_timeout_sec)
        scope = resolve_agent_scope(adb, payload)
        args.run_dir.mkdir(parents=True, exist_ok=True)
        with ExitStack() as resources:
            prepare_utterance, send_text = None, adb.send_sec_control_text
            if not text_mode:
                audio_dir = Path(resources.enter_context(TemporaryDirectory(prefix="echo-eval-agent-voice-")))
                prepare_utterance, send_text = _voice_callbacks(cfg, audio_dir, args.run_dir)
            run_coverage(
                scope.name, scope.entry_utterance, args.run_dir,
                capture=lambda path: _capture_png(adb, path),
                send_text=send_text,
                prepare_utterance=prepare_utterance,
                ask=lambda prompt, context, images: _ask_vision(model_cfg, prompt, context, images),
                emit=_print_event,
                in_scope=lambda: foreground_package(adb, timeout=3) == scope.package,
                follow_subpages=payload.get("scope") != "home",
                device_time=adb.device_system_time,
                read_secperf_log=adb.read_secperf_log,
                goal=goal.strip(),
                text_mode=text_mode,
            )
    except (
        AdbError, AgentScopeError, AgentTaskError, AudioPlayError, CoverageError, ModelConfigError,
        OSError, TtsError, ValueError,
    ) as exc:
        _report_error(str(exc), started)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
