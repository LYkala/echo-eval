"""Health of unattended dialogue capture. These signals never change a score."""
from collections import deque
from contextlib import suppress
import subprocess

from echo_eval.desktop_session import check_stop
from echo_eval.device.logs import PACKAGE
from echo_eval.runner import progress
from echo_eval.runner.dialogue_text import IDENTITY, joined_parts
from echo_eval.s50_local.device import Bridge, SERVICE


SILENT = "no_recognition"
STALLED = "no_response"
CAPTION = "caption_without_output"
HEALTHY = "response"
ACTIONS = {1: "重新建会", 2: "重启后台唤醒服务", 3: "重启语音助手应用"}


class RecoveryConflict(RuntimeError):
    """An ownership or idle check failed. Do not escalate the intervention."""


def enabled(args):
    # A batch may mix ordinary cases with a few planned interruptions. Recovery
    # runs only at a case/segment boundary, after capture has released its mic.
    return (getattr(args, "unattended", False) and getattr(args, "wake_mode", None) == "adb"
            and not getattr(args, "voiceprint_dir", None))


def signal(row, events, *, barge=False):
    """Only use positive capture evidence. Missing text is not proof of silence."""
    wake = row.get("wake_event") or {}
    diagnostic = row.get("window_diagnostics") or {}
    if (not row.get("question_playback_completed") or wake.get("event") != "WAKE_ACCEPTED"
            or not wake.get("request_id") or not wake.get("device_pid")
            or row.get("outcome") in ("capture_error", "interrupted")
            or row.get("planned_interruption") or row.get("barge_output")
            or diagnostic.get("timing_log_setup") == "unavailable"):
        return None
    owned = {e.get("event") for e in events if e.get("request_id") == wake["request_id"]
             and e.get("generation") == wake.get("generation") and e.get("run") == wake.get("run")}
    kinds = {e.get("event") for e in events}
    if "TTS_FIRST_OUTPUT" in owned and "ASR_FINAL" in owned and row.get("asr_text"):
        return HEALTHY
    # Overlap intentionally changes the ASR/TTS window. Never escalate on
    # silence, missing audio or a stalled response in an interruption case.
    if barge or row.get("barge_delay_actual_ms") is not None:
        return None
    if "TTS_FIRST_OUTPUT" in kinds or row.get("tts_first_output") or row.get("audio_in_window"):
        return None
    if row.get("reply_text") or kinds.intersection({"TTS_TEXT", "TTS_TEXT_PROGRESS", "TTS_FIRST_AUDIO"}):
        return CAPTION
    if (row.get("recording_end_reason") == "no_progress_timeout" and "ASR_FINAL" in owned
            and row.get("asr_text") and diagnostic.get("user_turns")):
        return STALLED
    if (diagnostic.get("timing_log_setup") in ("enabled", "already_enabled")
            and row.get("wake_confirmed") and "AUDIO_FIRST_SENT" in owned and not row.get("asr_text")
            and not any(k and k.startswith("ASR_") for k in kinds)
            and row.get("recording_end_reason") == "session_finished"):
        return SILENT
    return None


def complete_caption_without_output(row, events):
    """Require intact final text and a complete observation window for this request."""
    wake = row.get("wake_event") or {}
    start = row.get("question_event_index")
    if (row.get("health_signal") != CAPTION or not row.get("question_playback_completed")
            or row.get("recording_end_reason") not in ("session_finished", "no_progress_timeout")
            or (row.get("window_diagnostics") or {}).get("timing_log_setup") not in ("enabled", "already_enabled")
            or not row.get("asr_text") or row.get("tts_first_output") or row.get("audio_in_window")
            or row.get("planned_interruption") or row.get("barge_output") or row.get("barge_delay_actual_ms") is not None
            or not all(wake.get(k) for k in ("device_pid", "run", "request_id")) or wake.get("generation") is None
            or type(start) is not int or not 0 <= start < len(events)
            or any(e.get("event") in ("TTS_FIRST_AUDIO", "TTS_FIRST_OUTPUT") for e in events)):
        return False
    groups = {}
    for e in events[start:]:
        if (e.get("event") not in ("ASR_FINAL", "TTS_TEXT") or e.get("complete") is not True
                or e.get("interrupted") is not False or e.get("gap") or e.get("suppressed")
                or any(e.get(k) != wake[k] for k in ("run", "generation", "request_id"))
                or e.get("device_pid", wake["device_pid"]) != wake["device_pid"]
                or not e.get("session_id") or wake.get("session_id") not in (None, e["session_id"])):
            continue
        identity = tuple(e.get(k) for k in IDENTITY)
        if any(type(value) not in (str, int, type(None)) for value in identity):
            return False
        groups.setdefault(identity, []).append(e)
    sessions = {}
    for parts in groups.values():
        if (joined_parts(parts) or "").strip():
            sessions.setdefault(parts[0]["session_id"], set()).add(parts[0]["event"])
    return any(kinds == {"ASR_FINAL", "TTS_TEXT"} for kinds in sessions.values())


def stalled_pair(rows):
    if len(rows) < 2:
        return False
    left, right = rows[-2:]
    wake = left.get("wake_event") or {}
    other = right.get("wake_event") or {}
    return (all(t.get("health_signal") == STALLED and not t.get("reply_text")
                and not t.get("tts_first_output") and not t.get("barge_output")
                and t.get("barge_delay_actual_ms") is None and not t.get("planned_interruption")
                for t in (left, right))
            and bool(wake.get("request_id"))
            and all(wake.get(k) == other.get(k) for k in ("request_id", "generation", "run", "device_pid")))


def pin(adb):
    """Pin before the first case. Never adopt a new device during recovery."""
    if not isinstance(getattr(adb, "adb_bin", None), str) or not adb.serial:
        return None
    with suppress(OSError, RuntimeError, subprocess.TimeoutExpired):
        return Bridge(adb.adb_bin).select(adb.serial)
    return None


def check_device(device, adb):
    if device.serial != adb.serial:
        raise RecoveryConflict("ADB 目标已改变")
    current = device.bridge.select(adb.serial)
    if current.identity != device.identity:
        raise RecoveryConflict("设备标识已改变，禁止恢复")
    return current


def restart(device, site, pid, level):
    """No installation, locale change or data clearing. Use the pinned ADB transport."""
    if level not in (2, 3):
        raise ValueError("无效的重启级别")
    device.guard()
    if device.pid() != str(pid):
        raise RecoveryConflict("恢复前进程已变化")
    if not device.idle(site, str(pid), ready=True):
        raise RecoveryConflict("重启前助手已不再空闲")
    if level == 2:
        # Some S50 builds return 255 even with the explicit success message.
        command = (f'out=$(am stopservice --user 0 -n {SERVICE} 2>&1); rc=$?; '
                   'if [ "$rc" -ne 0 ]; then case "$out" in *"Service stopped"*) ;; *) exit 1 ;; esac; fi')
    else:
        command = f"am force-stop --user 0 {PACKAGE} || exit 1"
    check_stop()
    # Check the PID again on the device immediately before acting.
    device.shell(f'[ "$(pidof {PACKAGE})" = "{int(pid)}" ] || exit 1; {command}; echo done', timeout=10)
    new_pid = device.start(site)
    if level == 3 and str(new_pid) == str(pid):
        raise RuntimeError("未确认助手进程已更换")
    return int(new_pid)


class BatchHealth:
    """Count once per newly sealed turn, across case and resumed-segment boundaries."""

    def __init__(self, recovery):
        self.recovery = recovery
        self.silent = deque(maxlen=3)
        self.caption_seen = set()
        self.caption_process = self.caption_request = None
        self.caption_streak = 0
        self.level = self.pending = self.restarts = 0
        self.stop = ""
        self.verifying = False

    def request(self, case, level, reason, **fields):
        if level > 3 or (level == 3 and self.restarts >= 3):
            self.stop = "恢复后仍持续异常或已达重启上限，保留未播放问句"
            self.recovery.log(case, "health_stop", reason=self.stop, **fields)
            return
        self.pending = max(self.pending, level)
        self.recovery.log(case, "health_alert", reason=reason, action=ACTIONS[self.pending], **fields)

    def begin(self, case, level, pid):
        self.pending = 0
        self.level = level
        self.verifying = True
        self.silent.clear()
        if level == 3:
            self.restarts += 1
        self.recovery.log(case, "health_action", action=ACTIONS[level], pid=pid, restarts=self.restarts)
        label = f"用例 {case.case_id} 设备恢复：{ACTIONS[level]}，须验证新会话"
        progress.set_batch_phase(phase="waiting_ready", phase_label=label)
        print(label, flush=True)

    def restart_failed(self, case, level, exc):
        self.recovery.log(case, "health_restart_failed", action=ACTIONS[level], reason=str(exc))
        self.request(case, level + 1, "重启后未确认待唤醒状态")

    def observe_caption(self, case, row):
        # This warning is independent of the recovery ladder, including during a resume.
        key = case.case_id, row.get("turn")
        if key in self.caption_seen:
            return
        self.caption_seen.add(key)
        wake = row.get("wake_event") or {}
        process = wake.get("device_pid"), wake.get("run")
        eligible = (row.get("complete_caption_without_output") is True
                    and row.get("health_signal") == CAPTION and not row.get("tts_first_output")
                    and not row.get("planned_interruption") and not row.get("barge_output")
                    and row.get("barge_delay_actual_ms") is None and all(process) and wake.get("request_id"))
        if not eligible or process != self.caption_process:
            self.caption_streak = 0
            self.caption_request = None
        self.caption_process = process
        if not eligible or self.caption_request == wake["request_id"]:
            return
        self.caption_request = wake["request_id"]
        self.caption_streak += 1
        if self.caption_streak == 2:
            message = "连续两个请求有完整字幕，未见音频首包或首播，请核对设备播报和连接状态"
            self.recovery.log(case, "caption_warning", turn=row.get("turn"), reason=message)
            print(f"用例 {case.case_id} 第 {row.get('turn')} 轮提醒 · {message}", flush=True)

    def observe(self, case, segment):
        rows = segment.get("rounds") or [segment]
        for i, row in enumerate(rows):
            if not row.get("question_playback_completed"):
                continue
            self.observe_caption(case, row)
            value = row.get("health_signal")
            turn = row.get("turn")
            if self.verifying:
                self.recovery.log(case, "health_check", turn=turn, signal=value or "unknown",
                                  recognized=bool(row.get("asr_text")), output=bool(row.get("tts_first_output")))
                self.verifying = False
            if value == HEALTHY and row.get("asr_text") and row.get("tts_first_output"):
                self.level = self.pending = 0
            if value == CAPTION and not row.get("tts_first_output"):
                self.recovery.log(case, "output_missing", turn=turn, reason="有回复证据但无首播，仅记录")
            if value == STALLED and i and stalled_pair(rows[i - 1:i + 1]):
                self.request(case, self.level + 1, "同一会话连续两轮有识别无回复", turn=turn)
            reason = (row.get("device_session_stop") or {}).get("reason")
            if (value != SILENT or reason not in (None, "IDLE_TIMEOUT") or row.get("asr_text")
                    or row.get("reply_text") or row.get("tts_first_output")):
                self.silent.clear()
                continue
            wake = row["wake_event"]
            self.silent.append((wake["device_pid"], wake["request_id"], reason))
            if (len(self.silent) == 3 and len({p for p, _, _ in self.silent}) == 1
                    and len({key for _, key, _ in self.silent}) >= 2
                    and sum(r == "IDLE_TIMEOUT" for _, _, r in self.silent) >= 2):
                # Fresh sessions have already failed to restore recognition.
                self.request(case, max(2, self.level + 1), "跨会话连续三轮无识别", turn=turn)
                self.silent.clear()
