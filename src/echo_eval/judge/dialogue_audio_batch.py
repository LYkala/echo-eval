"""Score pairs of WAV files from a device without an Echo Eval log adapter."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import wave
from tempfile import TemporaryDirectory

from echo_eval.cases.voice_archive import MAX_BYTES
from echo_eval.judge.dialogue_health import AUDIO_IMPORT_MESSAGES
from echo_eval.judge.dialogue_quality import default_config, score_batch, write_atomic
from echo_eval.judge.dialogue_replay import checked
from echo_eval.judge import dialogue_transcription


FLAGS = ("played", "mixed", "interrupted")
MARKS = ("speech_onset_ms", "speech_offset_ms")
MAX_MIC_SECONDS = 300
REFERENCES = ("expected_text", "expected_answer")
CAPTURE = ("capture_status", "reply_end", "review_only", "pre_roll_ms")
FIELDS = {"case_id", "turn", "mixed_sha256", *FLAGS, *MARKS, *REFERENCES, *CAPTURE}
SOURCE_MARKER = "audio-source.json"


class _AudioIssue(ValueError):
    """A single turn lacks valid evidence. Structural and output errors still abort."""


def _unique_fields(pairs):
    row = dict(pairs)
    if len(row) != len(pairs):
        raise ValueError("清单字段重复")
    return row


def _plain_entry(path):
    entry = path.lstat()
    if (stat.S_ISLNK(entry.st_mode)
            or getattr(entry, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not (stat.S_ISDIR(entry.st_mode) or (stat.S_ISREG(entry.st_mode) and entry.st_nlink == 1))):
        raise ValueError("纯录音输入和补算目录不接受链接、硬链接或特殊文件")
    return entry


def _manifest(source, digest):
    path = checked(source / "manifest.json")
    if not path.is_file() or path.stat().st_size > 2 * 1024 * 1024:
        raise ValueError("缺少 manifest.json 或清单超过 2 MiB")
    _plain_entry(path)
    raw = path.read_bytes()
    digest.update(hashlib.sha256(raw).digest())
    rows = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_fields)
    if not isinstance(rows, list) or not 1 <= len(rows) <= 5000:
        raise ValueError("清单应为包含 1 到 5000 轮的 JSON 数组")
    cases, seen = {}, set()
    for i, row in enumerate(rows, 1):
        if not isinstance(row, dict) or row.keys() - FIELDS:
            raise ValueError(f"清单第 {i} 项格式错误或含未支持字段")
        case, turn = row.get("case_id"), row.get("turn")
        if (not isinstance(case, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", case)
                or re.fullmatch(r"CON|AUX|NUL|PRN|COM[0-9]|LPT[0-9]", case, re.I)
                or type(turn) is not int or not 1 <= turn <= 999999):
            raise ValueError(f"清单第 {i} 项用例 ID 或轮次无效")
        name, number = cases.setdefault(case.lower(), (case, len(cases) + 1))
        if case != name or (case, turn) in seen:
            raise ValueError(f"清单第 {i} 项用例大小写冲突或轮次重复")
        seen.add((case, turn))
        if any(type(row.get(key)) is not bool for key in FLAGS):
            raise ValueError(f"清单第 {i} 项必须明确填写 played、mixed 和 interrupted 布尔值")
        if (row.get("capture_status", "unknown") not in ("complete", "truncated", "failed", "unknown")
                or row.get("reply_end", "unknown") not in ("unknown", "interrupted")
                or type(row.get("review_only", False)) is not bool
                or type(row.get("pre_roll_ms", 350)) is not int or row.get("pre_roll_ms", 350) not in (350, 850)):
            raise ValueError(f"清单第 {i} 项采集状态、回复结束状态或复核标记无效")
        if not row["mixed"] and "mixed_sha256" in row:
            raise ValueError(f"清单第 {i} 项混噪标记与摘要冲突")
        for key in REFERENCES:
            if key not in row:
                continue
            value = row[key]
            if (not isinstance(value, str) or not value.strip() or len(value) > 4096 or "\0" in value
                    or any(0xD800 <= ord(ch) <= 0xDFFF for ch in value)):
                raise ValueError(f"清单第 {i} 项 {key} 需要 1 到 4096 字符的有效文本")
        if "expected_answer" in row and "expected_text" not in row:
            raise ValueError(f"清单第 {i} 项有参考答案但没有参考问句 expected_text")
        yield number, row


def _input_bytes(path, digest):
    # Bind the exact bytes used for scoring, including malformed pairs.
    try:
        info = _plain_entry(path)
        data = path.read_bytes() if stat.S_ISREG(info.st_mode) and info.st_size <= 24 * 1024 * 1024 else None
    except OSError:
        data = None
    digest.update(b"-" if data is None else b"+" + hashlib.sha256(data).digest())
    return data


def _wav_duration(path, data, limit):
    if data is None:
        raise _AudioIssue("missing_" + path.stem)
    try:
        with wave.open(io.BytesIO(data), "rb") as audio:
            rate, frames = audio.getframerate(), audio.getnframes()
            if (audio.getsampwidth() != 2 or audio.getnchannels() != 1
                    or rate not in (16000, 24000, 48000) or not 0 < frames <= rate * limit
                    or len(audio.readframes(frames)) != frames * 2):
                raise wave.Error()
    except (wave.Error, EOFError, RuntimeError):
        # wave can raise RuntimeError when a chunk extends past its RIFF container.
        raise _AudioIssue("invalid_" + path.stem) from None
    return frames * 1000 // rate


def _stage(source, batch):
    issues = []
    digest = hashlib.sha256()
    size = 0
    for number, row in _manifest(source, digest):
        case, turn = row["case_id"], row["turn"]
        folder = f"turn-{turn}"
        dest = batch / str(number) / folder
        dest.mkdir(parents=True)
        meta = dict(case_id=case, turn=turn, evidence_source="audio_only",
                    question_playback_completed=row["played"], reply_interrupted=row["interrupted"])
        meta.update({key:row[key] for key in REFERENCES + CAPTURE if key in row})
        # A recording window cannot attest to device completion. New fields
        # may restrict legacy inputs, never clear an interruption.
        if row.get("capture_status") in ("truncated", "failed") or row.get("reply_end") == "interrupted":
            meta["reply_interrupted"] = True
        if row["played"]:
            root = source / case / folder
            prompt = checked(root / "question.wav")
            recording = checked(root / "microphone.wav")
            question = _input_bytes(prompt, digest)
            microphone = _input_bytes(recording, digest)
            size += len(question or b"") + len(microphone or b"")
            if size > MAX_BYTES:
                raise ValueError("本批音频超过 512 MiB，请拆分清单")
            try:
                duration = _wav_duration(prompt, question, 32)
                if row["mixed"]:
                    mixed_hash = row.get("mixed_sha256")
                    if not isinstance(mixed_hash, str) or mixed_hash.lower() != hashlib.sha256(question).hexdigest():
                        raise _AudioIssue("mixed_digest")
                    meta["noise_mix"] = {"mixedSha256": mixed_hash.lower()}
                if row["mixed"] or any(key in row for key in MARKS):
                    start, stop = (row.get(key) for key in MARKS)
                    if type(start) is not int or type(stop) is not int or not 0 <= start < stop <= duration:
                        raise _AudioIssue("speech_bounds")
                    meta.update(speech_onset_ms=start, speech_offset_ms=stop)
                _wav_duration(recording, microphone, MAX_MIC_SECONDS)
            except _AudioIssue as exc:
                # Do not let a rejected mixture fall through to clean-question alignment.
                code = meta["audio_import_issue"] = str(exc)
                issues.append(dict(case_id=case, turn=turn, code=code, reason=AUDIO_IMPORT_MESSAGES[code]))
            else:
                (dest / prompt.name).write_bytes(question)
                (dest / recording.name).write_bytes(microphone)
        write_atomic(dest / "voice.json", meta)
    return issues, digest.hexdigest()


def _directory_id(path):
    info = _plain_entry(path)
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError("纯录音输入和报告必须为独立目录")
    return os.path.normcase(str(path)), info.st_dev, info.st_ino


def _bind_report(source, output, options, input_digest, resume):
    # The staging directory is different on every run. Bind both persistent
    # roots and the operator's choices without saving paths or configuration.
    if not resume:
        output.mkdir()
    identity = [_directory_id(source), _directory_id(output), options, input_digest]
    marker = output / SOURCE_MARKER
    expected = dict(version=1, fingerprint=hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest())
    if not resume:
        write_atomic(marker, expected)
        return
    try:
        info = _plain_entry(marker)
    except FileNotFoundError:
        raise ValueError("补算需要本入口原先生成的纯录音报告目录") from None
    if not stat.S_ISREG(info.st_mode) or info.st_size > 1024:
        raise ValueError("补算需要本入口原先生成的纯录音报告目录")
    if json.loads(marker.read_text(encoding="utf-8"), object_pairs_hook=_unique_fields) != expected:
        raise ValueError("原始目录、清单、音频或启用项已变化，请使用新报告目录")
    # Check existing locks, checkpoints and every intermediate case/turn
    # directory before any worker is allowed to open or replace them.
    pending = [output]
    while pending:
        for child in pending.pop().iterdir():
            if stat.S_ISDIR(_plain_entry(child).st_mode):
                pending.append(child)


def score_audio_batch(source: Path, output: Path, *, transcribe=False, score_content=False,
                      score_mos=False, model_config=None, audio_profile=None, text_profile=None,
                      resume=False, retry_unknown=False):
    if retry_unknown and not resume:
        raise ValueError("--retry-uncertain-requests 只能在核对回执后配合 --resume 使用")
    if score_content and not transcribe:
        raise ValueError("独立内容评分需同时指定 --transcribe")
    if transcribe and dialogue_transcription.configured() is None:
        raise ValueError("请先设置本机转写程序 ECHO_EVAL_REPLY_RECOGNIZER")
    if any(path.absolute().drive.startswith("\\\\") for path in (source, output)):
        raise ValueError("仅允许本地输入与输出目录")
    source, output = checked(source.absolute()), checked(output.absolute())
    if source == output or source in output.parents or output in source.parents or (not resume and output.exists()):
        raise ValueError("请在输入目录外指定全新的输出目录")
    if resume and not output.is_dir():
        raise ValueError("补算需要已存在的原报告目录")
    options = dict(transcribe=transcribe, score_content=score_content, score_mos=score_mos)
    requested = frozenset(k for k, enabled in (("text", score_content), ("mos", score_mos)) if enabled)
    config = (model_config or default_config()) if requested else None
    audio = audio_profile or os.environ.get("ECHO_EVAL_AUDIO_PROFILE", "voxtest-mos")
    text = text_profile or os.environ.get("ECHO_EVAL_TEXT_PROFILE", "vl_eval")
    with TemporaryDirectory(dir=output.parent) as staging:
        batch = Path(staging)
        issues, digest = _stage(source, batch)
        _bind_report(source, output, [options, os.path.abspath(config) if config else None,
                                     audio if score_mos else None, text if score_content else None], digest, resume)
        metadata = dict(evidence_source="audio_only", audio_import_issues=issues, recording_options=options)
        return score_batch(batch, output, config, audio, text, replay_mode="paired" if requested else "offline",
                           local_transcription=transcribe, paired_metrics=requested, paired_metadata=metadata,
                           paired_resume=resume, retry_unknown=retry_unknown)


def main(argv=None):
    parser = argparse.ArgumentParser(description="逐轮分析问句与麦克风 WAV，无需设备日志，默认离线", allow_abbrev=False)
    parser.add_argument("source", type=Path, help="含 manifest.json 的目录")
    parser.add_argument("output", type=Path, help="输入目录外的新报告目录。补算时指定原报告目录")
    parser.add_argument("--resume", action="store_true", help="在原报告目录补算，须使用原始输入和相同的转写与评分选项")
    parser.add_argument("--retry-uncertain-requests", action="store_true", dest="retry_unknown",
                        help="核对服务端回执后，允许重试上次未保存回执的请求。须同时指定 --resume，可能重复计费")
    parser.add_argument("--transcribe", action="store_true", help="使用显式配置的本机程序独立转写完整回复")
    parser.add_argument("--score-content", action="store_true",
                        help="将参考问句、可选参考答案和转写正文发给文本模型评分，可能计费。需 --transcribe")
    parser.add_argument("--score-mos", action="store_true",
                        help="将可评的整段回复或单独片段发给音质模型评分，可能计费。不上传整场录音")
    parser.add_argument("--model-config", type=Path, help="本机评审模型配置文件")
    parser.add_argument("--audio-profile", help="音质模型配置名")
    parser.add_argument("--text-profile", help="文本模型配置名")
    args = parser.parse_args(argv)
    try:
        summary = score_audio_batch(**vars(args))
    except (OSError, RuntimeError, ValueError) as exc:
        parser.error(str(exc))
    stats = summary["recording"]
    extra = summary.get("supplementary", {})
    print(f"已播问句 {stats['played']} 轮，测得首音 {stats['measured']} 轮，整段音质候选 {stats['isolated']} 轮，"
          f"片段音质候选 {summary['segment_mos']['eligible']} 轮，"
          f"导入缺项 {len(summary['audio_import_issues'])} 轮。")
    if args.transcribe:
        print(f"本机转写成功 {extra.get('transcribed',0)} 轮，异常 {extra.get('transcription_errors',0)} 轮。")
    if args.score_content or args.score_mos:
        print(f"独立内容出分 {extra.get('content_scored',0)} 轮，整段 MOS 出分 {summary['mos_status'].get('scored',0)} 轮，"
              f"片段 MOS 出分 {summary['segment_mos']['scored']} 轮。详见 turns.html。")
    else:
        print("未调用评分模型，未判定交互成败。")


if __name__ == "__main__":
    main()
