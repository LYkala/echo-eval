"""Report-only triage. No device verdict or metric eligibility depends on this module."""
from __future__ import annotations

import hashlib
import math
import wave

from echo_eval.judge.dialogue_qa import timing_value


AUDIO_IMPORT_MESSAGES = {
    "missing_question": "question.wav 缺失或超过 24 MiB",
    "missing_microphone": "microphone.wav 缺失或超过 24 MiB",
    "invalid_question": "question.wav 格式、时长或完整性不符合要求",
    "invalid_microphone": "microphone.wav 格式、时长或完整性不符合要求",
    "mixed_digest": "混噪播放文件摘要缺失或不符",
    "speech_bounds": "问句语音起止标注缺失或超出播放文件",
}
LABELS = {"capture": "采集异常", "acoustic": "声学风险", "response": "响应待核",
          "scoring": "评分异常", "insufficient": "证据不足"}
ERRORS = ("configuration_error", "unsupported_audio", "error")
MODELS = ("text", "mos", "segment_mos", "e2e_mos")
METRICS = ("asr", "timing", "qa_error", "text", "mos", "segment_mos")
NOTES = {
    "question": "核对实际播放的问句 WAV",
    "microphone": "核对麦克风 WAV、采集设备与文件回传",
    "mixed_digest": "核对混噪播放文件及摘要，不能用干声代替",
    "import": "核对录音导入清单和问句标注",
    "capture_error": "检查采集异常记录",
    "silent_input": "麦克风整段为数字静音，检查输入通道和增益",
    "dropout": "问句后有长段数字静音，检查录音中断或静音门限",
    "interference": "复听背景声和瞬态声，核对问句音量与麦克风位置",
    "multiple": "录音含多段声音，复核是否有串音或其他说话人",
    "quiet": "观察窗内未检出持续回复声，复听录音并检查设备外放",
    "unverified_output": "已记录首播，录音未确认回复声，核对外放与收音",
    "timeout": "等待回复超时，复核设备响应和录音时长",
    "metric_error": "查看对应指标的计算或模型错误",
    "configuration": "检查模型配置及音频输入支持",
    "unresolved": "录音边界或回复归属不足，需复核",
    "no_metric": "没有可核验的单轮指标",
    "diagnostic_error": "诊断未完成，需复核证据格式",
}


def processed(record):
    return record.get("played") and all(record.get(k, {}).get("status") != "pending" for k in MODELS[:-1])


def _measured(record):
    for key in ("asr", "text", "mos", "segment_mos"):
        metric = record.get(key, {})
        value = metric.get("accuracy" if key == "asr" else "score")
        if metric.get("status") == "scored" and type(value) in (int, float) and math.isfinite(value):
            return True
    if record.get("asr_tail", {}).get("status") == "有效":
        return True
    for key in ("first_audio_ms", "asr_first_ms", "tail_to_output_ms"):
        if key == "asr_first_ms" and record["timing"].get("asr_event") == "ASR_FINAL":
            continue
        value = timing_value(record, key)
        if value is not None and value >= 0:
            return True
    return False


def _wav(path, mix=None):
    """Return a defect code, or an empty string. Scan once per turn, never on each publish."""
    key = path.stem
    try:
        if not path.is_file() or path.is_symlink() or path.resolve() != path.absolute():
            return key
        with path.open("rb") as stream:
            if mix:
                expected = mix.get("mixedSha256") if isinstance(mix, dict) else None
                digest = hashlib.sha256()
                for chunk in iter(lambda: stream.read(131072), b""):
                    digest.update(chunk)
                if not isinstance(expected, str) or digest.hexdigest() != expected.lower():
                    return "mixed_digest"
                stream.seek(0)
            with wave.open(stream, "rb") as audio:
                frames, width = audio.getnframes(), audio.getsampwidth()
                if not frames or not 1 <= width <= 4 or audio.getframerate() < 100:
                    return key
                audio.setpos(frames - 1)
                if len(audio.readframes(1)) != width * audio.getnchannels():
                    return key
                if key == "microphone":
                    audio.rewind()
                    zero = b"\x80" if width == 1 else b"\0"
                    for data in iter(lambda: audio.readframes(16384), b""):
                        if data.strip(zero):
                            break
                    else:
                        return "silent_input"
    except (EOFError, OSError, ValueError, RuntimeError, wave.Error, OverflowError):
        return key
    return ""


def _audio_defects(directory, meta):
    if meta.get("evidence_source") == "audio_only" and meta.get("audio_import_issue"):
        issue = meta["audio_import_issue"]
        return [{"missing_question": "question", "invalid_question": "question",
                 "missing_microphone": "microphone", "invalid_microphone": "microphone",
                 "mixed_digest": "mixed_digest"}.get(issue, "import")]
    media = directory / "steps" if (directory / "steps").is_dir() else directory
    defects = (_wav(media / "question.wav", meta.get("noise_mix")), _wav(media / "microphone.wav"))
    return [code for code in defects if code]


def _response(meta, record):
    # Translate optional device evidence here. Silence alone cannot establish fault.
    owner = meta.get("attribution") or {}
    end = meta.get("recording_end_reason")
    if (meta.get("planned_interruption") or meta.get("reply_interrupted") or meta.get("context_reset_at")
            or meta.get("barge") or meta.get("barge_output") or record.get("interrupted_caption")
            or owner.get("status") == "uncertain" or owner.get("reply_reassigned") or owner.get("reply_source_turns")
            or end == "interrupted_reply_ready" or meta.get("outcome") in ("interrupted", "boundary_unconfirmed")):
        return None
    timing = record["timing"]
    status = timing.get("recording_status")
    if status == "speech" or timing.get("first_audio_ms") is not None or status == "unavailable":
        return None
    if status == "no_speech":
        return "quiet"
    if meta.get("evidence_source") != "audio_only":
        if meta.get("match_status") == "matched" and meta.get("tts_first_output"):
            return "unverified_output"
        if end in ("no_progress_timeout", "playback_timeout", "no_audible_reply_timeout"):
            return "timeout"
    return None


def inspect_turn(directory, meta, record, risk=None):
    """Keep structured, bounded reason codes. Never copy log text or model errors."""
    health = dict(captured=False, measured=False, audio_only=meta.get("evidence_source") == "audio_only", issues={})
    issues = health["issues"]
    try:
        health["measured"] = _measured(record)
        states = [record.get(k, {}).get("status") for k in (*METRICS, "transcription", "transcript_content")]
        if any(state in ERRORS for state in states):
            issues["scoring"] = ["metric_error" if "error" in states else "configuration"]
        defects = _audio_defects(directory, meta)
        health["captured"] = not defects or defects == ["silent_input"]
        if meta.get("outcome") == "capture_error" or (meta.get("window_result") or {}).get("outcome") == "capture_error":
            defects.append("capture_error")
        if defects:
            issues["capture"] = defects
        if risk in ("dropout", "interference", "multiple"):
            issues["acoustic"] = [risk]
        if not defects and not risk and record["timing"].get("status") != "error":
            response = _response(meta, record)
            if response:
                issues["response"] = [response]
        if not health["measured"]:
            issues["insufficient"] = ["no_metric"]
        elif record["timing"].get("recording_status") == "uncertain" and not meta.get("planned_interruption"):
            issues["insufficient"] = ["unresolved"]
    except MemoryError:
        raise
    except Exception:
        # A malformed optional diagnostic must never discard another metric.
        issues["insufficient"] = ["diagnostic_error"]
    return health


def aggregate(records):
    played = [r for r in records if r.get("played")]
    done = [r for r in played if processed(r)]
    if any("played" not in r for r in records) or any("platform_health" not in r for r in done):
        return None  # Historical reports cannot be diagnosed from totals.
    turns = [r["platform_health"] for r in done]
    models = dict(scored=0, failed=0, reused=0)
    for record in records:
        for key in (*MODELS, "transcript_content"):
            # A session lives on the first row, which may be unplayed.
            if key != "e2e_mos" and not processed(record):
                continue
            result = record.get(key, {})
            status = result.get("status")
            if result.get("reused_from_report") and status == "scored":
                models["reused"] += 1
            elif type(result.get("attempts")) is int and result["attempts"] > 0:
                if status == "scored":
                    models["scored"] += 1
                elif status in ERRORS:
                    models["failed"] += 1
    return dict(version=1, played=len(played), processed=len(done), models=models,
                issues={k: sum(k in h["issues"] for h in turns) for k in LABELS},
                **{k: sum(h[k] for h in turns) for k in ("captured", "measured", "audio_only")})
