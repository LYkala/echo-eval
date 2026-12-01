"""Phase 4: Excel/CSV → TTS → record → (async) judge → report."""
from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from echo_eval.capture.frames import extract_frames
from echo_eval.capture.host_mic import (
    HostMicError,
    finish_host_mic_record,
    host_mic_meta,
    start_host_mic_record,
)
from echo_eval.capture.offline_asr_frames import extract_asr_frames_from_video
from echo_eval.capture.offline_latency import measure_latency_offline
from echo_eval.capture.post_speech import poll_post_speech, post_speech_meta
from echo_eval.capture.scrcpy_record import (
    ScrcpyError,
    probe_has_audio,
    start_scrcpy_record,
    stop_scrcpy_record,
    wait_scrcpy_record,
    wait_scrcpy_started,
)
from echo_eval.capture.video_audio import VideoAudioError, extract_wav_segment
from echo_eval.cases.excel_cases import EvalCase, load_cases
from echo_eval.config import (
    AppConfig,
    LatencyConfig,
    load_config,
    load_object_packages,
    load_packages_map,
)
from echo_eval.device.adb import AdbClient, AdbError
from echo_eval.device.launch_ads import LAUNCH_AD_WINDOW_SEC, launch_package_from_utterance, skip_launch_ad
from echo_eval.device.system_controls import read_system_snapshot
from echo_eval.judge.asr import judge_asr_utterance
from echo_eval.judge.mos import judge_mos_utterance
from echo_eval.judge.service import JudgeError, judge_images
from echo_eval.judge.wake_check import evaluate_wake_images, evaluate_wake_images_mock
from echo_eval.precondition import (
    PreconditionSkip,
    build_coverage_report,
    prepare_case_precondition,
    print_coverage_report,
    resolve_opened_package,
)
from echo_eval.precondition.cache import PreconditionCache
from echo_eval.precondition.deterministic import match_system_setting
from echo_eval.runner.progress import (
    finish_batch,
    init_progress,
    set_batch_phase,
    update_case,
    wait_if_paused,
)
from echo_eval.stimulus.audio import play_audio_file
from echo_eval.stimulus.tts import synthesize_with_library, wav_duration_sec
from echo_eval.stimulus.wake_audio import require_wake_audio, select_wake_audio

JudgeBackend = Literal["auto", "vl", "mock"]


class WakeFailed(RuntimeError):
    """Wake word not confirmed after retries; skip remaining utterances."""


@dataclass
class RunResult:
    case_id: str
    name: str
    passed: bool | None
    run_dir: str
    error: str = ""
    evaluation_path: str = ""
    report_path: str = ""


@dataclass
class BatchSummary:
    excel: str
    results: list[RunResult] = field(default_factory=list)
    started_at: str = ""
    finished_at: str = ""
    summary_path: str = ""

    @property
    def passed_count(self) -> int:
        return sum(1 for r in self.results if r.passed is True)

    @property
    def failed_count(self) -> int:
        return sum(1 for r in self.results if r.passed is False)

    @property
    def error_count(self) -> int:
        return sum(1 for r in self.results if r.passed is None or bool(r.error))


@dataclass
class _DeviceCapture:
    """Device-side outcome ready for background frame extract + judge."""

    case: EvalCase
    case_index: int
    case_total: int
    run_dir: Path
    local_video: Path
    timeline: dict[str, Any]
    tts_meta: list[dict[str, Any]]
    home_after_pull: dict[str, Any]
    extract_frames_flag: bool
    opened_package: str = ""
    precondition_info: dict[str, Any] = field(default_factory=dict)


def _safe_name(s: str) -> str:
    out = []
    for ch in s:
        if ch.isalnum() or ch in ("-", "_", "."):
            out.append(ch)
        else:
            out.append("_")
    return "".join(out)[:80] or "case"


def _run_id() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")


def _device_posix(path: str) -> str:
    if not path.startswith("/"):
        path = "/" + path
    if not path.startswith("//"):
        path = "/" + path
    return path


def _mos_use_video_deferred(cfg: AppConfig) -> bool:
    """Whether MOS wav will be cut from capture.mp4 after recording (not host mic)."""
    if not cfg.mos.enabled:
        return False
    src = str(cfg.mos.source or "auto").strip().lower()
    if src == "video":
        return True
    if src == "host_mic":
        return False
    # auto
    return bool(cfg.capture.use_scrcpy)


def math_ceil(x: float) -> int:
    import math

    return int(math.ceil(x))


def _write_report(path: Path, case: EvalCase, payload: dict[str, Any]) -> None:
    lines = [
        f"# 用例报告：{case.case_id} — {case.name}",
        "",
        f"- passed (GUI成功率): `{payload.get('passed')}`",
        f"- backend: `{payload.get('judge_backend')}`",
        f"- 指令输入：{'ADB 文字接口' if payload.get('input_mode') == 'text' else '语音外放'}",
        f"- run_dir: `{payload.get('run_dir')}`",
        "",
        "## 测试步骤",
        "",
    ]
    for i, step in enumerate(case.steps, 1):
        lines.append(f"{i}. {step.text}（wait={step.wait_sec}s）")
    lines.extend(["", "## 预期结果", "", case.expected or "(空)", "", "## GUI 评判摘要", ""])
    parsed = (payload.get("evaluation") or {}).get("result_parsed")
    if isinstance(parsed, list):
        for item in parsed:
            if not isinstance(item, dict):
                continue
            label = item.get("final_result") or item.get("expectation") or "?"
            lines.append(
                f"- **{label}**: {item.get('result')} — "
                f"{item.get('reason') or item.get('think') or ''}"
            )
    else:
        lines.append("(无解析结果)")

    asr = payload.get("asr") or {}
    if asr:
        lines.extend(
            [
                "",
                "## ASR 准确率（与 GUI 成功率互不影响）",
                "",
                f"- utterances: `{asr.get('total')}`",
                f"- passed: `{asr.get('passed')}`",
                f"- failed: `{asr.get('failed')}`",
                f"- accuracy: `{asr.get('accuracy')}`",
                "",
            ]
        )
        for row in asr.get("utterances") or []:
            if not isinstance(row, dict):
                continue
            ok = row.get("passed")
            mark = "PASS" if ok is True else ("FAIL" if ok is False else "—")
            lines.append(
                f"- [{mark}] step{row.get('index')}: spoken=`{row.get('spoken_text')}` "
                f"recognized=`{row.get('recognized_text')}` — {row.get('reason') or ''}"
            )

    lat = payload.get("latency") or {}
    if lat:
        latency_heading = (
            "## 文字指令时延（接口返回后读取 S50 时间 → 画面首变）"
            if lat.get("start_event") == "text_broadcast_return"
            else "## 端到端时延（离线：说完→画面首变，忽略底部文字）"
        )
        lines.extend(
            [
                "",
                latency_heading,
                "",
                f"- mode: `{lat.get('mode') or 'offline_video'}`",
                f"- utterances: `{lat.get('total')}`",
                f"- measured: `{lat.get('measured')}`",
                f"- no_action: `{lat.get('no_action')}`",
                f"- mean_sec: `{lat.get('mean_sec')}`",
                "",
            ]
        )
        for row in lat.get("utterances") or []:
            if not isinstance(row, dict):
                continue
            lines.append(
                f"- step{row.get('index')}: status=`{row.get('status')}` "
                f"latency_sec=`{row.get('latency_sec')}` "
                f"frame=`{row.get('action_frame') or '—'}`"
            )

    mos = payload.get("mos") or {}
    if mos:
        lines.extend(
            [
                "",
                "## TTS MOS（主机麦录设备外放；无回复记 N/A）",
                "",
                f"- utterances: `{mos.get('total')}`",
                f"- scored: `{mos.get('scored')}`",
                f"- na: `{mos.get('na')}`",
                f"- mean_mos: `{mos.get('mean_mos')}`",
                "",
            ]
        )
        for row in mos.get("utterances") or []:
            if not isinstance(row, dict):
                continue
            lines.append(
                f"- step{row.get('index')}: status=`{row.get('status')}` "
                f"mos=`{row.get('mos')}` — {row.get('reason') or ''}"
            )

    if payload.get("error"):
        lines.extend(["", "## 错误", "", str(payload["error"])])
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _return_to_system_home(
    cfg: AppConfig,
    *,
    adb: AdbClient | None = None,
    case_id: str = "",
    phase: str = "home",
    wait: bool = True,
) -> dict[str, Any]:
    """Press Home once. Failures only warn. Returns a small status dict for logs."""
    info: dict[str, Any] = {
        "enabled": bool(cfg.run.return_home_after_case),
        "phase": phase,
        "case_id": case_id,
        "ok": False,
        "error": "",
        "wait_sec": 0.0,
    }
    if not cfg.run.return_home_after_case:
        print(
            f"[echo-eval] return home skipped (disabled) case={case_id or '-'} phase={phase}",
            flush=True,
        )
        return info
    wait_sec = max(0.0, float(cfg.run.return_home_wait_sec)) if wait else 0.0
    info["wait_sec"] = wait_sec
    serial = cfg.adb.resolved_serial
    try:
        client = adb or AdbClient(serial=serial, adb_path=cfg.adb.adb_path)
        print(
            f"[echo-eval] return home… case={case_id or '-'} phase={phase} "
            f"serial={serial} adb={client.adb_bin}",
            flush=True,
        )
        client.press_home()
        info["ok"] = True
        print(
            f"[echo-eval] return home OK case={case_id or '-'} phase={phase}; "
            f"wait {wait_sec:g}s",
            flush=True,
        )
    except Exception as e:
        info["error"] = str(e)
        print(
            f"[echo-eval][warn] return home failed case={case_id or '-'} "
            f"phase={phase}: {e}",
            flush=True,
        )
    if wait_sec > 0:
        time.sleep(wait_sec)
    return info


def _prog_device(
    case: EvalCase,
    *,
    index: int,
    total: int,
    device_status: str,
    device_label: str,
    status: str | None = None,
) -> None:
    update_case(
        index=index,
        case_id=case.case_id,
        name=case.name,
        status=status or ("running" if device_status == "running" else None),
        device_status=device_status,
        device_label=device_label,
        phase="device",
        phase_label=f"设备:{device_label}",
        touch_device_current=True,
    )


def _prog_judge(
    case: EvalCase,
    *,
    index: int,
    judge_status: str,
    judge_label: str,
    status: str | None = None,
    run_dir: str | Path | None = None,
) -> None:
    update_case(
        index=index,
        case_id=case.case_id,
        name=case.name,
        status=status,
        judge_status=judge_status,
        judge_label=judge_label,
        run_dir=str(run_dir) if run_dir else None,
        phase="judge",
        phase_label=f"评判:{judge_label}",
        touch_judge_current=True,
    )


def capture_one_case(
    case: EvalCase,
    cfg: AppConfig,
    *,
    case_index: int = 1,
    case_total: int = 1,
    extract_frames_flag: bool = True,
    previous_package: str = "",
    precondition_cache: PreconditionCache | None = None,
    judge_backend: JudgeBackend = "auto",
) -> _DeviceCapture:
    """Device path: precondition → TTS → record → pull → Home. No frames/judge."""
    _prog_device(
        case,
        index=case_index,
        total=case_total,
        device_status="running",
        device_label=f"准备中（{case_index}/{case_total}）",
        status="running",
    )
    serial = cfg.adb.resolved_serial
    adb = AdbClient(serial=serial, adb_path=cfg.adb.adb_path)
    state = adb.device_state()
    if not state or not state.ok:
        adb.connect(timeout_sec=cfg.adb.connect_timeout_sec)
    use_scrcpy = bool(cfg.capture.use_scrcpy)
    if not use_scrcpy and not adb.has_screenrecord():
        raise AdbError("设备无 screenrecord（可改 capture.backend: scrcpy）")

    run_dir = cfg.capture.local_root() / f"{_run_id()}_{_safe_name(case.case_id)}"
    run_dir.mkdir(parents=True, exist_ok=True)
    steps_dir = run_dir / "steps"
    steps_dir.mkdir(parents=True, exist_ok=True)
    text_mode = cfg.run.use_text_interface
    input_mode = "text" if text_mode else "voice"
    asr_enabled = cfg.asr.enabled and not text_mode
    wake_enabled = cfg.run.wake_enabled and not text_mode
    wake_recordings = [
        select_wake_audio(steps_dir / f"wake_{attempt}.wav") for attempt in (1, 2)
    ] if wake_enabled else []

    case_payload = {
        "case_id": case.case_id,
        "name": case.name,
        "description": case.description,
        "case_type": case.case_type,
        "object": case.object_name,
        "input_mode": input_mode,
        "scene": case.scene,
        "priority": case.priority,
        "precondition_steps": list(case.precondition_steps),
        "round_count": int(getattr(case, "round_count", 1) or 1),
        "rounds": [
            {
                "round_index": r.round_index,
                "source_row": r.source_row,
                "utterances": list(r.utterances),
                "expected": r.expected,
            }
            for r in (getattr(case, "rounds", None) or [])
        ],
        "steps": [
            {
                "text": s.text,
                "wait_sec": s.wait_sec,
                "round_index": int(getattr(s, "round_index", 1) or 1),
            }
            for s in case.steps
        ],
        "expected": case.expected,
        "exceptions": case.exceptions(),
    }
    (run_dir / "case.json").write_text(
        json.dumps(case_payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    _prog_device(
        case,
        index=case_index,
        total=case_total,
        device_status="running",
        device_label=f"预置条件（{case_index}/{case_total}）",
        status="running",
    )
    pre_info = prepare_case_precondition(
        case,
        cfg,
        adb=adb,
        previous_package=previous_package,
        cache=precondition_cache,
    )
    precondition_path = run_dir / "precondition.json"
    precondition_path.write_text(
        json.dumps(pre_info, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    opened_package = str(pre_info.get("opened_package") or "")
    scrcpy_args = list(cfg.capture.scrcpy_extra_args or [])
    recording_volume_settings = []
    if use_scrcpy and "--no-audio" not in scrcpy_args:
        for step in pre_info.get("steps", []):
            if step["source"] in ("deterministic:volume", "deterministic:mute"):
                setting = match_system_setting(step["text"])
                if setting is not None:
                    recording_volume_settings.append((step["text"], setting))

    _prog_device(
        case,
        index=case_index,
        total=case_total,
        device_status="running",
        device_label=f"{'准备文字指令' if text_mode else '合成语音'}（{case_index}/{case_total}）",
        status="running",
    )
    stimulus_steps: list[dict[str, Any]] = []
    total_execution = 0.0
    launch_packages = {}
    if cfg.run.skip_launch_ads:
        packages_path = cfg.precondition.resolved_packages_path()
        launch_packages = {**load_object_packages(packages_path), **load_packages_map(packages_path)}
    round_expectations = {round_.round_index: round_.expected.strip() for round_ in case.rounds}
    case_expectations = case.exceptions()
    for i, step in enumerate(case.steps, 1):
        audio_meta = {}
        duration = 0.0
        if not text_mode:
            tts = synthesize_with_library(
                step.text,
                steps_dir / f"step_{i:02d}.wav",
                backend=cfg.tts.backend,
                voice=cfg.tts.voice,
                rate=cfg.tts.rate,
                case_id=case.case_id,
                step_index=i,
                ffmpeg_path=cfg.capture.ffmpeg_path,
                fallback_sapi=bool(cfg.tts.fallback_sapi),
                prefer_library=bool(cfg.tts.prefer_library),
                library_dir=str(cfg.tts.library_dir or ""),
            )
            duration = tts.duration_sec or wav_duration_sec(Path(tts.path))
            audio_meta = {"wav": tts.path, "backend": tts.backend, "duration_sec": duration}
        wait_sec = float(step.wait_sec)
        if text_mode and cfg.latency.enabled:
            # Leave a full observation window before dispatching the next command.
            wait_sec = max(wait_sec, float(cfg.latency.window_sec))
        post = wait_sec
        if asr_enabled:
            post = max(post, float(cfg.asr.window_sec))
        if cfg.mos.enabled:
            post = max(post, float(cfg.mos.window_sec))
        launch_package = launch_package_from_utterance(step.text, launch_packages)
        if launch_package:
            next_step = case.steps[i] if i < len(case.steps) else None
            if next_step is not None and "跳过" in next_step.text:
                launch_package = ""  # Leave the control available for the next test utterance.
            else:
                post = max(post, LAUNCH_AD_WINDOW_SEC)
        total_execution += duration + post
        stimulus_steps.append(
            {
                "index": i,
                "text": step.text,
                "round_index": step.round_index,
                "expected": round_expectations.get(
                    step.round_index,
                    case_expectations[i - 1] if len(case_expectations) == len(case.steps) else "",
                ),
                "launch_package": launch_package,
                "wait_sec": wait_sec,
                **audio_meta,
            }
        )

    head = float(cfg.run.head_delay_sec)
    tail = float(cfg.run.tail_sec)
    wake_wait = max(0.0, float(cfg.run.wake_wait_sec))
    wake_dur_est = sum(recording["duration_sec"] + max(2.0, wake_wait) for recording in wake_recordings)
    # Allow time for ADB state reads, volume setup and text broadcasts.
    buffer_sec = 2.0 + (4.0 if text_mode else 2.0) * len(stimulus_steps)
    buffer_sec += 2.0 * len(recording_volume_settings)
    duration_sec = max(
        5,
        int(math_ceil(head + wake_dur_est + total_execution + tail + buffer_sec)),
    )

    remote_dir = cfg.capture.remote_dir.rstrip("/")
    remote_file = f"{remote_dir}/{cfg.capture.remote_filename.lstrip('/')}"
    remote_on_device = remote_file if remote_file.startswith("/") else f"/{remote_file}"
    local_video = run_dir / "capture.mp4"
    mos_from_video = _mos_use_video_deferred(cfg)

    if not use_scrcpy:
        adb.ensure_remote_dir(remote_dir)
        adb.rm_remote(remote_on_device)

    timeline: dict[str, Any] = {
        "clock_source": "s50_adb",
        "input_mode": input_mode,
        "head_delay_sec": head,
        "tail_sec": tail,
        "planned_duration_sec": duration_sec,
        "capture_backend": "scrcpy" if use_scrcpy else "screenrecord",
        "mos_source_plan": "video" if mos_from_video else "host_mic",
        "wake": None,
        "steps": [],
    }

    recording_label = "录屏+文字指令" if text_mode else "录屏+播报"
    _prog_device(
        case,
        index=case_index,
        total=case_total,
        device_status="running",
        device_label=f"{recording_label}{'（scrcpy）' if use_scrcpy else ''}（{case_index}/{case_total}）",
        status="running",
    )
    scrcpy_proc = None
    scrcpy_meta = None
    proc = None

    recording_reference = adb.device_system_time()
    last_device_time = recording_reference
    timeline["record_started_at"] = recording_reference.isoformat()

    def sample_device_time() -> tuple[str, float]:
        nonlocal last_device_time
        observed = adb.device_system_time()
        if observed < last_device_time:
            raise AdbError("设备系统时间回拨，无法对齐指令与录屏")
        last_device_time = observed
        return observed.isoformat(), round((observed - recording_reference).total_seconds(), 3)

    recording_timer = time.monotonic()
    if use_scrcpy:
        try:
            scrcpy_proc, scrcpy_meta = start_scrcpy_record(
                local_video,
                serial=serial,
                duration_sec=duration_sec,
                scrcpy_path=cfg.capture.scrcpy_path,
                adb_path=cfg.adb.adb_path,
                audio_codec=cfg.capture.scrcpy_audio_codec,
                audio_encoder=cfg.capture.scrcpy_audio_encoder,
                max_size=int(cfg.capture.scrcpy_max_size),
                video_bit_rate=str(cfg.capture.scrcpy_video_bit_rate),
                extra_args=scrcpy_args,
                require_audio=bool(cfg.capture.scrcpy_require_audio),
            )
        except ScrcpyError:
            stop_scrcpy_record(scrcpy_proc)
            raise
    else:
        proc = adb.screenrecord_start(remote_on_device, duration_sec)
    if head > 0:
        time.sleep(head)

    try:
        if recording_volume_settings:
            # scrcpy's output capture can move the media stream to an output
            # with its own volume index. Set the same baseline on that output.
            assert scrcpy_proc is not None and scrcpy_meta is not None
            wait_scrcpy_started(scrcpy_proc, scrcpy_meta)
            recording_volume_steps = []
            pre_info["recording_volume_steps"] = recording_volume_steps
            try:
                for text, setting in recording_volume_settings:
                    try:
                        commands = setting.apply(adb)
                    except AdbError as exc:
                        recording_volume_steps.append({"text": text, "ok": False, "error": str(exc)})
                        raise AdbError(f"录屏启动后重设「{text}」失败: {exc}") from exc
                    recording_volume_steps.append({"text": text, "ok": True, "commands": commands})
            finally:
                precondition_path.write_text(
                    json.dumps(pre_info, ensure_ascii=False, indent=2), encoding="utf-8"
                )
        if wake_enabled:
            wake_dir = run_dir / "wake_check"
            wake_dir.mkdir(parents=True, exist_ok=True)
            # At most 2 attempts: initial + one retry on model-declared failure.
            max_wake_attempts = len(wake_recordings)
            wake_ok = False
            wake_judge_backend = "mock" if judge_backend == "mock" else "vl"
            for attempt, recording in enumerate(wake_recordings, 1):
                _prog_device(
                    case,
                    index=case_index,
                    total=case_total,
                    device_status="running",
                    device_label=(
                        f"唤醒播报「{cfg.run.wake_text}」"
                        f"（{attempt}/{max_wake_attempts}）（{case_index}/{case_total}）"
                    ),
                    status="running",
                )
                before = wake_dir / f"attempt{attempt}_before.png"
                try:
                    adb.screencap_png(before)
                except AdbError as e:
                    print(f"[echo-eval][warn] wake before screencap: {e}", flush=True)
                wake_play_started, wake_offset = sample_device_time()
                play_audio_file(recording["path"], ffmpeg_path=cfg.capture.ffmpeg_path)
                wake_play_ended, wake_end_offset = sample_device_time()
                observe = max(1.5, min(wake_wait, 4.0)) if wake_wait > 0 else 2.0
                after_paths: list[str] = []
                # 2 frames in observe window
                for fi in range(2):
                    if fi == 0:
                        time.sleep(observe * 0.45)
                    else:
                        time.sleep(max(0.3, observe * 0.45))
                    ap = wake_dir / f"attempt{attempt}_after_{fi}.png"
                    try:
                        adb.screencap_png(ap)
                        after_paths.append(str(ap))
                    except AdbError as e:
                        print(f"[echo-eval][warn] wake after screencap: {e}", flush=True)
                remain = max(0.0, wake_wait - observe)
                if remain > 0:
                    time.sleep(remain)
                if wake_judge_backend == "mock":
                    verdict = evaluate_wake_images_mock(
                        before, after_paths, wake_text=str(cfg.run.wake_text)
                    )
                else:
                    verdict = evaluate_wake_images(
                        before, after_paths, wake_text=str(cfg.run.wake_text)
                    )
                # Overwrite previous wake record on retry.
                timeline["wake"] = {
                    "text": str(cfg.run.wake_text),
                    "wait_sec": wake_wait,
                    "wav": recording["path"],
                    "backend": "recording",
                    "recording_name": recording["name"],
                    "recording_id": recording["id"],
                    "duration_sec": recording["duration_sec"],
                    "play_started_at": wake_play_started,
                    "play_ended_at": wake_play_ended,
                    "play_offset_sec": wake_offset,
                    "play_end_offset_sec": wake_end_offset,
                    "judged": True,
                    "attempt": attempt,
                    "max_attempts": max_wake_attempts,
                    "status": verdict.get("status") or ("ok" if verdict.get("ok") else "failed"),
                    "ok": bool(verdict.get("ok")),
                    "reason": verdict.get("reason") or "",
                    "ui_changed": verdict.get("ui_changed"),
                    "has_bubble": verdict.get("has_bubble"),
                    "before": str(before),
                    "after": after_paths,
                    "note": "唤醒判定；失败可再试 1 次；最终失败跳过本条语料",
                }
                print(
                    f"[echo-eval] wake attempt={attempt}/{max_wake_attempts} "
                    f"ok={verdict.get('ok')} reason={verdict.get('reason') or ''}",
                    flush=True,
                )
                if verdict.get("ok"):
                    wake_ok = True
                    break
                if attempt >= max_wake_attempts:
                    break
                print(
                    f"[echo-eval] wake failed, retry once case={case.case_id}",
                    flush=True,
                )
            if not wake_ok:
                raise WakeFailed(
                    str((timeline.get("wake") or {}).get("reason") or "唤醒失败")
                )

        for step_i, item in enumerate(stimulus_steps, 1):
            _prog_device(
                case,
                index=case_index,
                total=case_total,
                device_status="running",
                device_label=f"{'下发' if text_mode else '播放'}第 {step_i}/{len(stimulus_steps)} 句（{case_index}/{case_total}）",
                status="running",
            )
            before_controls = read_system_snapshot(adb)
            started_at, start_offset = sample_device_time()
            if text_mode:
                adb.send_sec_control_text(item["text"])
            else:
                play_audio_file(item["wav"], ffmpeg_path=cfg.capture.ffmpeg_path)
            ended_at, end_offset = sample_device_time()
            if text_mode:
                timing = {
                    "broadcast_started_at": started_at,
                    "broadcast_start_offset_sec": start_offset,
                    "latency_started_at": ended_at,
                    "latency_start_offset_sec": end_offset,
                }
            else:
                timing = {
                    "play_started_at": started_at,
                    "play_offset_sec": start_offset,
                    "play_ended_at": ended_at,
                    "play_end_offset_sec": end_offset,
                }

            mos_info: dict[str, Any] = {"enabled": bool(cfg.mos.enabled)}
            mic_proc = None
            mic_meta = None
            if cfg.mos.enabled and mos_from_video:
                mos_info.update(
                    {
                        "source": "video",
                        "deferred": True,
                        "ok": True,
                        "path": "",
                        "window_sec": float(cfg.mos.window_sec),
                    }
                )
            elif cfg.mos.enabled:
                mos_wav = run_dir / "mos_audio" / f"step_{step_i:02d}.wav"
                try:
                    mic_proc, mic_meta = start_host_mic_record(
                        mos_wav,
                        duration_sec=float(cfg.mos.window_sec),
                        ffmpeg_path=cfg.capture.ffmpeg_path,
                        input_format=cfg.mos.input_format,
                        input_device=cfg.mos.input_device,
                        sample_rate=int(cfg.mos.sample_rate),
                    )
                    mos_info.update(host_mic_meta(mic_meta))
                    mos_info["source"] = "host_mic"
                except HostMicError as e:
                    mos_info.update(
                        {"ok": False, "error": str(e), "path": "", "source": "host_mic"}
                    )

            # ASR: live 现场截屏；offline 等视频就绪后抽帧；时延始终离线
            asr_mode = str(cfg.asr.capture_mode or "offline").strip().lower()
            post_info: dict[str, Any] = {
                "asr_enabled": asr_enabled,
                "asr_capture_mode": asr_mode,
                "latency_enabled": bool(cfg.latency.enabled),
                "latency_mode": "offline_after_pull",
            }
            post_elapsed = 0.0
            launch_ad = None
            if item["launch_package"]:
                ad_started = time.monotonic()
                launch_ad = skip_launch_ad(adb, item["launch_package"])
                post_elapsed = time.monotonic() - ad_started
            do_live_asr = asr_enabled and asr_mode in ("live", "hybrid")
            if do_live_asr:
                _prog_device(
                    case,
                    index=case_index,
                    total=case_total,
                    device_status="running",
                    device_label=(
                        f"ASR 采图 第 {step_i}/{len(stimulus_steps)} 句"
                        f"（{case_index}/{case_total}）"
                    ),
                    status="running",
                )
                poll = poll_post_speech(
                    adb,
                    run_dir / "post_speech_frames",
                    asr=cfg.asr,
                    latency=LatencyConfig(enabled=False),
                    ffmpeg_path=cfg.capture.ffmpeg_path,
                    step_index=step_i,
                )
                post_info.update(post_speech_meta(poll))
                post_elapsed += float(poll.elapsed_sec or 0.0)
            elif asr_enabled and asr_mode == "offline":
                # Keep wall time so on-screen transcript can appear in the recording.
                need = max(0, float(cfg.asr.window_sec) - post_elapsed)
                if need > 0:
                    time.sleep(need)
                post_elapsed += need
                post_info["asr"] = {
                    "enabled": True,
                    "mode": "offline_pending",
                    "paths": [],
                    "offsets_sec": [],
                    "count": 0,
                }

            mos_elapsed = 0.0
            if mic_proc is not None and mic_meta is not None:
                mic_meta = finish_host_mic_record(mic_proc, mic_meta)
                mos_info.update(host_mic_meta(mic_meta))
                mos_elapsed = float(cfg.mos.window_sec)
            elif cfg.mos.enabled and mos_from_video:
                # Keep wall time so assistant reply lands inside the video window.
                extra = max(0.0, float(cfg.mos.window_sec) - post_elapsed)
                if extra > 0:
                    time.sleep(extra)
                mos_elapsed = float(cfg.mos.window_sec)

            wait_sec = float(item["wait_sec"])
            if item["launch_package"]:
                wait_sec = max(wait_sec, LAUNCH_AD_WINDOW_SEC)
            remain_wait = max(0.0, wait_sec - max(post_elapsed, mos_elapsed))
            if remain_wait > 0:
                time.sleep(remain_wait)

            after_controls = read_system_snapshot(adb)

            asr_poll = post_info.get("asr") or {"enabled": asr_enabled}
            if asr_enabled:
                # normalize paths key for judge (compat with P1 field name)
                asr_poll = {
                    "enabled": True,
                    "paths": asr_poll.get("paths") or [],
                    "offsets_sec": asr_poll.get("offsets_sec") or [],
                    "early_stopped": asr_poll.get("early_stopped"),
                    "count": asr_poll.get("count"),
                }
            timeline["steps"].append(
                {
                    **item,
                    **timing,
                    "asr_poll": asr_poll,
                    "post_speech": post_info,
                    "mos_record": mos_info,
                    "device_state": {"before": before_controls, "after": after_controls},
                    "launch_ad": launch_ad,
                    "latency": {
                        "status": "pending_offline" if cfg.latency.enabled else "skipped",
                        "mode": "offline_video",
                    },
                }
            )
        if tail > 0:
            elapsed = time.monotonic() - recording_timer
            remain = duration_sec - elapsed
            time.sleep(max(0.0, min(tail, remain)))
        if use_scrcpy:
            assert scrcpy_proc is not None and scrcpy_meta is not None
            scrcpy_done = wait_scrcpy_record(
                scrcpy_proc,
                scrcpy_meta,
                ffmpeg_path=cfg.capture.ffmpeg_path,
            )
            timeline["scrcpy_record"] = {
                "audio": scrcpy_done.get("audio"),
                "returncode": scrcpy_done.get("returncode"),
                "warn": scrcpy_done.get("warn") or "",
                "ffprobe": scrcpy_done.get("ffprobe") or "",
                "stderr_tail": (scrcpy_done.get("stderr") or "")[-800:],
            }
        else:
            assert proc is not None
            adb.screenrecord_wait(proc, duration_sec=duration_sec)
    except Exception:
        if use_scrcpy:
            stop_scrcpy_record(scrcpy_proc)
        else:
            try:
                if proc is not None:
                    proc.kill()
            except Exception:
                pass
        raise

    if use_scrcpy:
        _prog_device(
            case,
            index=case_index,
            total=case_total,
            device_status="running",
            device_label=f"整理录屏（{case_index}/{case_total}）",
            status="running",
        )
        if not local_video.is_file():
            raise ScrcpyError(f"scrcpy 未写出 {local_video}")
        timeline["capture_audio"] = probe_has_audio(
            local_video, ffmpeg_path=cfg.capture.ffmpeg_path
        )
        if not timeline["capture_audio"]:
            warn = (timeline.get("scrcpy_record") or {}).get("warn") or ""
            print(
                f"[echo-eval][warn] capture.mp4 无音轨 case={case.case_id} "
                f"ffprobe={(timeline.get('scrcpy_record') or {}).get('ffprobe')} "
                f"{warn}",
                flush=True,
            )
    else:
        _prog_device(
            case,
            index=case_index,
            total=case_total,
            device_status="running",
            device_label=f"拉取录屏（{case_index}/{case_total}）",
            status="running",
        )
        adb.pull(_device_posix(remote_on_device), local_video)
        adb.rm_remote(remote_on_device)
        timeline["capture_audio"] = False

    # Deferred MOS: cut wav from capture.mp4 after recording is ready.
    if cfg.mos.enabled and mos_from_video:
        has_a = bool(timeline.get("capture_audio"))
        for step in timeline.get("steps") or []:
            if not isinstance(step, dict):
                continue
            rec = step.get("mos_record") or {}
            if not rec.get("deferred"):
                continue
            step_i = int(step.get("index") or 0)
            mos_wav = run_dir / "mos_audio" / f"step_{step_i:02d}.wav"
            if not has_a:
                if str(cfg.mos.source or "auto").strip().lower() == "auto":
                    # Fall back to empty; host mic already skipped this case.
                    rec.update(
                        {
                            "ok": False,
                            "deferred": False,
                            "error": "mp4 无音轨，auto 本趟未录主机麦",
                            "path": "",
                            "source": "video",
                        }
                    )
                else:
                    sc = timeline.get("scrcpy_record") or {}
                    hint = ""
                    if not sc.get("ffprobe") or "not found" in str(sc.get("ffprobe") or ""):
                        hint = "；请检查 PATH/ffmpeg_path 旁是否有 ffprobe"
                    elif sc.get("warn"):
                        hint = f"；{sc.get('warn')}"
                    rec.update(
                        {
                            "ok": False,
                            "deferred": False,
                            "error": f"capture.mp4 无音轨（no_audio_track）{hint}",
                            "path": "",
                            "source": "video",
                            "code": "no_audio_track",
                        }
                    )
                step["mos_record"] = rec
                continue
            try:
                start = float(step.get("latency_start_offset_sec", step.get("play_end_offset_sec")) or 0.0)
                extract_wav_segment(
                    local_video,
                    mos_wav,
                    start_sec=start,
                    duration_sec=float(cfg.mos.window_sec),
                    sample_rate=int(cfg.mos.sample_rate),
                    ffmpeg_path=cfg.capture.ffmpeg_path,
                )
                rec.update(
                    {
                        "ok": True,
                        "deferred": False,
                        "path": str(mos_wav),
                        "source": "video",
                        "start_sec": start,
                        "error": "",
                    }
                )
            except VideoAudioError as e:
                rec.update(
                    {
                        "ok": False,
                        "deferred": False,
                        "path": "",
                        "source": "video",
                        "error": str(e),
                    }
                )
            step["mos_record"] = rec

    # Offline / hybrid ASR: sample frames from capture.mp4 after recording.
    asr_mode_final = str(cfg.asr.capture_mode or "offline").strip().lower()
    if asr_enabled and asr_mode_final in ("offline", "hybrid") and local_video.is_file():
        asr_dir = run_dir / "asr_frames"
        for step in timeline.get("steps") or []:
            if not isinstance(step, dict):
                continue
            poll = step.get("asr_poll") if isinstance(step.get("asr_poll"), dict) else {}
            live_paths = [str(p) for p in (poll.get("paths") or []) if p]
            need_offline = asr_mode_final == "offline" or len(live_paths) < 2
            if not need_offline:
                continue
            start = float(step.get("play_end_offset_sec") or 0.0)
            offline = extract_asr_frames_from_video(
                local_video,
                asr_dir,
                start_sec=start,
                window_sec=float(cfg.asr.window_sec),
                interval_sec=float(cfg.asr.interval_sec),
                ffmpeg_path=cfg.capture.ffmpeg_path,
                step_index=int(step.get("index") or 0),
            )
            merged = live_paths + [str(p) for p in (offline.get("paths") or []) if p]
            seen_p: set[str] = set()
            uniq: list[str] = []
            for p in merged:
                if p not in seen_p:
                    seen_p.add(p)
                    uniq.append(p)
            step["asr_poll"] = {
                "enabled": True,
                "mode": offline.get("mode") or asr_mode_final,
                "paths": uniq,
                "offsets_sec": list(offline.get("offsets_sec") or []),
                "count": len(uniq),
                "early_stopped": bool(poll.get("early_stopped")),
                "offline": {
                    "ok": offline.get("ok"),
                    "count": offline.get("count"),
                    "error": offline.get("error") or "",
                },
            }

    _prog_device(
        case,
        index=case_index,
        total=case_total,
        device_status="running",
        device_label=f"回桌面（{case_index}/{case_total}）",
        status="running",
    )
    home_after_pull = _return_to_system_home(
        cfg, adb=adb, case_id=case.case_id, phase="after_pull", wait=True
    )
    timeline["return_home_after_pull"] = home_after_pull
    (run_dir / "timeline.json").write_text(
        json.dumps(timeline, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    update_case(
        index=case_index,
        case_id=case.case_id,
        name=case.name,
        status="running",
        device_status="done",
        device_label="设备执行完成",
        judge_status="queued",
        judge_label="排队等待评判",
        run_dir=str(run_dir),
        phase="queued_judge",
        phase_label="设备完成 · 评判排队",
        touch_device_current=True,
    )

    return _DeviceCapture(
        case=case,
        case_index=case_index,
        case_total=case_total,
        run_dir=run_dir,
        local_video=local_video,
        timeline=timeline,
        tts_meta=[] if text_mode else stimulus_steps,
        home_after_pull=home_after_pull,
        extract_frames_flag=extract_frames_flag,
        opened_package=opened_package,
        precondition_info=pre_info,
    )


def judge_one_capture(
    cap: _DeviceCapture,
    cfg: AppConfig,
    *,
    judge_backend: JudgeBackend = "auto",
) -> RunResult:
    """Background: extract frames + VL/mock judge + report. Failures become error results."""
    case = cap.case
    idx = cap.case_index
    input_mode = cap.timeline.get("input_mode", "voice")
    text_mode = input_mode == "text"
    asr_enabled = cfg.asr.enabled and not text_mode
    try:
        _prog_judge(
            case,
            index=idx,
            judge_status="running",
            judge_label="抽帧中",
            status="running",
        )
        frame_paths: list[str] = []
        frames_dir = cap.run_dir / "frames"
        if cap.extract_frames_flag and cfg.capture.fps > 0:
            frames = extract_frames(
                cap.local_video,
                frames_dir,
                fps=cfg.capture.fps,
                ffmpeg_path=cfg.capture.ffmpeg_path,
            )
            frame_paths = [str(p) for p in frames]

        expects = case.exceptions()
        if not expects:
            raise JudgeError(f"用例 {case.case_id} 无预期结果，无法评判")

        _prog_judge(
            case,
            index=idx,
            judge_status="running",
            judge_label="VL/mock 评判中",
            status="running",
        )
        steps = cap.timeline.get("steps", [])
        case_context = {
            "input_mode": input_mode,
            "precondition_steps": case.precondition_steps,
            "case_device_state": {
                "before": (steps[0].get("device_state") or {}).get("before") if steps else None,
                "after": (steps[-1].get("device_state") or {}).get("after") if steps else None,
            },
            "steps": [
                {
                    "step_index": step["index"],
                    "round_index": step["round_index"],
                    "utterance": step["text"],
                    "expected": step["expected"],
                    "device_state": step.get("device_state"),
                }
                for step in steps
            ],
        }
        evaluation = judge_images(
            exceptions=expects, run_dir=cap.run_dir, backend=judge_backend, case_context=case_context
        )
        passed = evaluation.get("passed")

        asr_summary: dict[str, Any] = {
            "enabled": asr_enabled,
            "total": 0,
            "passed": 0,
            "failed": 0,
            "accuracy": None,
            "utterances": [],
        }
        if asr_enabled:
            _prog_judge(
                case,
                index=idx,
                judge_status="running",
                judge_label="ASR 准确率评判中",
                status="running",
            )
            step_rows = (cap.timeline or {}).get("steps") or []
            asr_out_dir = cap.run_dir / "asr"
            asr_out_dir.mkdir(parents=True, exist_ok=True)
            for step in step_rows:
                if not isinstance(step, dict):
                    continue
                spoken = str(step.get("text") or "")
                poll = step.get("asr_poll") or {}
                paths = [str(p) for p in (poll.get("paths") or []) if p]
                try:
                    asr_eval = judge_asr_utterance(
                        spoken_text=spoken,
                        image_paths=paths,
                        backend=judge_backend,
                        ignore_texts=list(cfg.asr.ignore_texts),
                        write_path=asr_out_dir / f"step_{int(step.get('index') or 0):02d}.json",
                    )
                except Exception as e:
                    asr_eval = {
                        "passed": False,
                        "result_parsed": {
                            "match": False,
                            "recognized_text": "",
                            "spoken_text": spoken,
                            "reason": f"ASR 评判异常: {e}",
                        },
                        "backend": judge_backend,
                    }
                parsed = asr_eval.get("result_parsed") if isinstance(asr_eval, dict) else {}
                if not isinstance(parsed, dict):
                    parsed = {}
                ok = bool(asr_eval.get("passed")) if isinstance(asr_eval, dict) else False
                asr_summary["total"] += 1
                if ok:
                    asr_summary["passed"] += 1
                else:
                    asr_summary["failed"] += 1
                asr_summary["utterances"].append(
                    {
                        "index": step.get("index"),
                        "spoken_text": spoken,
                        "recognized_text": parsed.get("recognized_text") or "",
                        "passed": ok,
                        "reason": parsed.get("reason") or "",
                        "backend": asr_eval.get("backend") if isinstance(asr_eval, dict) else "",
                        "image_count": len(paths),
                        "early_stopped": bool(poll.get("early_stopped")),
                        "evaluation_path": (
                            asr_eval.get("evaluation_path") if isinstance(asr_eval, dict) else ""
                        ),
                    }
                )
            if asr_summary["total"] > 0:
                asr_summary["accuracy"] = round(
                    asr_summary["passed"] / float(asr_summary["total"]), 4
                )
            (cap.run_dir / "asr_summary.json").write_text(
                json.dumps(asr_summary, ensure_ascii=False, indent=2), encoding="utf-8"
            )

        latency_summary: dict[str, Any] = {
            "enabled": bool(cfg.latency.enabled),
            "mode": "offline_video",
            "start_event": "text_broadcast_return" if text_mode else "voice_playback_end",
            "total": 0,
            "measured": 0,
            "no_action": 0,
            "mean_sec": None,
            "utterances": [],
        }
        if cfg.latency.enabled:
            _prog_judge(
                case,
                index=idx,
                judge_status="running",
                judge_label="离线时延（录像抽帧）",
                status="running",
            )
            vals: list[float] = []
            lat_dir = cap.run_dir / "latency_frames"
            step_rows = list((cap.timeline or {}).get("steps") or [])
            for step in step_rows:
                if not isinstance(step, dict):
                    continue
                start_offset = step.get("latency_start_offset_sec" if text_mode else "play_end_offset_sec")
                baseline_offset = step.get("broadcast_start_offset_sec" if text_mode else "play_offset_sec")
                try:
                    lat = measure_latency_offline(
                        cap.local_video,
                        play_end_offset_sec=float(start_offset if start_offset is not None else 0.0),
                        play_start_offset_sec=(
                            float(baseline_offset) if baseline_offset is not None else None
                        ),
                        latency=cfg.latency,
                        out_dir=lat_dir,
                        step_index=int(step.get("index") or 0),
                        ffmpeg_path=cfg.capture.ffmpeg_path,
                    )
                except Exception as e:
                    lat = {
                        "enabled": True,
                        "status": "error",
                        "latency_sec": None,
                        "action_frame": "",
                        "action_offset_sec": None,
                        "mode": "offline_video",
                        "error": str(e),
                    }
                if text_mode:
                    lat.pop("play_end_offset_sec", None)
                    lat["latency_start_offset_sec"] = start_offset
                step["latency"] = lat
                status = str(lat.get("status") or "no_action")
                sec = lat.get("latency_sec")
                latency_summary["total"] += 1
                if status == "measured" and sec is not None:
                    latency_summary["measured"] += 1
                    vals.append(float(sec))
                elif status == "no_action":
                    latency_summary["no_action"] += 1
                latency_summary["utterances"].append(
                    {
                        "index": step.get("index"),
                        "status": status,
                        "latency_sec": sec,
                        "start_offset_sec": start_offset,
                        "action_frame": lat.get("action_frame") or "",
                        "action_offset_sec": lat.get("action_offset_sec"),
                        "mode": lat.get("mode") or "offline_video",
                        "error": lat.get("error") or "",
                    }
                )
            if vals:
                latency_summary["mean_sec"] = round(sum(vals) / len(vals), 2)
            # Persist updated timeline latency fields
            try:
                tl_path = cap.run_dir / "timeline.json"
                if tl_path.is_file() and cap.timeline is not None:
                    tl_path.write_text(
                        json.dumps(cap.timeline, ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )
            except OSError:
                pass
            (cap.run_dir / "latency_summary.json").write_text(
                json.dumps(latency_summary, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

        mos_summary: dict[str, Any] = {
            "enabled": bool(cfg.mos.enabled),
            "total": 0,
            "scored": 0,
            "na": 0,
            "mean_mos": None,
            "utterances": [],
        }
        if cfg.mos.enabled:
            _prog_judge(
                case,
                index=idx,
                judge_status="running",
                judge_label="TTS MOS 评判中",
                status="running",
            )
            mos_out = cap.run_dir / "mos"
            mos_out.mkdir(parents=True, exist_ok=True)
            scores: list[float] = []
            for step in (cap.timeline or {}).get("steps") or []:
                if not isinstance(step, dict):
                    continue
                rec = step.get("mos_record") or {}
                wav = rec.get("path") if rec.get("ok") else None
                try:
                    mos_eval = judge_mos_utterance(
                        wav_path=wav,
                        backend="mock" if judge_backend == "mock" else "heuristic",
                        min_speech_sec=float(cfg.mos.min_speech_sec),
                        ignore_non_speech=bool(cfg.mos.ignore_non_speech),
                        write_path=mos_out / f"step_{int(step.get('index') or 0):02d}.json",
                    )
                except Exception as e:
                    mos_eval = {
                        "status": "error",
                        "mos": None,
                        "reason": str(e),
                        "na": False,
                        "passed": False,
                    }
                status = str(mos_eval.get("status") or "error")
                mos_summary["total"] += 1
                if status == "scored" and mos_eval.get("mos") is not None:
                    mos_summary["scored"] += 1
                    scores.append(float(mos_eval["mos"]))
                elif status == "no_speech" or mos_eval.get("na"):
                    mos_summary["na"] += 1
                mos_summary["utterances"].append(
                    {
                        "index": step.get("index"),
                        "status": status,
                        "mos": mos_eval.get("mos"),
                        "reason": mos_eval.get("reason") or "",
                        "wav_path": mos_eval.get("wav_path") or "",
                        "record_error": rec.get("error") or "",
                    }
                )
            if scores:
                mos_summary["mean_mos"] = round(sum(scores) / len(scores), 2)
            (cap.run_dir / "mos_summary.json").write_text(
                json.dumps(mos_summary, ensure_ascii=False, indent=2), encoding="utf-8"
            )

        report_path = cap.run_dir / "report.md"
        payload = {
            "passed": passed,
            "input_mode": input_mode,
            "judge_backend": evaluation.get("backend"),
            "run_dir": str(cap.run_dir),
            "evaluation": evaluation,
            "asr": asr_summary,
            "latency": latency_summary,
            "mos": mos_summary,
            "tts": cap.tts_meta,
            "frame_count": len(frame_paths),
            "return_home_after_pull": cap.home_after_pull,
            "judge_async": bool(cfg.run.judge_async),
        }
        _write_report(report_path, case, payload)
        (cap.run_dir / "run_meta.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (cap.run_dir / "timeline.json").write_text(
            json.dumps(cap.timeline, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        final_status = (
            "passed" if passed is True else ("failed" if passed is False else "error")
        )
        review = "评判未返回有效结果" if passed is None else ""
        _prog_judge(
            case,
            index=idx,
            judge_status=final_status,
            judge_label=review or "评判完成",
            status=final_status,
            run_dir=cap.run_dir,
        )
        return RunResult(
            case_id=case.case_id,
            name=case.name,
            passed=passed if isinstance(passed, bool) else None,
            run_dir=str(cap.run_dir),
            error=review,
            evaluation_path=str(evaluation.get("evaluation_path") or ""),
            report_path=str(report_path),
        )
    except Exception as e:
        err = str(e)
        print(f"[echo-eval][warn] judge failed case={case.case_id}: {err}", flush=True)
        _prog_judge(
            case,
            index=idx,
            judge_status="error",
            judge_label=f"评判失败: {err[:80]}",
            status="error",
            run_dir=cap.run_dir,
        )
        report_path = cap.run_dir / "report.md"
        payload = {
            "passed": None,
            "input_mode": input_mode,
            "run_dir": str(cap.run_dir),
            "error": err,
            "tts": cap.tts_meta,
        }
        try:
            _write_report(report_path, case, payload)
            (cap.run_dir / "run_meta.json").write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except Exception:
            pass
        return RunResult(
            case_id=case.case_id,
            name=case.name,
            passed=None,
            run_dir=str(cap.run_dir),
            error=err,
            report_path=str(report_path) if report_path.exists() else "",
        )


def run_one_case(
    case: EvalCase,
    cfg: AppConfig,
    *,
    judge_backend: JudgeBackend = "auto",
    extract_frames_flag: bool = True,
    case_index: int = 1,
    case_total: int = 1,
    previous_package: str = "",
    precondition_cache: PreconditionCache | None = None,
) -> RunResult:
    """Synchronous path (device + judge). Used when judge_async is false."""
    cap = capture_one_case(
        case,
        cfg,
        case_index=case_index,
        case_total=case_total,
        extract_frames_flag=extract_frames_flag,
        previous_package=previous_package,
        precondition_cache=precondition_cache,
        judge_backend=judge_backend,
    )
    return judge_one_capture(cap, cfg, judge_backend=judge_backend)


def _mark_wake_failed(
    case: EvalCase,
    *,
    index: int,
    total: int,
    reason: str,
) -> RunResult:
    msg = f"唤醒失败: {reason}" if reason else "唤醒失败"
    print(f"[echo-eval][wake_failed] {case.case_id}: {msg}", flush=True)
    update_case(
        index=index,
        case_id=case.case_id,
        name=case.name,
        status="error",
        device_status="error",
        device_label=(msg[:100] if msg else "唤醒失败"),
        judge_status="skipped",
        judge_label="跳过（唤醒失败）",
        phase="wake_failed",
        phase_label=f"唤醒失败（{index}/{total}）",
        touch_device_current=True,
    )
    return RunResult(
        case_id=case.case_id,
        name=case.name,
        passed=None,
        run_dir="",
        error=msg,
    )


def _mark_case_skipped(
    case: EvalCase,
    *,
    index: int,
    total: int,
    reason: str,
) -> RunResult:
    print(f"[echo-eval][skip] {case.case_id}: {reason}", flush=True)
    update_case(
        index=index,
        case_id=case.case_id,
        name=case.name,
        status="error",
        device_status="skipped",
        device_label=(reason[:80] if reason else "预置未就绪，已跳过"),
        judge_status="skipped",
        judge_label="跳过",
        phase="skipped",
        phase_label=f"跳过（{index}/{total}）",
        touch_device_current=True,
    )
    return RunResult(
        case_id=case.case_id,
        name=case.name,
        passed=None,
        run_dir="",
        error=reason,
    )


def run_excel(
    excel_path: Path | str,
    *,
    config_path: Path | str | None = None,
    case_id: str | None = None,
    judge_backend: JudgeBackend = "auto",
    fail_fast: bool = False,
    extract_frames_flag: bool = True,
) -> BatchSummary:
    cfg = load_config(config_path) if config_path else load_config()
    if cfg.run.wake_enabled and not cfg.run.use_text_interface:
        require_wake_audio()
    print(
        f"[echo-eval] run_excel return_home_after_case={cfg.run.return_home_after_case} "
        f"input_mode={'text' if cfg.run.use_text_interface else 'voice'} "
        f"return_home_wait_sec={cfg.run.return_home_wait_sec} "
        f"judge_async={cfg.run.judge_async} judge_parallel={cfg.run.judge_parallel} "
        f"precondition.enabled={cfg.precondition.enabled} "
        f"verify_after_replay={cfg.precondition.verify_after_replay} "
        f"serial={cfg.adb.resolved_serial}",
        flush=True,
    )
    cases = load_cases(
        excel_path,
        case_id=case_id,
        default_wait_sec=float(cfg.run.step_wait_sec),
    )
    if not cases:
        raise ValueError(f"未解析到任何用例: {excel_path}")
    multi = sum(1 for c in cases if getattr(c, "round_count", 1) > 1)
    print(
        f"[echo-eval] loaded {len(cases)} case(s) from {excel_path} "
        f"(same-ID rows merged; multi-round={multi})",
        flush=True,
    )

    pre_cache = PreconditionCache(cfg.precondition.resolved_cache_dir())
    skip_ids: set[str] = set()
    skip_reasons: dict[str, str] = {}
    if cfg.precondition.enabled and cfg.precondition.coverage_check:
        report = build_coverage_report(
            cases, cfg=cfg.precondition, cache=pre_cache
        )
        print_coverage_report(
            report, cache_path=str(pre_cache.path.resolve())
        )
        skip_ids = report.skip_case_ids
        skip_reasons = {
            c.case_id: c.skip_reason for c in report.cases if c.skip
        }

    init_progress(
        [
            (
                c.case_id,
                (
                    f"{c.name}（{c.round_count}轮）"
                    if getattr(c, "round_count", 1) > 1
                    else c.name
                ),
            )
            for c in cases
        ]
    )
    summary = BatchSummary(
        excel=str(Path(excel_path).resolve()),
        started_at=datetime.now(timezone.utc).isoformat(),
    )
    total = len(cases)
    async_mode = bool(cfg.run.judge_async)
    workers = max(1, int(cfg.run.judge_parallel))
    packages = load_packages_map(cfg.precondition.resolved_packages_path())
    object_packages = load_object_packages(cfg.precondition.resolved_packages_path())
    previous_package = ""

    if not async_mode:
        for idx, case in enumerate(cases, 1):
            wait_if_paused()
            if case.case_id in skip_ids:
                reason = skip_reasons.get(
                    case.case_id, f"预置条件未就绪，跳过用例 {case.case_id}"
                )
                summary.results.append(
                    _mark_case_skipped(case, index=idx, total=total, reason=reason)
                )
                continue
            try:
                result = run_one_case(
                    case,
                    cfg,
                    judge_backend=judge_backend,
                    extract_frames_flag=extract_frames_flag,
                    case_index=idx,
                    case_total=total,
                    previous_package=previous_package,
                    precondition_cache=pre_cache,
                )
                previous_package = resolve_opened_package(
                    case, packages=packages, object_packages=object_packages
                )
            except PreconditionSkip as e:
                result = _mark_case_skipped(
                    case, index=idx, total=total, reason=str(e)
                )
            except WakeFailed as e:
                result = _mark_wake_failed(
                    case, index=idx, total=total, reason=str(e)
                )
                _return_to_system_home(
                    cfg, case_id=case.case_id, phase="after_wake_failed", wait=True
                )
            except Exception as e:
                err = str(e).strip() or type(e).__name__
                print(
                    f"[echo-eval] device error case={case.case_id} ({idx}/{total}): {err}",
                    flush=True,
                )
                result = RunResult(
                    case_id=case.case_id,
                    name=case.name,
                    passed=None,
                    run_dir="",
                    error=err,
                )
                short = err if len(err) <= 120 else err[:117] + "…"
                update_case(
                    index=idx,
                    case_id=case.case_id,
                    name=case.name,
                    status="error",
                    device_status="error",
                    device_label=f"设备执行失败：{short}",
                    judge_status="skipped",
                    judge_label="跳过",
                    phase="error",
                    phase_label=f"错误（{idx}/{total}）",
                    touch_device_current=True,
                )
                _return_to_system_home(
                    cfg, case_id=case.case_id, phase="after_error", wait=True
                )
            summary.results.append(result)
            if fail_fast and result.error:
                break
        finish_batch()
    else:
        # Device serial + background judge pool (TestApp-style).
        futures = []
        results_by_index: dict[int, RunResult] = {}
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for idx, case in enumerate(cases, 1):
                wait_if_paused()
                if case.case_id in skip_ids:
                    reason = skip_reasons.get(
                        case.case_id, f"预置条件未就绪，跳过用例 {case.case_id}"
                    )
                    results_by_index[idx] = _mark_case_skipped(
                        case, index=idx, total=total, reason=reason
                    )
                    continue
                try:
                    cap = capture_one_case(
                        case,
                        cfg,
                        case_index=idx,
                        case_total=total,
                        extract_frames_flag=extract_frames_flag,
                        previous_package=previous_package,
                        precondition_cache=pre_cache,
                        judge_backend=judge_backend,
                    )
                    previous_package = cap.opened_package or resolve_opened_package(
                        case, packages=packages, object_packages=object_packages
                    )
                    fut = pool.submit(
                        judge_one_capture,
                        cap,
                        cfg,
                        judge_backend=judge_backend,
                    )
                    futures.append((idx, case, fut))
                    print(
                        f"[echo-eval] queued judge case={case.case_id} "
                        f"({idx}/{total}) workers={workers}",
                        flush=True,
                    )
                except PreconditionSkip as e:
                    results_by_index[idx] = _mark_case_skipped(
                        case, index=idx, total=total, reason=str(e)
                    )
                except WakeFailed as e:
                    results_by_index[idx] = _mark_wake_failed(
                        case, index=idx, total=total, reason=str(e)
                    )
                    _return_to_system_home(
                        cfg, case_id=case.case_id, phase="after_wake_failed", wait=True
                    )
                except Exception as e:
                    result = RunResult(
                        case_id=case.case_id,
                        name=case.name,
                        passed=None,
                        run_dir="",
                        error=str(e),
                    )
                    results_by_index[idx] = result
                    update_case(
                        index=idx,
                        case_id=case.case_id,
                        name=case.name,
                        status="error",
                        device_status="error",
                        device_label="设备执行失败",
                        judge_status="skipped",
                        judge_label="跳过",
                        phase="error",
                        phase_label=f"设备错误（{idx}/{total}）",
                        touch_device_current=True,
                    )
                    _return_to_system_home(
                        cfg, case_id=case.case_id, phase="after_error", wait=True
                    )
                    # B1: device fail_fast only stops further device runs;
                    # already-queued judges still finish.
                    if fail_fast:
                        print(
                            f"[echo-eval] fail_fast: stop further device cases "
                            f"after {case.case_id}",
                            flush=True,
                        )
                        break

            set_batch_phase(
                phase="judging",
                phase_label=f"设备侧已结束，等待评判完成（并行={workers}）",
            )
            for idx, case, fut in futures:
                try:
                    results_by_index[idx] = fut.result()
                except Exception as e:
                    results_by_index[idx] = RunResult(
                        case_id=case.case_id,
                        name=case.name,
                        passed=None,
                        run_dir="",
                        error=str(e),
                    )
                    _prog_judge(
                        case,
                        index=idx,
                        judge_status="error",
                        judge_label=str(e)[:80],
                        status="error",
                    )

        for idx in sorted(results_by_index):
            summary.results.append(results_by_index[idx])
        finish_batch()

    summary.finished_at = datetime.now(timezone.utc).isoformat()
    out_dir = cfg.capture.local_root() / f"batch_{_run_id()}"
    out_dir.mkdir(parents=True, exist_ok=True)
    summary_path = out_dir / "summary.json"
    summary.summary_path = str(summary_path)
    summary_path.write_text(
        json.dumps(
            {
                "excel": summary.excel,
                "started_at": summary.started_at,
                "finished_at": summary.finished_at,
                "passed": summary.passed_count,
                "failed": summary.failed_count,
                "errors": summary.error_count,
                "judge_async": async_mode,
                "judge_parallel": workers if async_mode else 1,
                "precondition": {
                    "enabled": cfg.precondition.enabled,
                    "coverage_check": cfg.precondition.coverage_check,
                    "verify_after_replay": cfg.precondition.verify_after_replay,
                    "skipped_case_ids": sorted(skip_ids),
                },
                "results": [asdict(r) for r in summary.results],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return summary
