"""Re-score a single cloud capture from an immutable subset of its evidence."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile

from echo_eval.cases.cloud_voice_dataset import archive_cases
from echo_eval.cases.voice_archive import MAX_BYTES
from echo_eval.judge.dialogue_evidence import read_json
from echo_eval.judge.dialogue_independent import CONTEXT_SCOPE, STANDALONE_SCOPE
from echo_eval.judge.dialogue_quality import default_config, score_batch, write_atomic
from echo_eval.judge.dialogue_table import METRICS, SEGMENT_SCORE

MODES = ("offline", "missing", "full")


def checked(path):
    """Also reject junctions and links in intermediate directories."""
    if path.is_symlink() or path.resolve() != path.absolute():
        raise ValueError("复算路径不能经过链接")
    return path


class Questions:
    """Look up clean questions by case/turn in this job's dataset snapshot only."""

    def __init__(self, package):
        self.questions = {}
        self.files = {}
        self.package = package
        if package is None:
            return
        with ZipFile(package) as archive:
            entries = archive.infolist()
            if len(entries) > 5000 or sum(e.file_size for e in entries) > MAX_BYTES:
                raise ValueError("用例包超过限制")
            for entry in entries:
                name = Path(entry.filename).name.casefold()
                if name.endswith(".wav"):
                    if name in self.files:
                        raise ValueError("用例包内存在重复的音频文件名")
                    self.files[name] = entry
            for case in archive_cases(archive):
                for row in case.rounds:
                    self.questions[case.case_id, row.turn] = row

    def restore(self, meta, dest):
        row = self.questions.get((str(meta["case_id"]), meta["turn"]))
        if not row or row.input_text != meta.get("expected_text"):
            return False
        name = (row.metadata.get("audio_path") or "").strip().casefold()
        if name not in self.files:
            return False
        try:
            with ZipFile(self.package) as archive, archive.open(self.files[name]) as source, dest.open("xb") as target:
                shutil.copyfileobj(source, target)
        except (BadZipFile, RuntimeError, EOFError):
            dest.unlink(missing_ok=True)
            return False
        digest = row.metadata.get("audio_sha256")
        if digest and digest.lower() != hashlib.sha256(dest.read_bytes()).hexdigest():
            dest.unlink()
            return False
        return True


def copy_turn(src, dest, meta, questions, counts):
    steps = dest / "steps"
    steps.mkdir(parents=True)
    write_atomic(dest / "voice.json", meta)
    timeline = checked(src / "timeline.json")
    if timeline.is_file():
        shutil.copyfile(timeline, dest / "timeline.json")
    mic = checked(src / "steps" / "microphone.wav")
    if mic.is_file():
        shutil.copyfile(mic, steps / "microphone.wav")
        counts["recordings"] += 1
    question = checked(src / "steps" / "question.wav")
    target = steps / "question.wav"
    mix = meta.get("noise_mix") or {}
    if question.is_file():
        digest = mix.get("mixedSha256")
        if mix and (not isinstance(digest, str) or hashlib.sha256(question.read_bytes()).hexdigest() != digest.lower()):
            counts["invalid_mixes"] += 1
            return
        shutil.copyfile(question, target)
        counts["uploaded_questions"] += 1
    elif not mix and questions.restore(meta, target):
        counts["dataset_questions"] += 1


def stage(attempt, batch):
    manifest = read_json(checked(attempt / "batch" / "summary.json"))
    if not manifest.get("results"):
        raise ValueError("缺少已完成用例清单")
    counts = dict(recordings=0, uploaded_questions=0, dataset_questions=0, invalid_mixes=0)
    package = checked(attempt.parent.parent / "dataset.zip")
    try:
        questions = Questions(package if package.is_file() else None)
    except (BadZipFile, ValueError, RuntimeError, EOFError, csv.Error):
        # A broken optional snapshot must not discard uploaded mixed prompts,
        # microphone recordings, recognition or previously scored rows.
        questions = Questions(None)
        counts["invalid_dataset"] = True
    seen = set()
    played = 0
    for index, item in enumerate(manifest["results"], 1):
        case = str(item["case_id"])
        if not case or case in seen:
            raise ValueError("用例 ID 为空或重复")
        seen.add(case)
        # Never follow the original Agent's run_dir or paths from uploaded JSON.
        root = attempt / "cases" / hashlib.sha256(case.encode()).hexdigest()[:24]
        info = read_json(checked(root / "voice.json"))
        if str(info.get("case_id")) != case or info.get("outcome") == "in_progress":
            raise ValueError("用例身份不一致或采集未结束")
        turns = set()
        for meta in info.get("rounds", [info]):
            turn = meta.get("turn")
            if type(turn) is not int or turn < 1 or turn in turns:
                raise ValueError("轮次无效或重复")
            turns.add(turn)
            src, dest = root, batch / str(index)
            if "rounds" in info:
                src, dest = src / f"turn-{turn}", dest / f"turn-{turn}"
                saved = checked(src / "voice.json")
                if saved.is_file():
                    meta = read_json(saved)
            if (str(meta.get("case_id")) != case or meta.get("turn") != turn
                    or meta.get("outcome") == "in_progress"):
                raise ValueError("轮次身份不一致或采集未结束")
            played += bool(meta.get("question_playback_completed"))
            copy_turn(src, dest, meta, questions, counts)
        if not turns:
            raise ValueError("用例没有轮次")
    if manifest.get("played_rounds", played) != played or played > (manifest.get("planned_rounds") or played):
        raise ValueError("已播放轮数与采集证据不一致")
    write_atomic(batch / "summary.json", dict(played_rounds=played, planned_rounds=manifest.get("planned_rounds")))
    return counts


def prior_reports(attempt):
    root = checked(attempt / "replays")
    if root.is_dir():
        directories = [p for p in root.iterdir() if not p.is_symlink() and p.is_dir()]
        for directory in sorted(directories, key=lambda p: p.stat().st_mtime_ns, reverse=True):
            report = checked(directory / "report")
            try:
                summary = read_json(checked(report / "summary.json"))
            except (OSError, ValueError):
                continue
            if (isinstance(summary, dict) and summary.get("state") == "completed"
                    and isinstance(summary.get("replay"), dict)
                    and (summary.get("replay") or {}).get("mode") in MODES):
                yield report / "turns.csv"
    yield attempt / "batch" / "quality" / "turns.csv"


class ArchivedRows:
    """Reuse explicit scores, including zero, never blanks or partial sessions."""

    def __init__(self, attempt):
        self.reused = 0
        self.tables = []
        for path in prior_reports(attempt):
            rows = {}
            try:
                with checked(path).open(encoding="utf-8-sig", newline="") as stream:
                    for row in csv.DictReader(stream):
                        key = row["用例 ID"], int(row["轮次"])
                        rows[key] = row if key not in rows else None
            except (OSError, ValueError, TypeError, KeyError, csv.Error):
                continue
            self.tables.append(rows)

    @staticmethod
    def match(table, record):
        row = table.get((str(record["case_id"]), record["turn"]))
        digest = (record.get("noise_mix") or {}).get("mixedSha256") or ""
        if (row and row.get("参考问句") == record["question"]
                and row.get("已归属回复原文") == record["reply"]
                and (row.get("混音SHA256") or "") == digest):
            return row
        return None

    def result(self, row, field):
        try:
            score = float(row.get(METRICS[field]))
        except (TypeError, ValueError):
            return None
        if not (0 <= score <= 100 if field == 2 else 1 <= score <= 5):
            return None
        self.reused += 1
        result = dict(status="scored", score=score, reused_from_report=True, reason="沿用本次采集的已有报告")
        if field == 4 and row.get("播报切分"):
            result["end_basis"] = row["播报切分"]
            if "仅音频" in result["end_basis"]:
                result["caption_source"] = "audio_only"
        return result

    def for_turn(self, record):
        found = {}
        evidence = record.get("text_evidence") or {}
        scope = STANDALONE_SCOPE if evidence.get("standalone") else CONTEXT_SCOPE
        if record["played"]:
            for table in self.tables:
                row = self.match(table, record)
                if row:
                    for kind, field in (("text", 2), ("mos", 4)):
                        # Legacy reports only evaluated with context. Do not
                        # count or reuse them for a new three-dimension score.
                        if kind == "text" and (not evidence.get("eligible", True)
                                or row.get("文本评估范围", CONTEXT_SCOPE) != scope):
                            continue
                        if kind not in found and (result := self.result(row, field)):
                            found[kind] = result
        return found

    def for_segment(self, record, info):
        """Require an independently verified cut of this exact audio before reuse."""
        for table in self.tables:
            row = self.match(table, record)
            if (not row or row.get("片段可评") != "是" or row.get("片段状态") != "scored"
                    or row.get("片段SHA256") != info["clip_sha256"]
                    or row.get("片段起点(ms)") != str(info["start_ms"])
                    or row.get("片段终点(ms)") != str(info["end_ms"])):
                continue
            try:
                score = float(row.get(SEGMENT_SCORE))
            except (TypeError, ValueError):
                continue
            if 1 <= score <= 5:
                self.reused += 1
                return dict(status="scored", score=score, reused_from_report=True, reason="沿用同一录音片段的已有评分")
        return None

    def for_session(self, records):
        for table in self.tables:
            rows = [self.match(table, record) for record in records]
            if all(rows) and (result := self.result(rows[0], 3)):
                return result
        return None


def replay(attempt, output, mode):
    if mode not in MODES:
        raise ValueError("无效的复算方式")
    attempt = checked(attempt).absolute()
    output = checked(output).absolute()
    if (attempt.parent.name != "attempts" or not attempt.name.isdecimal()
            or not attempt.is_dir() or not output.parent.is_dir()):
        raise ValueError("请使用已存在的采集批次和输出父目录")
    if output.is_relative_to(attempt.parent.parent) and not (
            output.parent.parent == attempt / "replays" and output.name == "report"):
        raise ValueError("复算不得写入原始任务目录，需使用独立的复算目录")
    if output.exists():
        raise ValueError("复算目录已存在，请另选新目录")
    archive = None if mode == "full" else ArchivedRows(attempt)
    with TemporaryDirectory(dir=output.parent, prefix="evidence-") as tmp:
        batch = Path(tmp)
        counts = stage(attempt, batch)
        output.mkdir(mode=0o700)
        summary = score_batch(batch, output, default_config(),
                              os.environ.get("ECHO_EVAL_AUDIO_PROFILE", "voxtest-mos"),
                              os.environ.get("ECHO_EVAL_TEXT_PROFILE", "vl_eval"),
                              archived_rows=archive, replay_mode=mode)
        errors = sum(count for kind in ("text", "mos", "e2e_mos", "segment_mos")
                     for status, count in summary[kind + "_status"].items()
                     if status not in ("skipped", "scored"))
        summary["replay"] = dict(mode=mode, reused=archive.reused if archive else 0,
                                 model_errors=errors, **counts)
        write_atomic(output / "summary.json", summary)
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("attempt", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--mode", choices=MODES, default="offline")
    args = parser.parse_args(argv)
    try:
        summary = replay(args.attempt, args.output, args.mode)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, BadZipFile) as exc:
        print(f"复算失败（{type(exc).__name__}），请核对采集清单、证据和输出目录", file=sys.stderr)
        return 2
    print(json.dumps(summary["replay"], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
