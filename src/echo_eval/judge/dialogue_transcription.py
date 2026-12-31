"""Opt-in local transcription of an isolated assistant reply, never device ASR."""
from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import wave

from echo_eval.judge.dialogue_qa import playback_confirmed
from echo_eval.judge.dialogue_recording import disrupted
from echo_eval.judge.dialogue_timing import _local_reply_allowed


SOURCE = "local_recognizer"
TIMEOUT = 30
MAX_OUTPUT = 32 * 1024


# Fixed program text. Only the WAV bytes pass through stdin. This uses the
# installed desktop recognizer, never the shared microphone or a cloud service.
WINDOWS_ZH = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
try {
    Add-Type -AssemblyName System.Speech
    $engine = [System.Speech.Recognition.SpeechRecognitionEngine]::new([cultureinfo]'zh-CN')
    $engine.LoadGrammar([System.Speech.Recognition.DictationGrammar]::new())
} catch { exit 44 }
$wave = [System.IO.MemoryStream]::new()
try {
    [Console]::OpenStandardInput().CopyTo($wave)
    $wave.Position = 0
    $engine.SetInputToWaveStream($wave)
    $parts = do {
        $part = $engine.Recognize([TimeSpan]::FromMinutes(6))
        if ($null -ne $part) { $part.Text }
    } while ($null -ne $part -and $null -ne $engine.AudioFormat)
    [Console]::Write((ConvertTo-Json -Compress -InputObject @{text=($parts -join ' ')}))
} finally {
    $engine.Dispose()
    $wave.Dispose()
}
"""


def _identity(path):
    if (not path.is_absolute() or str(path).startswith(("\\\\", "//"))
            or path.is_symlink() or path.resolve() != path or not path.is_file()):
        raise ValueError("需要本机普通文件的绝对路径")
    info = path.stat()
    return info.st_size, info.st_mtime_ns, info.st_ino


@dataclass(frozen=True)
class Recognizer:
    program: Path
    model: Path | None
    revision: str
    windows_zh: bool = False

    @cached_property
    def identity(self):
        # Hash the model once per batch. A replaced executable/model requires a new batch.
        paths = [self.program] if self.model is None else [self.program, self.model]
        if os.name == "nt" and self.program.suffix.lower() not in (".exe", ".py"):
            raise ValueError("只支持本地可执行文件或 Python 脚本")
        files = [(p, _identity(p)) for p in paths]
        digest = hashlib.sha256(b"local-reply-v1\0" + self.revision.encode() + b"\0")
        if self.windows_zh:
            if self.model is not None or os.name != "nt":
                raise ValueError("本机中文转写配置无效")
            digest.update(hashlib.sha256(WINDOWS_ZH.encode()).digest())
        for path, _ in files:
            h = hashlib.sha256()
            with path.open("rb") as f:
                for block in iter(lambda: f.read(1 << 20), b""):
                    h.update(block)
            digest.update(h.digest())
        return files, digest.digest()

    def fingerprint(self, wav):
        files, key = self.identity
        if any(_identity(p) != original for p, original in files):
            raise ValueError("本机转写程序或模型已更换")
        return hashlib.sha256(key + hashlib.sha256(wav).digest()).hexdigest()


def configured():
    """Only the operator's process environment can enable an executable."""
    program = os.environ.get("ECHO_EVAL_REPLY_RECOGNIZER", "").strip()
    model = os.environ.get("ECHO_EVAL_REPLY_WHISPER_MODEL", "").strip()
    if not program and not model:
        return None
    builtin = program == "windows-zh"
    if builtin:
        program = Path(os.environ.get("SYSTEMROOT", "")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    return Recognizer(Path(program), Path(model) if model else None,
                      os.environ.get("ECHO_EVAL_REPLY_RECOGNIZER_REVISION", ""), windows_zh=builtin)


def boundaries(record):
    """Use independent audio evidence, with a read-only fallback for older reports."""
    if "reply_audio" in record:
        audio = record.get("reply_audio") or {}
        return audio if audio.get("status") == "whole" and not audio.get("risk") else {}
    return record.get("mos") or {}


def eligible(meta, record):
    owner = meta.get("attribution") or {}
    if (meta.get("review_only") or not record.get("played") or record.get("reply") or record.get("interrupted_caption")
            or (record.get("text_evidence") or {}).get("eligible")
            or disrupted(meta) or meta.get("context_reset_at") or not _local_reply_allowed(meta)
            or meta.get("match_status") == "ambiguous" or owner.get("status") in ("uncertain", "review")
            or owner.get("mixed_finals") or (meta.get("asr_ownership") or {}).get("inferred")):
        return False
    timing, clip = record.get("timing") or {}, boundaries(record)
    if (clip.get("source") != "microphone.wav" or not clip.get("end_basis")
            or clip.get("clip") not in (None, "reply.wav") or clip.get("eligible")
            or timing.get("recording_status") in ("unavailable", "no_speech")):
        return False
    if meta.get("noise_mix") and not (timing.get("pcm_verified") and meta["noise_mix"].get("mixedSha256")):
        return False
    acoustic = (timing.get("acoustic_clip_ready") and timing.get("recording_status") != "uncertain"
                and clip.get("start_ms") == timing.get("acoustic_onset_ms")
                and clip.get("end_ms") == timing.get("acoustic_end_ms"))
    linked = (meta.get("match_status") == "matched" and meta.get("tts_first_output")
              and playback_confirmed(meta, timing))
    return bool(acoustic or linked)


def _valid_audio(wav, clip):
    start, end = clip.get("start_ms"), clip.get("end_ms")
    if (type(start) is not int or type(end) is not int or not 0 <= start < end or end - start > 300000
            or not isinstance(wav, bytes) or len(wav) > 24 * 1024 * 1024):
        return False
    with wave.open(io.BytesIO(wav), "rb") as audio:
        rate, frames = audio.getframerate(), audio.getnframes()
        if (audio.getnchannels() != 1 or audio.getsampwidth() != 2 or not 8000 <= rate <= 96000
                or abs(frames * 1000 - (end - start) * rate) > rate):
            return False
        data = audio.readframes(frames)
        return len(data) == frames * 2 and bool(data.strip(b"\0"))


def normalized_text(value):
    if not isinstance(value, str) or len(value) > 4096 or "\0" in value:
        raise ValueError("无效转写")
    # Reject lone UTF-16 surrogates before storing the result in reports.
    value.encode("utf-8")
    text = " ".join(value.split())
    if text.upper() in ("[BLANK_AUDIO]", "[NO_SPEECH]", "[SILENCE]"):
        return ""
    return text


def _recognize(recognizer, wav):
    # The child receives neither the job payload nor the agent's cloud/model credentials.
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "TMP", "TEMP", "LANG", "LC_ALL") if k in os.environ}
    program = recognizer.program
    args = [str(program)]
    if recognizer.windows_zh:
        args += ["-NoLogo", "-NoProfile", "-NonInteractive", "-Command", WINDOWS_ZH]
    elif program.suffix.lower() == ".py":
        args = [sys.executable, "-I", "-B", "-X", "utf8", str(program)]
    with tempfile.TemporaryDirectory(prefix="reply-asr-") as root, tempfile.TemporaryFile() as out:
        folder = Path(root)
        if recognizer.model:
            (folder / "reply.wav").write_bytes(wav)
            args += ["-m", str(recognizer.model), "-l", "auto", "-f", "reply.wav", "-otxt", "-of", "result"]
        subprocess.run(args, cwd=root, env=env, input=b"" if recognizer.model else wav, stdout=out,
                       stderr=subprocess.DEVNULL, timeout=TIMEOUT, check=True, shell=False,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if recognizer.model:
            output = folder / "result.txt"
            if _identity(output)[0] > MAX_OUTPUT:
                raise ValueError("转写过长")
            return normalized_text(output.read_text(encoding="utf-8-sig"))
        out.seek(0)
        data = out.read(MAX_OUTPUT + 1)
        if len(data) > MAX_OUTPUT:
            raise ValueError("转写过长")
        response = json.loads(data.decode("utf-8-sig"))
        if not isinstance(response, dict) or set(response) != {"text"}:
            raise ValueError("无效转写")
        return normalized_text(response["text"])


def transcribe(recognizer, wav, meta, record, previous=()):
    """Return separate, bounded reply evidence. Do not mutate inputs or verdicts."""
    result = dict(source=SOURCE, status="skipped")
    if recognizer is None:
        return dict(result, reason="未启用本机转写")
    if isinstance(recognizer, Recognizer) and recognizer.windows_zh:
        result["engine"] = "windows-zh"
    try:
        if not eligible(meta, record):
            return dict(result, reason="已有回复或缺少可独立归属的整段回复录音")
        clip = boundaries(record)
        if (not _valid_audio(wav, clip)
                or ("clip_sha256" in clip and hashlib.sha256(wav).hexdigest() != clip["clip_sha256"])):
            return dict(result, reason="整段回复录音格式、时长或内容异常")
    except (OSError, EOFError, wave.Error, ValueError, TypeError, RuntimeError, KeyError, AttributeError):
        return dict(result, reason="整段回复录音或归属证据不可用")
    try:
        key = recognizer.fingerprint(wav)
    except (ValueError, OSError, RuntimeError):
        return dict(result, status="configuration_error", reason="请核对本机转写程序和模型文件")
    result.update(fingerprint=key, clip_sha256=hashlib.sha256(wav).hexdigest())
    for saved in previous:
        if (isinstance(saved, dict) and saved.get("status") == "transcribed" and saved.get("source") == SOURCE
                and saved.get("fingerprint") == key and saved.get("clip_sha256") == result["clip_sha256"]):
            try:
                text = normalized_text(saved.get("text"))
            except ValueError:
                continue
            if text:
                return dict(result, status="transcribed", text=text, reused=True)
    try:
        text = _recognize(recognizer, wav)
    except subprocess.TimeoutExpired:
        return dict(result, status="error", reason="本机转写超时")
    except subprocess.CalledProcessError as exc:
        if recognizer.windows_zh and exc.returncode == 44:
            return dict(result, status="configuration_error", reason="请安装或启用 Windows 简体中文桌面语音识别")
        return dict(result, status="error", reason="本机转写失败或结果无效")
    except (subprocess.SubprocessError, ValueError, OSError, RuntimeError):
        return dict(result, status="error", reason="本机转写失败或结果无效")
    if not text:
        return dict(result, reason="本机转写未得到有效回复正文")
    return dict(result, status="transcribed", text=text, reused=False)
