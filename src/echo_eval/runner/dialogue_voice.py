"""Collect independent S50 main-dialogue voice cases in dataset order."""
from __future__ import annotations

import csv
import hashlib
import re
import shutil
import subprocess
import sys
import time
import unicodedata
from contextlib import ExitStack, nullcontext
from datetime import datetime
from pathlib import Path
from tempfile import mkdtemp

from echo_eval.cases.dialogue_cases import load_dialogue_cases
from echo_eval.cases.voice_assets import audio_file, validate_assets
from echo_eval.device.adb import AdbClient, AdbError
from echo_eval.device.logs import COMPONENT, changed_log_lines, log_cursor, receipt_fields, shell_bytes, write_json
from echo_eval.judge.dialogue_wer import word_error
from echo_eval.judge.voice_first_sound import analyze as analyze_first_sound
from echo_eval.runner.voice_capture import WindowsMicrophone, assistant_players, timing_event, wake_identity
from echo_eval.runner.voice_state import CaseTimingStream, WakeMonitor, readiness
from echo_eval.runner.voice_followup import DialogueMonitor, drained_tracks, follow_status, logcat_wall_ms, wait_followup, utterance_key, write_turns


ASSISTANT_PACKAGE = "com.huawei.aisf.voiceassistant"
WAKE_SERVICE = ASSISTANT_PACKAGE + "/.wake.BackgroundWakeService"
WAKE_FORMS = ("小翼管家", "小艺管家", "小管家")
CONFIRMED_WAKE_TRANSCRIPTS = ("小鸡我到家",)


def wake_service_pid(adb):
    dump = shell_bytes(adb, "dumpsys activity services " + WAKE_SERVICE, timeout=5)
    for block in re.split(r"(?m)^[ \t]*\* (?=(?:\w+ )*ServiceRecord\{)", dump):
        if not re.match(r"ServiceRecord\{\S+\s+u0\s+" + re.escape(WAKE_SERVICE) + r"[}\s]", block):
            continue
        if not re.search(r"(?m)^\s*isForeground=true\b", block):
            continue
        process = re.search(r"(?m)^\s*app=ProcessRecord\{\S+\s+([1-9]\d*):" + re.escape(ASSISTANT_PACKAGE) + r"/", block)
        if process:
            current = adb.shell("pidof " + ASSISTANT_PACKAGE, check=False, timeout=5)
            if current.returncode == 0 and process[1] in (current.stdout or "").split():
                return int(process[1])
    return None


def ensure_wake_service(adb, timeout=10):
    pid = wake_service_pid(adb)
    if pid is not None:
        return dict(component=WAKE_SERVICE, pid=pid, already_running=True)
    start = adb.shell("am start-foreground-service --user 0 -n " + WAKE_SERVICE, check=False, timeout=10)
    message = "\n".join((start.stdout or "", start.stderr or "")).strip()
    if start.returncode or re.search(r"(?im)^\s*(?:error\b|exception\b|securityexception\b|permission denial\b)", message):
        raise AdbError(f"启动后台唤醒服务失败：{message or start.returncode}")
    deadline = time.monotonic() + timeout
    while True:
        pid = wake_service_pid(adb)
        if pid is not None:
            return dict(component=WAKE_SERVICE, pid=pid, already_running=False)
        if time.monotonic() >= deadline:
            raise AdbError(f"后台唤醒服务未就绪：{WAKE_SERVICE} 未确认前台服务及存活进程")
        time.sleep(0.3)


def restart_proof(events, pid):
    """Require a fresh service lifecycle and invalidate it on intervening activity."""
    proof = dict(status="未确认重启就绪", device_pid=pid, recovery="restart_wake_service")
    for event in events:
        name = event["event"]
        if name not in ("wake_attempt", "WAKE_DETECTED", "WAKE_ACCEPTED", "service_state", "listen_ready"):
            continue
        if event.get("device_pid") != pid or name in ("wake_attempt", "WAKE_DETECTED", "WAKE_ACCEPTED"):
            return dict(proof, status="恢复期间设备或会话已变化")
        if name == "service_state":
            state = event["state"]
            if state == "STOPPED":
                proof.update(stopped_at=event["log_time"])
                proof.pop("started_at", None)
                proof.pop("listen_ready_at", None)
            elif state == "STARTING" and proof.get("stopped_at"):
                proof["started_at"] = event["log_time"]
                proof.pop("listen_ready_at", None)
            elif state == "LISTENING" and proof.get("listen_ready_at"):
                proof.update(status="已就绪", listening_at=event["log_time"])
                continue
            elif state != "STOPPING":
                return dict(proof, status="恢复期间设备或会话已变化")
            if state == "STOPPING":
                for key in ("stopped_at", "started_at", "listen_ready_at"):
                    proof.pop(key, None)
            proof["status"] = "未确认重启就绪"
            proof.pop("listening_at", None)
        elif name == "listen_ready" and proof.get("started_at"):
            proof["listen_ready_at"] = event["log_time"]
    return proof


def recover_handover(monitor, start, previous):
    index = monitor.mark()
    natural = readiness(monitor.items[start:index], previous.get("wake_event"))
    pid = natural.get("device_pid")
    if natural["status"] != "未见完整就绪信号" or not pid or not natural.get("attempt"):
        return natural
    if wake_service_pid(monitor.adb) != pid:
        return dict(natural, status="唤醒服务进程已变化")
    print("等待自然就绪超时，尝试一次正常重启唤醒服务", flush=True)
    proof = dict(natural, recovery="restart_wake_service", recovery_index=index)
    try:
        # Some Android builds return 255 together with "Service stopped".
        monitor.adb.shell("am stopservice --user 0 -n " + WAKE_SERVICE, check=False, timeout=10)
        deadline = time.monotonic() + 8
        with monitor.condition:
            while not any(e.get("device_pid") == pid and e.get("event") == "service_state"
                          and e.get("state") == "STOPPED" for e in monitor.items[index:]):
                monitor.check_live()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    ensure_wake_service(monitor.adb)
                    return dict(proof, status="未确认旧服务已停止")
                monitor.condition.wait(remaining)
        ensure_wake_service(monitor.adb)
        deadline = time.monotonic() + 12
        with monitor.condition:
            while True:
                monitor.check_live()
                proof.update(restart_proof(monitor.items[index:], pid))
                remaining = deadline - time.monotonic()
                if proof["status"] != "未确认重启就绪" or remaining <= 0:
                    return proof
                monitor.condition.wait(remaining)
    except (OSError, RuntimeError) as exc:
        return dict(proof, status="服务恢复失败", error=str(exc))


def normalized(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    return " ".join("".join(ch for ch in text if not unicodedata.category(ch).startswith("P")).split())


def wake_latency(events, wake):
    if not wake or wake.get("event") == "WAKE_DETECTED" or wake.get("wake_sequence") is None:
        return None
    matches = [e for e in events if e["event"] == "WAKE_DETECTED" and e.get("wake_sequence") == wake["wake_sequence"]
               and isinstance(e.get("time_ns"), int) and isinstance(wake.get("time_ns"), int)
               and e["time_ns"] <= wake["time_ns"]]
    timestamps = {e["time_ns"] for e in matches}
    if len(timestamps) == 1:
        return (wake["time_ns"] - timestamps.pop()) / 1_000_000
    return None


def joined_parts(rows):
    last = rows[-1]
    count = last.get("parts", 1)
    if type(count) is not int or not 1 <= count <= len(rows):
        return None
    parts = {}
    for e in rows:
        i, text = e.get("part", 1), e.get("text")
        if (type(i) is not int or not 1 <= i <= count or e.get("parts", 1) != count
                or not isinstance(text, str) or (i in parts and parts[i] != text)):
            return None
        parts[i] = text
    return "".join(parts[i] for i in range(1, count + 1)) if len(parts) == count else None


def same_reply(final, event):
    if final.get("session_id") and event.get("session_id") != final["session_id"]:
        return False
    for key in ("request_id", "generation", "run"):
        if final.get(key) is not None and event.get(key) is not None and event[key] != final[key]:
            return False
    if event.get("request_turn"):
        return bool(final.get("turn") and event["request_turn"] == final["turn"])
    return final.get("utterance") is not None and event.get("utterance") == final["utterance"]


def final_groups(events):
    groups = {}
    for index, e in enumerate(events):
        if e["event"] != "ASR_FINAL" or e.get("complete") is False or e.get("suppressed"):
            continue
        key = tuple(e.get(k) for k in ("run", "request_id", "generation", "session_id", "utterance", "turn", "text_id", "revision"))
        if all(e.get(k) is None for k in ("utterance", "turn", "text_id")) and e.get("parts", 1) == 1:
            key += (e.get("record_seq", index),)
        groups.setdefault(key, []).append(e)
    return groups.values()


def request_scope(event, wake):
    if not wake:
        return "归属未确认"
    for key in ("run", "request_id", "generation", "session_id"):
        if event.get(key) is not None and wake.get(key) is not None and event[key] != wake[key]:
            return "其他请求"
    if wake.get("request_hash") and event.get("request_id"):
        actual = "sha256_" + hashlib.sha256(event["request_id"].encode()).hexdigest()[:32]
        return "本次请求" if actual == wake["request_hash"] else "其他请求"
    if ((wake.get("request_id") and event.get("request_id") == wake["request_id"])
            or (wake.get("run") and event.get("run") == wake["run"] and wake.get("generation") is not None
                and event.get("generation") == wake["generation"])):
        return "本次请求"
    return "归属未确认"


def record_window_asr(result, events, question_index, expected, language="zh"):
    """Keep the ordered window transcript independently of the turn that got a reply."""
    segments = []
    candidates = []
    uncertain = False
    boundary = len(events) if question_index is None else question_index
    for before, rows in ((True, events[:boundary]), (False, events[boundary:])):
        for parts in final_groups(rows):
            e = parts[-1]
            scope = request_scope(e, result.get("wake_event"))
            text = joined_parts(parts)
            if not before and scope != "其他请求" and text is None:
                uncertain = True
            if not text or not normalized(text):
                continue
            segment = {k: e[k] for k in ("time", "record_seq", "run", "request_id", "generation", "session_id",
                                          "utterance", "turn", "text_id", "revision") if e.get(k) is not None}
            segment.update(text=text, scope=scope, before_question=before)
            segments.append(segment)
            if before or scope == "其他请求":
                continue
            if normalized(text) in WAKE_FORMS + CONFIRMED_WAKE_TRANSCRIPTS and normalized(text) != normalized(expected):
                continue
            candidates.append(segment)
            if scope == "归属未确认":
                uncertain = True

    matched = result.get("asr_text")
    if "reply_asr_text" not in result:
        result["reply_asr_text"] = matched if result.get("tts_first_output") else None
    result["asr_segments"] = segments
    sessions = {s["session_id"] for s in candidates if s.get("session_id")}
    if uncertain or len(sessions) > 1:
        result["asr_text"] = None
        result["sentence_match"] = None
        result["wer_note"] = "待复核：ASR 终稿不完整或归属不明"
        return
    if len(candidates) > 1:
        # File recovery can deliver older records after live ones.
        if all(isinstance(s.get("record_seq"), int) for s in candidates):
            candidates.sort(key=lambda s: s["record_seq"])
        elif all(s.get("time") for s in candidates):
            candidates.sort(key=lambda s: s["time"])
        phrases = {}
        for index, segment in enumerate(candidates):
            turn = segment.get("turn")
            utterance = segment.get("utterance")
            key = ("row", index)
            if turn:
                key = ("turn", turn)
            elif utterance is not None:
                key = ("utterance", utterance)
            revision = str(segment.get("revision", ""))
            rank = int(revision) if revision.isdigit() else -1
            if key not in phrases or rank >= phrases[key][0]:
                phrases[key] = (rank, segment["text"])
        separator = "" if language.lower().split("-")[0] in ("zh", "ja") else " "
        text = separator.join(value.strip() for _, value in phrases.values())
        result.update(asr_text=text, sentence_match=normalized(text) == normalized(expected))
        if len(phrases) > 1:
            result["wer_note"] = f"分段识别失败：已按顺序拼接 {len(phrases)} 段 ASR 终稿"
    elif not candidates or candidates[0]["text"] != matched:
        result["asr_text"] = None
        result["sentence_match"] = None


def only_backchannel_finals(events):
    finals = [e for e in events if e["event"] == "ASR_FINAL"]
    return bool(finals) and all(e.get("complete") is True and e.get("suppressed") == "backchannel" for e in finals)


def evidence(events, expected, wake=None, require_identity=False):
    result = dict(asr_text=None, sentence_match=None, reply_text=None, tts_first_output=False,
                  suspected_wake_prefix=None, wake_only_output=False)
    window_audio = [e for e in events if e["event"] in ("TTS_FIRST_AUDIO", "TTS_FIRST_OUTPUT")]
    if wake:
        events = [e for e in events if all(e.get(k) is None or wake.get(k) is None or e[k] == wake[k]
                                           for k in ("run", "request_id", "generation"))]
    # Even unlinked audio can still be playing when the first-output timer expires.
    result["audio_in_window"] = any(e["event"] in ("TTS_FIRST_AUDIO", "TTS_FIRST_OUTPUT") for e in events)
    asr_events = ("ASR_FIRST_TEXT", "ASR_TEXT", "ASR_FINAL")
    received_asr = sum(e["event"] in asr_events for e in events)
    if require_identity or (wake and wake.get("event") == "WAKE_DETECTED"):
        events = [e for e in events if request_scope(e, wake) == "本次请求"]
    reference = normalized(expected)
    outputs = [e for e in events if e["event"] == "TTS_FIRST_OUTPUT"]
    candidates = []
    transcripts = []
    empty_final = False
    incomplete = False
    for rows in final_groups(events):
        text = joined_parts(rows)
        if text is None:
            incomplete = True
            continue
        clean = normalized(text)
        if not clean:
            empty_final = True
            continue
        final = rows[-1]
        transcripts.append((final, text))
        if clean in WAKE_FORMS + CONFIRMED_WAKE_TRANSCRIPTS and clean != reference:
            continue
        candidates.append((final, text))
    # Prefer an explicit request_turn; a reused utterance alone cannot override it.
    linked = [(f, t) for f, t in candidates if any(same_reply(f, o) and o.get("request_turn") for o in outputs)]
    if not linked:
        linked = [(f, t) for f, t in candidates if any(same_reply(f, o) for o in outputs)]
    choices = linked or candidates
    if len(choices) != 1:
        # The session's first packet alone does not identify which utterance was answered.
        if not choices and not incomplete and len(transcripts) == 1 and outputs and wake:
            final, _ = transcripts[0]
            session = final.get("session_id")
            request = wake.get("request_id")
            result["wake_only_output"] = bool(request and session and final.get("request_id") == request
                and all(e.get("request_id") == request and e.get("session_id") == session for e in window_audio)
                and all(e.get("request_turn") and same_reply(final, e) for e in window_audio
                        if e["event"] == "TTS_FIRST_OUTPUT"))
        note = ("窗口内有多个正文 ASR 结果，无法唯一关联设备回复" if choices else
                "仅识别并回复了唤醒词，未识别正文" if result["wake_only_output"] else
                "ASR 文本分片不完整" if incomplete else "仅见独立唤醒词转写" if transcripts else
                "收到 ASR_FINAL，终稿文本为空" if empty_final else "窗口内未见可用的 ASR_FINAL")
        if not choices and not incomplete:
            if received_asr != sum(e["event"] in asr_events for e in events):
                note = "观察到无法关联到当前请求的 ASR 日志"
            elif only_backchannel_finals(events):
                result["missing_asr_kind"] = "backchannel_rejected"
                note = "设备拒识：本轮 ASR_FINAL 均为 suppressed=backchannel"
            elif any(e["event"] == "ASR_FINAL" and (e.get("complete") is False or e.get("suppressed"))
                     for e in events):
                note = "观察到未完成或被抑制的 ASR 终稿"
            elif any(e["event"] in ("ASR_TEXT", "ASR_FIRST_TEXT") and
                     normalized(e.get("text") or "") not in ("", *WAKE_FORMS, *CONFIRMED_WAKE_TRANSCRIPTS)
                     for e in events if isinstance(e.get("text"), str)):
                note = "已识别到正文片段，但没有可用正文终稿"
            else:
                result["missing_asr_kind"] = "wake_only" if transcripts else "empty_final" if empty_final else "no_final"
        return dict(result, note=note, other_asr_texts=list(dict.fromkeys(t for _, t in transcripts)))
    final, text = choices[0]
    clean = normalized(text)
    known_wake = any(clean.startswith(w) and not reference.startswith(w) for w in WAKE_FORMS)
    # A short leading phrase before a matching Chinese question opening is diagnostic only.
    # Keep it verbatim, and leave its origin open when it differs from the known wake forms.
    anchor = reference[:4]
    offset = text.find(anchor) if re.fullmatch(r"[\u3400-\u9fff]{4}", anchor) else -1
    prefix = text[:offset].strip() if 0 < offset <= 16 and normalized(text[:offset]) else ""
    confirmed_variant = normalized(prefix) in CONFIRMED_WAKE_TRANSCRIPTS
    result.update(asr_text=text, sentence_match=reference == clean,
                  suspected_wake_prefix=True if known_wake or confirmed_variant else None if prefix else False,
                  confirmed_wake_mistranscription=confirmed_variant,
                  asr_extra_prefix=prefix,
                  other_asr_texts=list(dict.fromkeys(t for f, t in transcripts if f is not final)),
                  asr_turn=final.get("turn"), asr_utterance=final.get("utterance"))
    result["tts_first_output"] = bool(linked)
    for name, basis, key in (
        ("ASR_FIRST_TEXT", "first_audio_sent_to_first_asr_text", "asr_log_latency_ms"),
        ("TTS_FIRST_OUTPUT", "asr_final_to_first_output", "tts_log_latency_ms"),
    ):
        matches = [e for e in events if e["event"] == name and e.get("basis") == basis
                   and isinstance(e.get("latency_ms"), (int, float))
                   and (same_reply(final, e) if name == "TTS_FIRST_OUTPUT" else
                        e.get("session_id") == final.get("session_id") and final.get("turn") and e.get("turn") == final["turn"])]
        if len(matches) == 1:
            result[key] = matches[0]["latency_ms"]
    # TTS_TEXT may only carry the utterance. Only use that fallback if it is unique.
    siblings = [f for f, _ in candidates if f.get("session_id") == final.get("session_id")
                and f.get("utterance") == final.get("utterance")]
    texts = [e for e in events if e["event"] == "TTS_TEXT" and same_reply(final, e)
             and (e.get("request_turn") or len(siblings) == 1)]
    result["tts_text_events"] = len(texts)
    completed = [e for e in texts if e.get("complete") is True]
    if completed:
        last = completed[-1]
        result["reply_text"] = joined_parts([e for e in completed if
            (e.get("turn"), e.get("text_id"), e.get("revision")) ==
            (last.get("turn"), last.get("text_id"), last.get("revision"))])
    return result


def read_players(adb, pid):
    try:
        dump = shell_bytes(adb, "dumpsys audio", timeout=3)
    except (OSError, AdbError):
        return None
    return assistant_players(dump, pid)


MIC_SILENCE_LIMIT_SECONDS = 8
TURN_WAIT_SECONDS = 20
NO_AUDIBLE_REPLY_SECONDS = 20
SILENCE_TIMEOUTS = ("reply_silence_timeout", "no_audible_reply_timeout")


def local_output_positions(adb, pid, require_capture=False, output_epoch=None, generation=None, device_only=False):
    """Return the frame positions only when the assistant output queues are empty."""
    if adb is None:
        return None
    try:
        command = ("dumpsys -t 2 media.audio_flinger | awk -v pid=" + str(int(pid))
                   + """ '($2=="yes" || $2=="no") && $3==pid {print} $1~/^F[0-9]+$/ && $5==pid {print} $1=="yes" && $3==pid {print}'""")
        dump = shell_bytes(adb, command, timeout=3)
    except (OSError, AdbError, subprocess.TimeoutExpired):
        dump = ""
    capture = re.search(r"(?m)^\s*yes\s+\d+\s+" + str(pid) + r"\s+", dump)
    if capture and not device_only:
        tracks = drained_tracks(dump, pid)
        if tracks and any(int(frame, 16) > 0 for frame in tracks.values()):
            return sorted([track, session, frame] for (track, session), frame in tracks.items() if int(frame, 16) > 0)
        # A nonempty output row can mean that frames are still queued.
        if tracks is None and re.search(r"(?m)^\s*(?:F\d+\s+[A-Za-z]\s+)?\d+\s+(?:yes|no)\s+", dump):
            return None
    if output_epoch is None or generation is None:
        return None
    try:
        lines = shell_bytes(adb, 'date +%s%3N; f=$(ls -t /data/log/aisf/voice_*.log | head -1); '
                            'tail -c 524288 "$f" | grep " AISF_INTERACTION: " | tail -1', timeout=2).splitlines()
    except (OSError, AdbError, subprocess.TimeoutExpired):
        return None
    if len(lines) != 2 or not lines[0].isdigit():
        return None
    head = lines[1].split(" ", 5)
    if (len(head) != 6 or not head[0].isdigit() or head[3].split("-")[0] != str(pid)
            or not 0 <= int(lines[0]) - int(head[0]) <= 10000):
        return None
    fields = dict(x.split("=", 1) for x in head[5].split() if "=" in x)
    expected = dict(stage="interaction", generation=str(generation), epoch=str(output_epoch),
                    lifecycle="ACTIVE", admitted="true", playback="IDLE")
    if require_capture:
        expected.update(capture="CAPTURING", mic="READY")
    if (any(fields.get(k) != v for k, v in expected.items()) or fields.get("device") == "HIDDEN"
            or fields.get("drained") == "false"
            or not fields.get("playedFrames", "").isdigit() or int(fields["playedFrames"]) <= 0):
        return None
    if device_only and fields.get("drained") != "true" and fields.get("mediaWait") != "NOT_WAITING":
        return None
    source = "AISF_INTERACTION.drained=true" if fields.get("drained") == "true" else "AISF_INTERACTION"
    return [[source, str(output_epoch), fields["playedFrames"]]]


def recover_reply_events(stream, adb, wake, since_ms, excluded):
    """Recover scored endpoints omitted from logcat, inside this question and request."""
    command = ('f=$(ls -t /data/log/aisf/voice_*.log | head -1); '
               'tail -c 2097152 "$f" | grep -E "AISF_VOICE_(TIMING|TIMEING):.*(ASR_FINAL|ASR_FIRST_TEXT|TTS_FIRST_OUTPUT)"')
    try:
        lines = shell_bytes(adb, command, timeout=2).splitlines()
    except (OSError, AdbError, subprocess.TimeoutExpired):
        return
    candidates = []
    for line in lines:
        stamp = line.partition(" ")[0]
        if not stamp.isdigit() or int(stamp) < since_ms:
            continue
        event = timing_event(line)
        if (not event or event.get("event") not in ("ASR_FINAL", "ASR_FIRST_TEXT", "TTS_FIRST_OUTPUT")
                or not event.get("run") or not isinstance(event.get("record_seq"), int)
                or request_scope(event, wake) != "本次请求" or utterance_key(event) in excluded):
            continue
        try:
            instant = datetime.strptime(event["time"], "%Y-%m-%d %H:%M:%S.%f %z")
        except (KeyError, ValueError, TypeError):
            continue
        if round(instant.timestamp() * 1000) >= since_ms:
            candidates.append(event)
    if candidates:
        with stream.condition:
            known = {(e.get("run"), e.get("record_seq")) for e in stream.items}
            for event in candidates:
                key = (event["run"], event["record_seq"])
                if key not in known:
                    stream.items.append(dict(event, capture_source="aisf_file"))
                    stream.file_keys.add(key)
                    known.add(key)
            stream.condition.notify_all()


def mic_capture_active(adb, pid):
    try:
        capture = shell_bytes(adb, "dumpsys -t 1 media.audio_flinger | grep -E '^ *yes +[0-9]+ +" +
                              str(int(pid)) + " ' | head -1", timeout=2)
    except (OSError, AdbError, subprocess.TimeoutExpired):
        return False
    return bool(capture.strip())


def wait_for_reply(stream, index, expected, wake, adb, pid, baseline, first_wait, playback_limit, action,
                   levels=None, require_identity=False, excluded=(), next_phase=None, idle=None):
    first_deadline = time.monotonic() + first_wait
    playback_deadline = None
    tracked = set()
    last_count = -1
    meter_start = levels.mark() if levels is not None else None
    next_report = time.monotonic() + 15
    seen_progress = set()
    audio_started = False
    drain_positions = None
    drain_since = None
    next_state_check = 0
    followup_state = None
    next_file_check = time.monotonic() + 1
    while True:
        stream.check_live()
        rows = stream.items[index:]
        if excluded:
            rows = [e for e in rows if utterance_key(e) not in excluded]
        if len(rows) != last_count:
            if wake and wake.get("request_hash") and not wake.get("request_id"):
                matched = next((e for e in rows if e.get("request_id") and request_scope(e, wake) == "本次请求"), None)
                if matched:
                    wake["request_id"] = matched["request_id"]
            info = evidence(rows, expected, wake, require_identity)
            if idle is not None:
                for e in rows[max(0, last_count):]:
                    if request_scope(e, wake) != "本次请求":
                        continue
                    name = e.get("event", "")
                    if name not in ("ASR_TEXT", "ASR_FIRST_TEXT", "ASR_FINAL", "TTS_TEXT", "TTS_FIRST_AUDIO", "TTS_FIRST_OUTPUT"):
                        continue
                    key = (name, e.get("turn"), e.get("request_turn"), e.get("text"), e.get("complete"),
                           e.get("output_epoch") if name == "TTS_FIRST_OUTPUT" else None)
                    if key not in seen_progress:
                        seen_progress.add(key)
                        idle["last"] = time.monotonic()
                        idle["source"] = name
                    audio_started |= name in ("TTS_FIRST_AUDIO", "TTS_FIRST_OUTPUT")
            last_count = len(rows)
        now = time.monotonic()
        if idle and idle.get("question_ms") and not info["tts_first_output"] and now >= next_file_check:
            count = len(stream.items)
            recover_reply_events(stream, adb, wake, idle["question_ms"], excluded)
            next_file_check = time.monotonic() + 3
            if len(stream.items) != count:
                continue
        if idle is not None:
            if any(e["event"] == "round_finished" and e.get("device_pid") == pid for e in rows):
                return "session_finished", sorted(tracked)
        empty_settled = (idle is not None and info.get("missing_asr_kind") == "empty_final"
                         and not audio_started and now - max(idle["last"], first_deadline - first_wait) >= 2)
        if next_phase and empty_settled and not info["audio_in_window"] and now >= idle.get("empty_probe_after", 0):
            idle["empty_probe_after"] = now + 1
            if mic_capture_active(adb, pid) and not any(e["event"] in ("round_finished", "WAKE_DETECTED", "WAKE_ACCEPTED", "wake_attempt")
                                          for e in stream.items[index:]):
                idle["empty_ready_at"] = time.monotonic()
                idle["empty_record_seq"] = max((e.get("record_seq", -1) for e in rows), default=-1)
                return "follow_up_ready", sorted(tracked)
        if next_phase and now >= next_state_check and (info.get("asr_text") or info["audio_in_window"] or empty_settled):
            followup_state = next_phase() if empty_settled else next_phase(rows)
            if followup_state == "可追问":
                return "follow_up_ready", sorted(tracked)
            if followup_state == "会话已结束或切换":
                return "session_finished", sorted(tracked)
            next_state_check = time.monotonic() + 1
        if (info["tts_first_output"] or audio_started) and playback_deadline is None:
            playback_deadline = now + playback_limit
            next_report = now + 15
            action("已匹配正文首个播报输出，跟踪播放结束" if info["tts_first_output"] else "原会话已收到音频，跟踪播放器并核对正文归属")
        if playback_deadline is None:
            if idle is None and now >= first_deadline:
                if baseline is not None:
                    current = read_players(adb, pid) or {}
                    active = [p for p, (state, stamp) in current.items() if state == "started" and
                              (baseline.get(p, (None, None))[0] != "started" or
                               (stamp and stamp != baseline[p][1]))]
                    if active:
                        return "unmatched_active_player", sorted(active)
                return "first_output_timeout", []
        else:
            players = read_players(adb, pid)
            if players is not None:
                for player, (state, started) in players.items():
                    prior = (baseline or {}).get(player, (None, None))
                    if ((state == "started" and prior[0] != "started") or
                            (baseline is not None and started and started != prior[1])):
                        tracked.add(player)
            device_busy = followup_state == "设备仍在思考或播报"
            if not device_busy and info["tts_first_output"] and players and tracked and all(
                    players.get(p, ("unknown", None))[0] in ("stopped", "released") for p in tracked):
                return "player_finished", sorted(tracked)
            heard, silence = levels.status(meter_start) if meter_start is not None else (False, 0.0)
            if idle is not None and (info["tts_first_output"] or audio_started) and silence >= (0.4 if next_phase and heard else 2):
                outputs = [e for e in rows if e["event"] == "TTS_FIRST_OUTPUT" and e.get("request_id") == wake.get("request_id")
                           and e.get("request_turn") and e["request_turn"] == info.get("asr_turn")]
                epoch = outputs[-1].get("output_epoch") if outputs else None
                positions = None
                if not device_busy and (heard or epoch is not None):
                    positions = local_output_positions(adb, pid, require_capture=next_phase is not None,
                                                       output_epoch=epoch, generation=wake.get("generation"),
                                                       device_only=not heard)
                sampled = time.monotonic()
                if positions is None or positions != drain_positions:
                    drain_positions, drain_since = positions, sampled
                elif drain_since is not None and sampled - drain_since >= 2 and silence >= 2:
                    idle["drained_positions"] = positions
                    idle["output_epoch"] = epoch
                    idle["confirmed_at"] = sampled
                    idle["record_seq"] = max((e.get("record_seq", -1) for e in rows), default=-1)
                    action(f"本轮本地播放结束：{positions}，连续两秒位置不变且麦克风静音")
                    return ("local_playback_drained" if info["tts_first_output"] else "unlinked_playback_drained"), sorted(tracked)
            else:
                drain_positions = drain_since = None
            if idle is not None and heard and players and any(
                    players.get(p, ("", None))[0] == "started" for p in tracked):
                last_sound = time.monotonic() - silence
                if last_sound > idle["last"]:
                    idle.update(last=last_sound, source="正文播放器运行且麦克风有声")
            if idle is None and heard and silence >= MIC_SILENCE_LIMIT_SECONDS:
                return "reply_silence_timeout", sorted(tracked)
            if idle is None and not heard and silence >= NO_AUDIBLE_REPLY_SECONDS:
                return "no_audible_reply_timeout", sorted(tracked)
            if now >= next_report:
                sound = f"已收音，连续静音 {silence:.1f} 秒" if heard else "尚未确认回复声音"
                if levels is None:
                    sound = "实时音量不可用"
                state = ", ".join(f"{p}={players.get(p, ('unknown',))[0]}" for p in sorted(tracked)) if players else ""
                action(f"仍在录音：{sound}；正文{'已定稿' if info.get('reply_text') else '未定稿'}；播放器 {state or '未知'}")
                next_report = now + 15
            if idle is None and now >= playback_deadline:
                return "playback_timeout", sorted(tracked)
        if idle is not None and time.monotonic() - idle["last"] >= TURN_WAIT_SECONDS:
            return "no_progress_timeout", sorted(tracked)
        time.sleep(0.5)


class WakeBoundaryError(RuntimeError):
    """The device was no longer ready immediately before the stimulus."""


def close_session(adb, pid, events, wake):
    """Freeze evaluation before calling this. Only target the admitted assistant process."""
    if wake.get("event") == "WAKE_DETECTED" and not (wake.get("request_hash") or wake_identity(wake)):
        return dict(ok=False, status="唤醒已确认，会话身份待确认，未调用 close")
    if any(e["event"] in ("WAKE_DETECTED", "wake_attempt") or
           (e["event"] == "WAKE_ACCEPTED" and request_scope(e, wake) != "本次请求") for e in events):
        return dict(ok=False, status="会话已切换，未调用 close")
    if any(e["event"] == "round_finished" and e.get("device_pid") == pid for e in events):
        return dict(ok=True, status="会话已自然结束")
    try:
        receipt = adb.shell(f"am instrument -w --no-restart -e adbVoice close -e expectedPid {int(pid)} {COMPONENT}",
                            check=False, timeout=15)
        output = (receipt.stdout or "") + "\n" + (receipt.stderr or "")
        fields = receipt_fields(output)
        ok = (receipt.returncode == 0 and fields.get("outcome") == "CLOSED"
              and fields.get("pid") == str(pid) and fields.get("stopSuccess") == "true"
              and fields.get("listening") == "true" and fields.get("remoteClosed") == "true")
        if (receipt.returncode == 0 and fields.get("outcome") == "NO_ACTIVE_SESSION"
                and fields.get("pid") == str(pid) and fields.get("listening") == "true"
                and fields.get("connected") == "false" and fields.get("activeMedia") == "false"):
            return dict(ok=True, status="会话已自然结束，正在待唤醒", receipt=fields)
        return dict(ok=ok, status="CLOSED" if ok else "close 未确认", receipt=fields)
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        return dict(ok=False, status="close 调用失败", error=str(exc))


def active_listening_context(adb, pid):
    """Read the latest assistant interaction, including its original request identity."""
    cmd = ('date +%s%3N; f=$(ls -t /data/log/aisf/voice_*.log | head -1); '
           'tail -c 524288 "$f" | grep " AISF_INTERACTION: " | tail -1')
    try:
        lines = shell_bytes(adb, cmd, timeout=2).strip().splitlines()
    except (AdbError, OSError, subprocess.TimeoutExpired):
        return None
    if len(lines) != 2 or not lines[0].isdigit():
        return None
    head = lines[1].split(" ", 5)
    if (len(head) != 6 or not head[0].isdigit() or head[3].split("-")[0] != str(pid)
            or not 0 <= int(lines[0]) - int(head[0]) <= 15000):
        return None
    f = dict(x.split("=", 1) for x in head[5].split() if "=" in x)
    required = dict(stage="interaction", lifecycle="ACTIVE", admitted="true", semantic="LISTENING",
                    mic="READY", capture="CAPTURING", playback="IDLE")
    if any(f.get(k) != val for k, val in required.items()):
        return None
    context = dict(listening_state_ms=int(head[0]))
    if re.fullmatch(r"sha256_[0-9a-f]{32}", f.get("requestHash", "")):
        context["request_hash"] = f["requestHash"]
    if f.get("generation", "").isdigit():
        context["generation"] = int(f["generation"])
    return context


def connected_adb(args):
    adb = AdbClient(args.serial, args.adb or "")
    state = adb.device_state()
    if not state or not state.ok:
        adb.connect()
    return adb


def confirm_dialogue_wake(stream, start, timeout, seen, pid, result, action, allow_adb_fallback):
    wake = stream.wait_voice_wake(start, timeout, seen, pid, active_listening_context)
    if wake is None and allow_adb_fallback:
        # Fence the two stimuli and catch a voice admission that arrived while marking.
        fallback_start = stream.mark()
        wake = stream.wait_voice_wake(start, 0, seen, pid, active_listening_context)
    result["voice_wake_confirmed"] = wake is not None
    if wake is not None or not allow_adb_fallback:
        return wake

    action("语音唤醒未确认，调用 ADB 唤醒兜底")
    fallback = dict(ok=False)
    result["adb_wake_fallback"] = fallback
    deadline = time.monotonic() + 15
    command = (f'p=$(pidof {ASSISTANT_PACKAGE}); [ "$p" = "{int(pid)}" ] && '
               f'am instrument -w --no-restart -e adbVoice wake -e expectedPid "$p" {COMPONENT}')
    try:
        receipt = stream.adb.shell(command, check=False, timeout=15)
    except (OSError, AdbError, subprocess.TimeoutExpired) as exc:
        fallback["error"] = str(exc)
        return None
    output = (receipt.stdout or "") + "\n" + (receipt.stderr or "")
    fields = receipt_fields(output)
    fallback.update(receipt=fields, returncode=receipt.returncode)
    if (receipt.returncode or not re.search(r"(?m)^INSTRUMENTATION_CODE: -1\s*$", output)
            or fields.get("command") != "wake" or fields.get("outcome") != "OPENED"
            or fields.get("pid") != str(pid) or fields.get("connected") != "true"):
        fallback["error"] = fields.get("errorType") or fields.get("outcome") or output.strip()[-400:] or "进程或接口回执未确认"
        return None
    # The test APK also emits wake_source=VOICE. Only its fresh admission identifies
    # the request whose ASR and TTS we can score.
    wake = stream.wait_voice_wake(fallback_start, max(0, deadline - time.monotonic()), seen, pid, lambda *_: None)
    if not wake or wake["event"] != "WAKE_ACCEPTED" or wake_identity(wake) is None:
        fallback["error"] = "接口已打开会话，未取得可关联的新 WAKE_ACCEPTED"
        return None
    fallback["ok"] = True
    action("ADB 唤醒已确认，已关联本次会话")
    return wake


def capture_case(args, case, index, directory, seen_wakes, require_identity, before_wake=None,
                 *, wait_after_missing_asr=True, row=None, inherited_wake=None, before_question=None, next_phase=None,
                 close_at_end=True, session_adb=None, allow_adb_fallback=True):
    import winsound

    playback_limit = getattr(args, "playback_timeout", 180)
    row = row or case.rounds[0]
    root = args.audio_dir or args.excel.parent
    media = directory / "steps"
    media.mkdir(parents=True)
    print("本轮证据目录:", directory, flush=True)
    result = dict(case_id=case.case_id, turn=row.turn, expected_text=row.input_text, outcome="capture_error",
                  wake_accepted=None, wake_latency_ms=None, question_playback_completed=False,
                  acoustic_review="pending", actions=[])
    result["language"] = row.metadata.get("language") or "zh"
    result["speech_onset_ms"] = row.metadata.get("speechOnsetMs")
    result["expected_answer"] = row.metadata.get("expected_answer") or None
    result["transcript_reliable"] = str(row.metadata.get("transcript_reliable", True)).lower() not in ("false", "no", "0")
    def action(name):
        result["actions"].append(dict(action=name, pc_wall_ms=time.time_ns() // 1_000_000,
                                      pc_monotonic_ms=time.monotonic_ns() // 1_000_000))
        print(name, flush=True)
    events = []
    start = question_start = question_end = None
    stream = None
    wake = None
    excluded = set()
    before_files = None
    write_json(directory / "case.json", dict(case_id=case.case_id, input_mode="dialogue_voice", name=row.input_text))
    try:
        wake_path = media / "wake.wav"
        if inherited_wake is None:
            shutil.copyfile(args.wake, wake_path)
        shutil.copyfile(audio_file(row, root), media / "question.wav")
        adb = session_adb if session_adb is not None else connected_adb(args)
        result["serial"] = adb.serial
        action("检查 S50 后台唤醒服务")
        try:
            if inherited_wake is None:
                service = ensure_wake_service(adb)
            else:
                pid = inherited_wake.get("device_pid")
                current = adb.shell("pidof " + ASSISTANT_PACKAGE, check=False, timeout=2)
                if not pid or current.returncode or str(pid) not in (current.stdout or "").split():
                    raise WakeBoundaryError("追问前原唤醒服务进程已变化")
                service = dict(pid=pid, already_running=True)
        except (OSError, AdbError) as exc:
            raise AdbError(f"S50 唤醒服务预检失败：{exc}") from exc
        result["wake_service"] = service
        state_label = "已在运行" if service["already_running"] else "已启动"
        action(f"后台唤醒服务{state_label}，PID={service['pid']}")
        try:
            cursor_before = time.monotonic_ns() // 1_000_000
            result["device_window_start_ms"], before_files = log_cursor(adb)
            cursor_after = time.monotonic_ns() // 1_000_000
        except (OSError, ValueError, AdbError) as exc:
            result["aisf_file_note"] = str(exc)
        stream = CaseTimingStream(adb, directory)
        with stream, ExitStack() as recorder:
            mic_before = time.monotonic_ns() // 1_000_000
            mic = recorder.enter_context(WindowsMicrophone(media / "microphone.wav"))
            mic_after = time.monotonic_ns() // 1_000_000
            if before_files is not None:
                device = result["device_window_start_ms"]
                result["mic_start_device_bounds_ms"] = [
                    device + mic_before - cursor_after, device + mic_after - cursor_before,
                ]
            if inherited_wake is None:
                time.sleep(0.35)
                start = stream.mark()
            else:
                start = len(stream.items)
            if before_wake is not None:
                before_wake()
            if inherited_wake is None:
                action("播放唤醒词")
                winsound.PlaySound(str(wake_path), winsound.SND_FILENAME | winsound.SND_NODEFAULT)
                wake = confirm_dialogue_wake(stream, start, args.wake_timeout, seen_wakes, service["pid"],
                                            result, action, allow_adb_fallback)
            else:
                wake = inherited_wake
                result["inherited_session"] = True
            if wake is None:
                result.update(wake_accepted=False, wake_confirmed=False, outcome="wake_unconfirmed",
                              error="未确认唤醒：未见新接纳或等待用户说话状态下的新 WAKE_DETECTED",
                              recording_end_reason="wake_timeout")
                if result.get("adb_wake_fallback"):
                    result["error"] = "语音唤醒未确认，ADB 兜底失败：" + result["adb_wake_fallback"]["error"]
            else:
                result["wake_confirmed"] = True if inherited_wake is None else None
                result["wake_accepted"] = (wake["event"] == "WAKE_ACCEPTED") if inherited_wake is None else None
                result["wake_basis"] = wake["event"] if inherited_wake is None else "inherited_session"
                result["wake_event"] = wake
                identity = stream.detected_key(wake) if wake["event"] == "WAKE_DETECTED" else wake_identity(wake)
                if wake["event"] == "WAKE_DETECTED" and inherited_wake is None:
                    action("等待用户说话时收到 WAKE_DETECTED，沿用当前会话播放正文")
                if stream.detected_key(wake) is not None:
                    seen_wakes.add(stream.detected_key(wake))
                if identity is not None:
                    seen_wakes.add(identity)
                elif require_identity:
                    raise ValueError("本轮 WAKE_ACCEPTED 缺少可区分用例的 request_id 或 run/generation")
                baseline = read_players(adb, service["pid"])
                question_start = stream.mark()
                if before_question:
                    excluded = before_question(wake)
                    question_start = len(stream.items)
                question_ms = None
                if getattr(args, "turn_wait_seconds", None):
                    question_ms = int(shell_bytes(adb, "date +%s%3N", timeout=2).strip())
                action("同一会话播放追问" if inherited_wake is not None else "已确认唤醒，播放问句")
                result["question_playback_started"] = True
                winsound.PlaySound(str(media / "question.wav"), winsound.SND_FILENAME | winsound.SND_NODEFAULT)
                result["question_playback_completed"] = True
                action("问句文件播放完毕，继续采集 S50 回复")
                observed_from = time.monotonic()
                limit = getattr(args, "turn_wait_seconds", None)
                idle = dict(last=observed_from, source="问句播完", question_ms=question_ms) if limit else None
                reason, players = wait_for_reply(stream, question_start, row.input_text, wake, adb,
                    service["pid"], baseline, args.observe, playback_limit, action, mic.levels, require_identity,
                    excluded, next_phase, idle)
                if idle is not None:
                    result["last_progress_monotonic"] = idle["last"]
                    result["last_progress_source"] = idle["source"]
                    if "empty_ready_at" in idle:
                        result["empty_ready_at"] = idle["empty_ready_at"]
                        result["empty_record_seq"] = idle["empty_record_seq"]
                    if "drained_positions" in idle:
                        result["local_playback_drained_positions"] = idle["drained_positions"]
                        result["local_output_epoch"] = idle["output_epoch"]
                        result["local_drain_confirmed_at"] = idle["confirmed_at"]
                        result["local_drain_record_seq"] = idle["record_seq"]
                    result["idle_at_decision_seconds"] = round(time.monotonic() - idle["last"], 3)
                result["reply_wait_seconds"] = round(time.monotonic() - observed_from, 3)
                result["question_end_monotonic"] = observed_from
                question_end = stream.mark()
                window = [e for e in stream.items[question_start:question_end] if utterance_key(e) not in excluded]
                result.update(evidence(window, row.input_text, wake, require_identity))
                result.update(recording_end_reason=reason, playback_player_ids=players,
                              playback_timeout_seconds=playback_limit)
                if reason == "session_finished" and result["tts_first_output"]:
                    result.update(outcome="playback_end_unconfirmed", note="已匹配正文播报，会话退出，未单独确认播完")
                    action(result["note"])
                elif reason == "follow_up_ready" and result["tts_first_output"]:
                    result["outcome"] = "reply_output_logged"
                    action("已匹配正文播报，设备已进入同一会话的追问窗口")
                elif reason == "local_playback_drained" and result["tts_first_output"]:
                    result["outcome"] = "reply_output_logged"
                elif reason == "player_finished" and result["tts_first_output"]:
                    result["outcome"] = "reply_output_logged"
                    action("已跟踪的正文播放器已停止或释放，结束录音")
                elif reason in SILENCE_TIMEOUTS:
                    detail = "收到过声音，未确认播完" if reason == "reply_silence_timeout" else "未确认收到回复声音"
                    result.update(outcome="playback_end_unconfirmed",
                                  note=f"已匹配正文播报，麦克风连续静音 {MIC_SILENCE_LIMIT_SECONDS if reason == 'reply_silence_timeout' else NO_AUDIBLE_REPLY_SECONDS} 秒，{detail}")
                    action(result["note"])
                elif result["tts_first_output"]:
                    result.update(outcome="playback_end_unconfirmed", note="已收到正文播报，采集结束时未确认播完")
                    action(result["note"])
                elif result.get("missing_asr_kind") and reason in ("first_output_timeout", "unmatched_active_player", "no_progress_timeout", "session_finished", "follow_up_ready"):
                    result["outcome"] = "asr_body_missing"
                    if result["missing_asr_kind"] == "empty_final":
                        result["note"] = "拾音失败：本轮 ASR_FINAL 全为空"
                    elif result["missing_asr_kind"] != "backchannel_rejected":
                        result["note"] = "正文漏识别（疑似拾音）：" + result["note"]
                    action(result["note"])
                    if not close_at_end and wait_after_missing_asr and (result.get("audio_in_window") or reason == "unmatched_active_player"):
                        recorder.close()
                        action("核对本轮结束和待唤醒状态")
                        result["after_missing_asr"] = stream.wait_ready(start, wake, getattr(args, "ready_timeout", 90))
                        action("漏识别后的设备状态：" + result["after_missing_asr"]["status"])
                else:
                    result["outcome"] = "reply_unconfirmed"
                    if reason == "unlinked_playback_drained":
                        result["note"] = "同一会话有播报且本地已播完，未能将首输出关联到本轮 ASR"
                    elif not result.get("note"):
                        result["note"] = "未匹配到正文 TTS_FIRST_OUTPUT"
                result["playback_end_confirmed"] = reason in ("player_finished", "local_playback_drained")
                if close_at_end:
                    recorder.close()
                    action("本用例结束录音，检查并关闭当前会话")
                    result["session_close"] = close_session(adb, service["pid"], stream.items[question_start:], wake)
                    action("会话收尾：" + result["session_close"]["status"])
            stream.check_live()
    except WakeBoundaryError as exc:
        result.update(outcome="boundary_unconfirmed", error=str(exc))
    except KeyboardInterrupt:
        result.update(outcome="interrupted", error="操作员中止本轮采集")
    except (OSError, ValueError, RuntimeError, AdbError, subprocess.TimeoutExpired) as exc:
        result.update(outcome="capture_error", error=str(exc))
    finally:
        if stream is not None and start is not None:
            events = stream.items[start:question_end]
            if inherited_wake is None:
                accepted = wake
                if wake and wake["event"] == "WAKE_DETECTED":
                    accepted = next((e for e in events if e["event"] == "WAKE_ACCEPTED"
                                     and e.get("device_pid") == wake.get("device_pid")
                                     and wake.get("wake_sequence") is not None
                                     and e.get("wake_sequence") == wake["wake_sequence"]), None)
                    result["wake_accepted"] = accepted is not None
                if not result.get("adb_wake_fallback"):
                    result["wake_latency_ms"] = wake_latency(events, accepted)
        if before_files is not None:
            try:
                with (directory / "aisf-timing.log").open("w", encoding="utf-8") as out:
                    for line in changed_log_lines(adb, before_files):
                        if timing_event(line):
                            out.write(line + "\n")
            except (OSError, ValueError, AdbError) as exc:
                result["aisf_file_note"] = str(exc)
        result["question_event_index"] = None if question_start is None else question_start - start
        scoring_events = [e for e in events if utterance_key(e) not in excluded]
        boundary = result["question_event_index"]
        scoring_index = None if boundary is None else sum(utterance_key(e) not in excluded for e in events[:boundary])
        record_window_asr(result, scoring_events, scoring_index, row.input_text, row.metadata.get("language") or "zh")
        if result.get("asr_text") is not None:
            try:
                result.update(word_error(normalized(row.input_text), normalized(result["asr_text"]),
                                         row.metadata.get("language") or "zh"))
            except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
                result["wer_note"] = "；".join(filter(None, (result.get("wer_note"), str(exc))))
        result["observe_seconds"] = args.observe
        result["speech_offset_ms"] = row.metadata.get("speechOffsetMs")
        try:
            analyze_first_sound(directory, result, result["speech_offset_ms"])
        except (OSError, ValueError) as exc:
            result["first_sound_note"] = str(exc)
        write_json(directory / "timeline.json", events)
        write_json(directory / "voice.json", result)
    ok = result["outcome"] == "reply_output_logged"
    if result["outcome"] == "boundary_unconfirmed":
        write_json(directory / "evaluation.json", dict(passed=None, executed=False, mode="dialogue_voice", **result))
        return result
    write_json(directory / "evaluation.json", dict(passed=ok, mode="dialogue_voice", **result))
    error = result.get("error") or result.get("note") or ("" if ok else result["outcome"])
    print("结果:", result["outcome"], error, flush=True)
    return result


FOLLOWUP_FIELDS = {
    "lifecycle": "ACTIVE", "semantic": "LISTENING", "bound": "READY", "mic": "READY",
    "capture": "CAPTURING", "playback": "IDLE", "sync": "CURRENT",
    "responsePending": "false", "outputKnown": "true", "admitted": "true",
}


def latest_body_reply_ms(events, wake, excluded, question_ms):
    """Use the device clock for both the turn boundary and the reply evidence."""
    finals = []
    replies = []
    for e in events:
        if (e["event"] not in ("ASR_FINAL", "TTS_TEXT", "TTS_FIRST_AUDIO", "TTS_FIRST_OUTPUT")
                or request_scope(e, wake) != "本次请求" or utterance_key(e) in excluded):
            continue
        try:
            stamp = datetime.strptime(e["time"], "%Y-%m-%d %H:%M:%S.%f %z")
        except (KeyError, TypeError, ValueError):
            continue
        ms = round(stamp.timestamp() * 1000)
        if ms < question_ms:
            continue
        if e["event"] == "ASR_FINAL":
            finals.append(e)
        else:
            replies.append((ms, e))
    body = [parts[-1] for parts in final_groups(finals)
            if (text := normalized(joined_parts(parts) or "")) and text not in WAKE_FORMS + CONFIRMED_WAKE_TRANSCRIPTS]
    return max((ms for ms, reply in replies if any(same_reply(f, reply) for f in body)), default=0)


def post_reply_ready(fields, interaction_ms, reply_ms):
    return (reply_ms > 0 and interaction_ms > reply_ms and fields.get("stage") == "interaction"
            and all(fields.get(key) == value for key, value in FOLLOWUP_FIELDS.items()))


def listening_without_reply(fields):
    """Require active listening and no bot audio or pending media after an unanswered turn."""
    required = dict(FOLLOWUP_FIELDS, device="READY", mediaWait="NOT_WAITING",
                    cloudBotVoice="false", playedFrames="0", stage="interaction")
    del required["responsePending"]
    return (fields.get("activeRole") in ("null", "bot")
            and all(fields.get(key) == value for key, value in required.items()))


def backchannel_on_previous_output(fields, previous, events):
    """A rejected interjection can leave the previous reply's media window open."""
    expected = dict(FOLLOWUP_FIELDS, stage="interaction", captureReleased="false",
                    cloudBotVoice="false", mediaWait="WAITING_MORE_MEDIA",
                    device="BUFFERING", responsePending="true")
    positions = previous.get("local_playback_drained_positions")
    if (fields.get("activeRole") not in ("null", "bot") or not positions
            or not all(str(row[0]).isdigit() for row in positions)
            or fields.get("epoch") != str(previous.get("local_output_epoch"))
            or any(fields.get(key) != value for key, value in expected.items())
            or any(e["event"].startswith("TTS_") for e in events)):
        return False
    return only_backchannel_finals(events)


def capture_multi(args, case, index, directory, seen, monitor, before_wake, on_checkpoint=None):
    rounds = []
    wake = None
    first_mark = turn_mark = None
    first_turn = True
    previous_failure = ""
    reply_ms = 0
    device_question_ms = 0
    basis = ""
    last_device_state = {}
    empty_track_sample = None
    previous_turn_keys = set()

    def phase():
        return follow_status(monitor.items[turn_mark:], wake["device_pid"], first_turn)

    def observed_phase(turn_events=(), unanswered=False, confirmed_empty=False):
        nonlocal empty_track_sample, basis, reply_ms
        if phase() == "会话已结束或切换":
            return "会话已结束或切换"
        current = "等待追问窗口"
        recent = [e for e in monitor.items[turn_mark:] if request_scope(e, wake) == "本次请求"
                  and utterance_key(e) not in previous_turn_keys]
        reply_ms = max(reply_ms, latest_body_reply_ms(turn_events or recent, wake, previous_turn_keys, device_question_ms))
        command = ('date +%s%3N; f=$(ls -t /data/log/aisf/voice_*.log | head -1); '
                   'tail -n 1800 "$f" | grep -E "AISF_INTERACTION:|VoiceCore: (snapshot lifecycle=|presentation state=)" | tail -100')
        try:
            lines = shell_bytes(monitor.adb, command, timeout=1).splitlines()
        except (OSError, AdbError, subprocess.TimeoutExpired):
            lines = []
        latest = None
        latest_interaction = None
        latest_phase_ms = 0
        latest_interaction_ms = 0
        for line in lines:
            if " AISF_INTERACTION: " in line:
                head = line.split(" ", 5)
                if len(head) == 6 and head[0].isdigit() and int(head[0]) >= device_question_ms and head[3].split("-")[0] == str(wake["device_pid"]):
                    fields = dict(x.split("=", 1) for x in head[5].split() if "=" in x)
                    if wake.get("generation") is not None and fields.get("generation") is not None and int(head[0]) >= latest_interaction_ms:
                        latest_interaction = fields
                        latest_interaction_ms = int(head[0])
                continue
            m = re.match(r"(\d+) .*? (\d+)-\d+ VoiceCore: (?:snapshot lifecycle=|presentation state=)(\w+) phase=(\w+)", line)
            if not m or int(m[1]) <= device_question_ms or int(m[2]) != wake["device_pid"]:
                continue
            if int(m[1]) >= latest_phase_ms:
                latest = (m[3], m[4])
                latest_phase_ms = int(m[1])
        # logcat often receives a state several seconds before the file writer flushes.
        time_hint = wake.get("time")
        if time_hint:
            try:
                tz = datetime.strptime(time_hint, "%Y-%m-%d %H:%M:%S.%f %z").tzinfo
                found = set()
                for e in reversed(monitor.items[turn_mark:]):
                    name = e["event"]
                    if name not in ("interaction", "phase_snapshot", "presentation") or e.get("device_pid") != wake["device_pid"]:
                        continue
                    kind = "interaction" if name == "interaction" else "phase"
                    if kind in found:
                        continue
                    stamp = logcat_wall_ms(e["log_time"], device_question_ms, tz)
                    if stamp < device_question_ms:
                        continue
                    found.add(kind)
                    if kind == "interaction" and stamp >= latest_interaction_ms:
                        latest_interaction, latest_interaction_ms = e["fields"], stamp
                    if kind == "phase" and stamp >= latest_phase_ms:
                        latest, latest_phase_ms = (e["state"], e["phase"]), stamp
                    if len(found) == 2:
                        break
            except (KeyError, ValueError):
                pass
        if latest_interaction:
            fields = latest_interaction
            last_device_state.clear()
            last_device_state.update({key: fields[key] for key in
                                      ("stage", "generation", "semantic", "playback", "capture", "epoch",
                                       "playedFrames", "mediaWait", "cloudBotVoice", "activeRole", "responsePending")
                                      if key in fields}, device_ms=latest_interaction_ms)
            if (fields.get("generation") != str(wake.get("generation")) or fields.get("stage") == "stop_requested"
                    or fields.get("admitted") == "false" or fields.get("lifecycle") in ("STOPPING", "INACTIVE")):
                return "会话已结束或切换"
            if (latest_interaction_ms >= latest_phase_ms or latest in (("ACTIVE", "LISTENING"), ("LISTENING", "FOLLOW_UP"))) and post_reply_ready(fields, latest_interaction_ms, reply_ms):
                basis = f"本轮回复后追问状态十项匹配（设备毫秒 reply={reply_ms}, interaction={latest_interaction_ms}）"
                return "可追问"
            if (fields.get("semantic") in ("THINKING", "SPEAKING") or fields.get("playback") == "PLAYING"
                    or fields.get("cloudBotVoice") == "true"):
                return "设备仍在思考或播报"
            if (confirmed_empty and not reply_ms and listening_without_reply(fields)
                    and (latest_interaction_ms >= latest_phase_ms or latest in (("ACTIVE", "LISTENING"), ("LISTENING", "FOLLOW_UP")))
                    and mic_capture_active(monitor.adb, wake["device_pid"])):
                basis = "本轮空终稿，开播前复核原会话监听、无待播媒体且麦克风仍在采集"
                return "可追问"
            if (unanswered and not reply_ms and listening_without_reply(fields)
                    and latest == ("ACTIVE", "LISTENING") and lines and lines[0].isdigit()
                    and 0 <= int(lines[0]) - max(latest_phase_ms, latest_interaction_ms) <= 5000
                    and not any(e["event"].startswith("TTS_") for e in recent)):
                basis = "本轮无回复超时，原会话持续监听、麦克风就绪且无待播媒体"
                return "可追问"
            if (unanswered and not reply_ms and len(rounds) >= 2
                    and backchannel_on_previous_output(fields, rounds[-2], recent)
                    and latest not in (("ACTIVE", "SPEAKING"), ("ACTIVE", "THINKING"))
                    and local_output_positions(monitor.adb, wake["device_pid"], require_capture=True)
                    == rounds[-2]["local_playback_drained_positions"]):
                basis = "本轮被标记为 backchannel 拒识，原会话仍拾音，上一回复的播放轨和帧位置复核未变"
                return "可追问"
        if latest and latest[1] in ("THINKING", "SPEAKING"):
            return "设备仍在思考或播报"
        if latest and latest[1] == "IDLE":
            return "会话已结束或切换"
        # Empty recognition needs no assistant reply. File logs may flush after
        # the device's idle timeout; corroborate the live turn with AudioFlinger.
        finals = [joined_parts(parts) for parts in final_groups(recent)]
        if (reply_ms or not finals or any(t != "" for t in finals)
                or any(e["event"].startswith("TTS_") or e["event"] in ("ASR_TEXT", "ASR_FIRST_TEXT") and e.get("text")
                       for e in recent)):
            empty_track_sample = None
            return current
        # The last listening transition may precede question playback. A fresh
        # empty final proves this session received this turn, even without a new transition.
        context = active_listening_context(monitor.adb, wake["device_pid"])
        if (context and wake.get("generation") is not None and context.get("generation") == wake["generation"]
                and (not context.get("request_hash") or request_scope(wake, context) == "本次请求")
                and phase() != "会话已结束或切换"):
            basis = "本轮空终稿，原会话仍在等待用户说话"
            return "可追问"
        try:
            dump = shell_bytes(monitor.adb, "dumpsys media.audio_flinger", timeout=2)
        except (OSError, AdbError, subprocess.TimeoutExpired):
            return current
        if not re.search(r"(?m)^\s*yes\s+\d+\s+" + str(wake["device_pid"]) + r"\s+", dump):
            return current
        tracks = drained_tracks(dump, wake["device_pid"])
        if tracks is None:
            players = read_players(monitor.adb, wake["device_pid"])
            if players is None or any(v[0] not in ("paused", "stopped", "idle", "released") for v in players.values()):
                empty_track_sample = None
                return current
            tracks = {}
        now = time.monotonic()
        if empty_track_sample is None or empty_track_sample[0] != tracks:
            empty_track_sample = (tracks, now)
        elif now - empty_track_sample[1] >= 1:
            basis = "本轮空终稿，原进程仍拾音且输出轨道持续空闲"
            return "可追问"
        return current

    def handoff():
        nonlocal basis
        last = rounds[-1] if rounds else {}
        unanswered = (last.get("recording_end_reason") == "no_progress_timeout" and last.get("question_playback_completed")
                      and not last.get("audio_in_window") and not last.get("tts_first_output"))
        confirmed_empty = bool(last.get("empty_ready_at")) and not any(
            e.get("record_seq", -1) > last["empty_record_seq"] and request_scope(e, wake) == "本次请求"
            and (e["event"].startswith("TTS_") or e["event"].startswith("ASR_") and e.get("text"))
            for e in monitor.items[turn_mark:])
        current = observed_phase(unanswered=unanswered, confirmed_empty=confirmed_empty)
        if current in ("可追问", "会话已结束或切换", "设备仍在思考或播报"):
            if current == "设备仍在思考或播报":
                keys = ("semantic", "playback", "mediaWait", "activeRole", "epoch", "playedFrames")
                detail = " ".join(f"{k}={last_device_state[k]}" for k in keys if k in last_device_state)
                basis = (current + " " + detail).rstrip()
                return "等待追问窗口"
            return current
        if confirmed_empty and time.monotonic() - last["empty_ready_at"] <= 5:
            basis = "本轮空终稿，S50 原进程仍拾音且未出现新的回复"
            return "可追问"
        if last.get("local_playback_drained_positions"):
            seq = last.get("local_drain_record_seq", -1)
            restarted = any(e.get("record_seq", -1) > seq and e["event"] in ("TTS_FIRST_AUDIO", "TTS_FIRST_OUTPUT")
                            and request_scope(e, wake) == "本次请求" for e in monitor.items[turn_mark:])
            if restarted:
                basis = "排空后出现新的播报输出"
                return "等待追问窗口"
            if time.monotonic() - last["local_drain_confirmed_at"] <= 5:
                basis = "本轮排空时已确认原会话拾音，未见会话切换或新输出"
                return "可追问"
        drained = rounds[-1].get("local_playback_drained_positions") if rounds else None
        if drained:
            # responsePending may stay true after the local speaker has finished.
            positions = local_output_positions(monitor.adb, wake["device_pid"], require_capture=True,
                                               output_epoch=rounds[-1].get("local_output_epoch"),
                                               generation=wake.get("generation"))
            if positions == drained:
                if phase() != "会话已结束或切换":
                    basis = "本轮正文已在本地排空，原会话仍拾音"
                    return "可追问"
            basis = "等待原会话拾音及本地排空复核"
            return "等待追问窗口"
        basis = current if current == "设备仍在思考或播报" else "未确认本轮回复后的十项状态或本地排空"
        return "等待追问窗口"

    def mark_question(admission):
        nonlocal wake, turn_mark, first_mark, first_turn, reply_ms, device_question_ms, empty_track_sample, previous_turn_keys
        if wake:
            status = handoff()
            if status == "等待追问窗口":
                left = rounds[-1].get("last_progress_monotonic", 0) + TURN_WAIT_SECONDS - time.monotonic()
                if left > 0:
                    status = wait_followup(monitor, handoff, left)
            if status != "可追问":
                raise WakeBoundaryError(f"播放追问前复核：{status}（{basis}）")
        if wake and phase() == "会话已结束或切换":
            raise WakeBoundaryError("追问准备期间原会话已结束")
        end = monitor.mark()
        excluded = set()
        if first_mark is None:
            first_mark = end
        else:
            excluded = {utterance_key(e) for e in monitor.items[first_mark:end]} - {None}
        empty_track_sample = None
        previous_turn_keys = excluded
        last_device_state.clear()
        first_turn = not rounds
        wake = admission
        turn_mark = end
        reply_ms = 0
        device_question_ms = int(shell_bytes(monitor.adb, "date +%s%3N").strip())
        return excluded

    def snapshot(outcome, reason=""):
        record = dict(case_id=case.case_id, wake_event=rounds[0].get("wake_event"),
                      wake_accepted=rounds[0].get("wake_accepted"), wake_basis=rounds[0].get("wake_basis"),
                      wake_confirmed=rounds[0].get("wake_confirmed"), outcome=outcome,
                      voice_wake_confirmed=rounds[0].get("voice_wake_confirmed", rounds[0].get("wake_confirmed")),
                      adb_wake_fallback=rounds[0].get("adb_wake_fallback"),
                      rounds=list(rounds), session_close=rounds[-1].get("session_close"),
                      asr_rejected_rounds=sum(r.get("missing_asr_kind") == "backchannel_rejected" for r in rounds),
                      planned_rounds=len(case.rounds),
                      played_rounds=sum(bool(r.get("question_playback_completed")) for r in rounds))
        if reason:
            record["error"] = reason
            record["note"] = reason
        write_json(directory / "voice.json", record)
        return record

    for j, row in enumerate(case.rounds):
        if j:
            if not wake or rounds[-1]["outcome"] in ("capture_error", "interrupted", "boundary_unconfirmed"):
                previous_failure = "上一轮未建立可继续采集的会话"
                break
            since = rounds[-1].get("question_end_monotonic", time.monotonic())
            last_progress = rounds[-1].get("last_progress_monotonic", time.monotonic())
            left = max(0, last_progress + TURN_WAIT_SECONDS - time.monotonic())
            status = wait_followup(monitor, handoff, left) if left else handoff()
            rounds[-1]["followup_decision_seconds"] = round(time.monotonic() - since, 3)
            rounds[-1]["followup_basis"] = basis
            if last_device_state:
                rounds[-1]["followup_device_state"] = dict(last_device_state)
            print(f"第 {row.turn} 轮追问前状态：{status} {basis}", flush=True)
            if status != "可追问":
                previous_failure = (f"未在本轮等待预算内确认可追问：{basis}"
                                    if status == "等待追问窗口" else status)
                if wake and status == "等待追问窗口":
                    rounds[-1]["session_close"] = close_session(monitor.adb, wake["device_pid"], monitor.items[turn_mark:], wake)
                break
        print(f"用例 {index}，第 {row.turn}/{len(case.rounds)} 轮：{row.input_text}", flush=True)
        result = capture_case(args, case, index, directory / f"turn-{row.turn}", seen, True,
                              before_wake if not j else None, row=row, inherited_wake=wake,
                              session_adb=monitor.adb, before_question=mark_question, next_phase=observed_phase if j+1 < len(case.rounds) else None,
                              wait_after_missing_asr=False, close_at_end=j+1 == len(case.rounds))
        if result["outcome"] == "boundary_unconfirmed" and not j:
            return result
        rounds.append(result)
        if result["outcome"] == "boundary_unconfirmed":
            previous_failure = result.get("error") or "追问前未确认原会话仍可追问"
            break
        if j + 1 < len(case.rounds):
            checkpoint = snapshot("in_progress")
            if on_checkpoint is not None:
                on_checkpoint(index, checkpoint)
    failed = next((r for r in rounds if r["outcome"] != "reply_output_logged"), None)
    outcome = "followup_not_run" if previous_failure else "reply_output_logged"
    if failed and not (previous_failure and rounds[-1]["outcome"] == "boundary_unconfirmed"):
        outcome = failed["outcome"]
    for r in rounds:
        if r["outcome"] in ("interrupted", "capture_error"):
            outcome = r["outcome"]
            break
    reason = (failed or {}).get("error") or (failed or {}).get("note")
    details = [previous_failure] if previous_failure else []
    if reason and reason != previous_failure:
        details.append(reason)
    return snapshot(outcome, "；".join(details))


def stop_reason(result, *, monitors_readiness=False):
    outcome = result["outcome"]
    close = result.get("session_close")
    if close and not close["ok"]:
        return close["status"]
    if close and outcome not in ("capture_error", "interrupted"):
        return ""
    if result.get("recording_end_reason") in SILENCE_TIMEOUTS:
        return "" if monitors_readiness else result["note"]
    if monitors_readiness and outcome == "asr_body_missing":
        return ""
    if outcome in ("capture_error", "interrupted"):
        return result.get("error") or outcome
    if outcome == "playback_end_unconfirmed" or result.get("recording_end_reason") == "playback_timeout":
        return "达到播报等待上限，未确认本条播完"
    if outcome == "asr_body_missing":
        boundary = (result.get("after_missing_asr") or {}).get("status")
        if boundary == "已就绪":
            return ""
        # The only identified output answers the wake word. After the bounded wait
        # a fresh WAKE_ACCEPTED isolates the next case, even if readiness was not logged.
        if (result.get("wake_only_output") and result.get("recording_end_reason") == "first_output_timeout"
                and boundary in ("未见完整就绪信号", "未关联到上一轮")):
            return ""
    if outcome in ("reply_unconfirmed", "asr_body_missing") and (result.get("audio_in_window") or
                                           result.get("recording_end_reason") == "unmatched_active_player"):
        return "发现未能归属的播报或活动播放器，未确认本条播完"
    return ""


def save_summary(batch, cases, records, stopped):
    mixed = any(len(c.rounds) > 1 for c in cases)
    if mixed:
        write_turns(batch, cases, records)
    rows = []
    for i, (case, result) in enumerate(zip(cases, records), 1):
        rows.append(dict(case_id=case.case_id, name=case.rounds[0].input_text,
                         passed=None if result["outcome"] == "in_progress" else result["outcome"] == "reply_output_logged",
                         run_dir=str(batch / str(i)),
                         error=result.get("error") or result.get("note") or "", outcome=result["outcome"],
                         wake_handover=result.get("wake_handover"),
                         missing_asr_kind=result.get("missing_asr_kind") if result["outcome"] == "asr_body_missing" else None))
    passed = sum(row["passed"] is True for row in rows)
    failed = sum(row["passed"] is False for row in rows)
    round_counts = {}
    if mixed:
        round_counts = dict(planned_rounds=sum(len(c.rounds) for c in cases),
                            played_rounds=sum(r.get("played_rounds", int(bool(r.get("question_playback_completed"))))
                                              for r in records))
    write_json(batch / "summary.json", dict(**round_counts, results=rows, total=len(cases), executed=len(rows),
               passed=passed, failed=failed, errors=0, not_run=len(cases)-len(rows),
               asr_body_missing=sum(r["outcome"] == "asr_body_missing" for r in rows),
               remaining_case_ids=[c.case_id for c in cases[len(rows):]], stop_reason=stopped))


def write_results_csv(batch, cases, records, stopped):
    def flag(value):
        return "" if value is None else ("是" if value else "否")

    with (batch / "batch_results.csv").open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["序号", "用例ID", "执行状态", "唤醒成功", "参考问句", "ASR原文", "整句匹配", "WER",
                         "疑似带入唤醒词", "已匹配正文播报输出", "录音结束原因", "说明", "证据目录",
                         "正文额外前缀", "同窗其他非空ASR", "结果类型", "回复关联ASR", "整句评分文本", "下一条唤醒前状态", "ADB唤醒兜底"])
        for i, case in enumerate(cases, 1):
            ref = case.rounds[0].input_text
            if i > len(records):
                writer.writerow([i, case.case_id, "未执行", "", ref, "", "", "", "", "", "", stopped, "", "", "", "", "", "", "", ""])
                continue
            r = records[i-1]
            passed = r["outcome"] == "reply_output_logged"
            details = [r.get("error") or r.get("note"), r.get("wer_note")]
            if r.get("confirmed_wake_mistranscription"):
                details.append("正文前缀为已确认的唤醒词误识别")
            transcript = r.get("asr_text")
            if transcript is None and "asr_segments" in r:
                transcript = "\n".join(s["text"] for s in r["asr_segments"])
            status = "进行中" if r["outcome"] == "in_progress" else ("通过" if passed else "失败")
            writer.writerow([i, case.case_id, status, flag(r.get("voice_wake_confirmed", r.get("wake_confirmed", r.get("wake_accepted")))), ref,
                             transcript, flag(r.get("sentence_match")),
                             format(r["wer"], ".2%") if r.get("wer") is not None else "",
                             "待复核" if r.get("asr_extra_prefix") and r.get("suspected_wake_prefix") is None
                             else flag(r.get("suspected_wake_prefix")), flag(r.get("tts_first_output")),
                             r.get("recording_end_reason") or r["outcome"],
                             "；".join(x for x in details if x), str(i), r.get("asr_extra_prefix"),
                             " | ".join(r.get("other_asr_texts") or []), r["outcome"], r.get("reply_asr_text"), r.get("asr_text"),
                             (r.get("wake_handover") or {}).get("status"), flag((r.get("adb_wake_fallback") or {}).get("ok"))])


def load_batch(args):
    cases = load_dialogue_cases(args.excel)
    if args.case_id:
        ids = {v.strip() for v in args.case_id.split(",") if v.strip()}
        missing = ids.difference(c.case_id for c in cases)
        if missing:
            raise ValueError("数据集中没有这些用例：" + ", ".join(sorted(missing)))
        cases = [c for c in cases if c.case_id in ids]
    if not cases:
        raise ValueError("没有可执行的语音用例")
    for case in cases:
        if any(str(row.metadata.get(k) or "no").strip().lower() not in ("no", "false", "0")
               for row in case.rounds for k in ("is_bargein", "expect_bargein")):
            raise ValueError(f"{case.case_id}：当前语音联调不支持打断用例")
    validate_assets(cases, args.audio_dir or args.excel.parent)
    return cases


def run(args):
    cases = load_batch(args)
    args.output.mkdir(parents=True, exist_ok=True)
    batch = Path(mkdtemp(prefix="voice-", dir=args.output)).resolve()
    print(f"批次目录：{batch}", flush=True)
    write_json(batch / "input.json", dict(
        csv_sha256=hashlib.sha256(args.excel.read_bytes()).hexdigest(),
        case_ids=[case.case_id for case in cases],
    ))
    seen_wakes = set()
    records = []
    stopped = ""
    timeout = getattr(args, "ready_timeout", 90)
    if type(timeout) is not int or timeout <= 0:
        raise ValueError("就绪等待时长须为正整数，单位为秒")
    def save_checkpoint(index, record):
        records[index - 1:index] = [record]
        save_summary(batch, cases, records, "")
        write_results_csv(batch, cases, records, "")

    save_summary(batch, cases, records, stopped)
    quality = None
    if getattr(args, "quality_model_config", None):
        from echo_eval.judge.dialogue_quality import BackgroundQuality
        try:
            quality = BackgroundQuality(batch, sum(len(case.rounds) for case in cases),
                                        getattr(args, "quality_model_config", None))
            print(f"独立指标评测已启动，结果 {quality.out}", flush=True)
        except (OSError, RuntimeError) as exc:
            print(f"后台评测未启动，可独立回评：{exc}", file=sys.stderr)
    try:
        monitor_context = nullcontext()
        mixed = any(len(c.rounds) > 1 for c in cases)
        if mixed:
            args.turn_wait_seconds = TURN_WAIT_SECONDS
            timeout = min(timeout, TURN_WAIT_SECONDS)
        if len(cases) > 1 or mixed:
            state_dir = batch / "wake-state"
            state_dir.mkdir()
            monitor_context = (DialogueMonitor if mixed else WakeMonitor)(connected_adb(args), state_dir)
        with monitor_context as monitor:
            previous_start = None
            allowed = ("已就绪", "未观察到新会话")

            def before_wake():
                nonlocal previous_start
                try:
                    end = monitor.mark()
                except (OSError, RuntimeError) as exc:
                    if records:
                        records[-1]["wake_handover"]["status"] = "就绪复核失败"
                    raise WakeBoundaryError(f"无法复核设备状态，未播放唤醒词：{exc}") from exc
                if records:
                    previous = records[-1]
                    events = monitor.items[previous_start:end]
                    handover = previous["wake_handover"]
                    if "recovery_index" in handover:
                        proof = restart_proof(monitor.items[handover["recovery_index"]:end], handover["device_pid"])
                    else:
                        proof = readiness(events, previous.get("wake_event"))
                    handover.update(proof)
                    if proof["status"] not in allowed:
                        raise WakeBoundaryError("开播前未确认设备仍可唤醒：" + proof["status"])
                    # A late admission in the previous window belongs to that stimulus.
                    for event in events:
                        if event["event"] in ("WAKE_DETECTED", "WAKE_ACCEPTED"):
                            key = CaseTimingStream.detected_key(event)
                            if key is not None:
                                seen_wakes.add(key)
                        if event["event"] == "WAKE_ACCEPTED" and wake_identity(event) is not None:
                            seen_wakes.add(wake_identity(event))
                previous_start = end

            for i, case in enumerate(cases, 1):
                if records:
                    previous = records[-1]
                    label = f"上一条录音已结束，等待 S50 恢复待唤醒（上限 {timeout} 秒）"
                    print(label, flush=True)
                    wait_start = time.monotonic()
                    proof = monitor.wait_ready(previous_start, previous.get("wake_event"), timeout)
                    if (getattr(args, "recover_ready_timeout", False) and previous.get("wake_event")
                            and proof["status"] == "未见完整就绪信号"):
                        proof = recover_handover(monitor, previous_start, previous)
                    previous["wake_handover"] = dict(proof, waited_seconds=round(time.monotonic() - wait_start, 2))
                    print("下一条唤醒前状态：" + proof["status"], flush=True)
                    if proof["status"] not in allowed:
                        stopped = "未确认上一轮已退出并恢复待唤醒：" + proof["status"]
                        break
                print(f"[{i}/{len(cases)}] {case.case_id}  {case.rounds[0].input_text}", flush=True)
                if len(case.rounds) > 1:
                    result = capture_multi(args, case, i, batch / str(i), seen_wakes, monitor, before_wake,
                                           on_checkpoint=save_checkpoint)
                else:
                    result = capture_case(args, case, i, batch / str(i), seen_wakes, monitor is not None,
                                          before_wake if monitor is not None else None,
                                          wait_after_missing_asr=monitor is None)
                if result["outcome"] == "boundary_unconfirmed":
                    stopped = result.get("error") or result.get("note") or "未确认用例开始边界"
                    break
                records[i - 1:i] = [result]
                # For a missed utterance, the batch monitor handles readiness after recording.
                stopped = stop_reason(result, monitors_readiness=monitor is not None)
                if (mixed and i < len(cases) and result.get("session_close")
                        and not result["session_close"]["ok"] and result.get("wake_event")
                        and result["outcome"] not in ("capture_error", "interrupted")):
                    print("收尾未确认，下一用例须通过设备就绪复核", flush=True)
                    stopped = ""
                if (stopped and not result.get("session_close") and monitor is not None and getattr(args, "recover_ready_timeout", False)
                        and result.get("wake_event") and result["outcome"] in ("reply_unconfirmed", "playback_end_unconfirmed")):
                    # Keep the failed result; the monitored handover gates the next stimulus.
                    stopped = ""
                save_summary(batch, cases, records, stopped)
                if quality:
                    quality.checkpoint(i)
                if stopped:
                    break
    except KeyboardInterrupt:
        stopped = "操作员中止批次"
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
        stopped = "无法继续语音批次：" + str(exc)
    finally:
        if quality:
            quality.checkpoint(len(records), closed=True)
    if stopped:
        if records and records[-1]["outcome"] == "in_progress":
            partial = records[-1]
            outcome = "interrupted" if stopped == "操作员中止批次" else "capture_error"
            partial.update(outcome=outcome, error=stopped, note=stopped)
            write_json(batch / str(len(records)) / "voice.json", partial)
        print(f"批次停止：{stopped}；未执行 {len(cases)-len(records)} 条", flush=True)
        save_summary(batch, cases, records, stopped)
    write_results_csv(batch, cases, records, stopped)
    print(f"批次结果表：{batch / 'batch_results.csv'}", flush=True)
    print(f"summary_path: {batch / 'summary.json'}", flush=True)
    return int(bool(stopped) or any(r["outcome"] != "reply_output_logged" for r in records))
