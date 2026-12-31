"""Score pairs of WAV files from a device without an Echo Eval log adapter."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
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
FIELDS = {"case_id", "turn", "mixed_sha256", *FLAGS, *MARKS, *REFERENCES}


class _AudioIssue(ValueError):
    """A single turn lacks valid evidence. Structural and output errors still abort."""


def _unique_fields(pairs):
    row = dict(pairs)
    if len(row) != len(pairs):
        raise ValueError("清单字段重复")
    return row


def _manifest(source):
    path = checked(source / "manifest.json")
    if not path.is_file() or path.stat().st_size > 2 * 1024 * 1024:
        raise ValueError("缺少 manifest.json 或清单超过 2 MiB")
    rows = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique_fields)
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


def _wav(path, limit):
    try:
        if not path.is_file() or path.stat().st_size > 24 * 1024 * 1024:
            raise _AudioIssue("missing_" + path.stem)
        data = path.read_bytes()
    except OSError:
        raise _AudioIssue("missing_" + path.stem) from None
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
    return data, frames * 1000 // rate


def _stage(source, batch):
    issues = []
    size = 0
    for number, row in _manifest(source):
        case, turn = row["case_id"], row["turn"]
        folder = f"turn-{turn}"
        dest = batch / str(number) / folder
        dest.mkdir(parents=True)
        meta = dict(case_id=case, turn=turn, evidence_source="audio_only",
                    question_playback_completed=row["played"], reply_interrupted=row["interrupted"])
        meta.update({key:row[key] for key in REFERENCES if key in row})
        if row["played"]:
            root = source / case / folder
            prompt = checked(root / "question.wav")
            recording = checked(root / "microphone.wav")
            try:
                question, duration = _wav(prompt, 32)
                if row["mixed"]:
                    digest = row.get("mixed_sha256")
                    if not isinstance(digest, str) or digest.lower() != hashlib.sha256(question).hexdigest():
                        raise _AudioIssue("mixed_digest")
                    meta["noise_mix"] = {"mixedSha256": digest.lower()}
                if row["mixed"] or any(key in row for key in MARKS):
                    start, stop = (row.get(key) for key in MARKS)
                    if type(start) is not int or type(stop) is not int or not 0 <= start < stop <= duration:
                        raise _AudioIssue("speech_bounds")
                    meta.update(speech_onset_ms=start, speech_offset_ms=stop)
                microphone, _ = _wav(recording, MAX_MIC_SECONDS)
            except _AudioIssue as exc:
                # Do not let a rejected mixture fall through to clean-question alignment.
                code = meta["audio_import_issue"] = str(exc)
                issues.append(dict(case_id=case, turn=turn, code=code, reason=AUDIO_IMPORT_MESSAGES[code]))
            else:
                size += len(question) + len(microphone)
                if size > MAX_BYTES:
                    raise ValueError("本批音频超过 512 MiB，请拆分清单")
                (dest / prompt.name).write_bytes(question)
                (dest / recording.name).write_bytes(microphone)
        write_atomic(dest / "voice.json", meta)
    return issues


def score_audio_batch(source: Path, output: Path, *, transcribe=False, score_content=False,
                      score_mos=False, model_config=None, audio_profile=None, text_profile=None):
    if score_content and not transcribe:
        raise ValueError("独立内容评分需同时指定 --transcribe")
    if transcribe and dialogue_transcription.configured() is None:
        raise ValueError("请先设置本机转写程序 ECHO_EVAL_REPLY_RECOGNIZER")
    if any(path.absolute().drive.startswith("\\\\") for path in (source, output)):
        raise ValueError("仅允许本地输入与输出目录")
    source, output = checked(source.absolute()), checked(output.absolute())
    if source == output or source in output.parents or output.exists():
        raise ValueError("请在输入目录外指定全新的输出目录")
    with TemporaryDirectory(dir=output.parent) as staging:
        batch = Path(staging)
        issues = _stage(source, batch)
        requested = frozenset(k for k, enabled in (("text", score_content), ("mos", score_mos)) if enabled)
        output.mkdir()
        summary = score_batch(
            batch, output, (model_config or default_config()) if requested else None,
            audio_profile or os.environ.get("ECHO_EVAL_AUDIO_PROFILE", "voxtest-mos"),
            text_profile or os.environ.get("ECHO_EVAL_TEXT_PROFILE", "vl_eval"),
            replay_mode="paired" if requested else "offline", local_transcription=transcribe,
            paired_metrics=requested)
        summary.update(evidence_source="audio_only", audio_import_issues=issues)
        summary["recording_options"] = dict(transcribe=transcribe, score_content=score_content, score_mos=score_mos)
        write_atomic(output / "summary.json", summary)
        return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description="逐轮分析问句与麦克风 WAV，无需设备日志，默认离线", allow_abbrev=False)
    parser.add_argument("source", type=Path, help="含 manifest.json 的目录")
    parser.add_argument("output", type=Path, help="输入目录外的新报告目录，父目录应已存在")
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
