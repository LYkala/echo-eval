"""VoxTest-compatible per-utterance noise selection for the S50 portable Agent."""
from __future__ import annotations

import hashlib
import json
import math
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

from echo_eval.cases.voice_assets import audio_file

PREFIX = {"zh": "", "en": "en-", "ar-eg": "ar-eg-"}
ENVIRONMENT = {"kitchen-sink": "厨房水槽流水", "vacuum-cleaner": "吸尘器"}


@lru_cache(maxsize=1)
def catalog():
    return json.loads(Path(__file__).with_name("noise_assets.json").read_text(encoding="utf-8"))


def parse_plan(value):
    if isinstance(value, str):
        value = json.loads(value)
    if not isinstance(value, dict) or set(value) != {"kind", "language", "snrDb", "numbers"}:
        raise ValueError("混噪参数不完整")
    kind, lang, snr, numbers = (value[k] for k in ("kind", "language", "snrDb", "numbers"))
    if type(snr) not in (float, int) or not -20 <= snr <= 40 or not math.isfinite(snr):
        raise ValueError("信噪比应为 -20 至 40 dB")
    if not isinstance(numbers, list) or not all(type(n) is int and 1 <= n <= 10 for n in numbers) or len(set(numbers)) != len(numbers):
        raise ValueError("人声素材编号应为不重复的 01 至 10")
    if not isinstance(kind, str) or not isinstance(lang, str):
        raise ValueError("请选择有效的噪声类型")
    if kind in ENVIRONMENT:
        if lang != "" or numbers:
            raise ValueError("环境音不使用人声选项")
    elif kind not in ("same", "opposite") or lang not in PREFIX:
        raise ValueError("请选择人声关系和干扰语种")
    return dict(value, numbers=sorted(numbers))


def gender(meta):
    for key in ("性别", "gender", "speaker_id", "reference_voice"):
        value = str(meta.get(key) or "").strip().casefold()
        if value in ("女", "女性", "female", "f"):
            return "female"
        if value in ("男", "男性", "male", "m"):
            return "male"
        if key in ("speaker_id", "reference_voice"):
            if "女" in value or "female" in value:
                return "female"
            if "男" in value or "male" in value:
                return "male"
    # The original 247-turn English ZIP has opaque speaker IDs. Only match
    # exact, verified recordings, never infer from an arbitrary speaker number.
    return catalog()["genderByAudio"].get(str(meta.get("audio_sha256", "")).lower())


def allocate(cases, plan):
    """Assign before applying case selection so single-case retries are stable."""
    plan = parse_plan(plan)
    groups = defaultdict(list)
    kind = plan["kind"]
    for case in cases:
        for row in case.rounds:
            target = None
            if kind not in ENVIRONMENT:
                target = gender(row.metadata)
                if not target:
                    raise ValueError(f"第 {row.source_row} 行缺少说话人性别，请补充 gender 或选择环境音")
            groups[target].append(row)
    result = {}
    for target, rows in groups.items():
        if target:
            sex = target if kind == "same" else ("male" if target == "female" else "female")
            base = PREFIX[plan["language"]] + sex + "-speech"
            # VoxTest orders by the material ID, with the unnumbered 01 first.
            numbers = plan["numbers"] or range(1, 6 if len(groups) == 2 else 11)
            pool = [base if n == 1 else f"{base}-{n:02d}" for n in numbers]
        else:
            pool = [kind]
        for i, row in enumerate(sorted(rows, key=lambda r: r.source_row)):
            result[row.source_row] = pool[i % len(pool)]
    return result


def file_hash(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def fetch_assets(client, job, dataset, folder, plan):
    from echo_eval.cases.dialogue_cases import load_dialogue_cases
    assignment = allocate(load_dialogue_cases(dataset), plan)
    for key in sorted(set(assignment.values())):
        digest = catalog()["assets"][key]["sha256"]
        path = folder / (digest + ".wav")
        if not path.is_file() or file_hash(path) != digest:
            client.download(job, "dialogue-noise", path, key)
            if file_hash(path) != digest:
                raise ValueError(f"噪声素材 {key} 校验失败，已取消混噪任务")


def prepare_questions(cases, assignment, plan, audio_dir, cache, output):
    """Render once before any wake so capture and acoustic matching use identical PCM."""
    from echo_eval.runner.noise_mix import mix, read_pcm
    output.mkdir(parents=True, exist_ok=True)
    assets = catalog()["assets"]
    noises = {}
    for case in cases:
        for row in case.rounds:
            key = assignment[row.source_row]
            asset = assets[key]
            if key not in noises:
                noise = cache / (asset["sha256"] + ".wav")
                if file_hash(noise) != asset["sha256"]:
                    raise ValueError(f"噪声素材 {key} 校验失败")
                noises[key] = read_pcm(noise, noise=True)[0]
            source = audio_file(row, audio_dir)
            digest = file_hash(source)
            expected = row.metadata.get("audio_sha256")
            if expected and str(expected).lower() != digest:
                raise ValueError(f"第 {row.source_row} 行问句校验失败")
            path = output / f"input-{row.source_row}.wav"
            try:
                info = mix(source, path, noises[key], row.metadata, plan["snrDb"])
            except ValueError as exc:
                raise ValueError(f"第 {row.source_row} 行混噪失败，{exc}") from exc
            info.update(plan, assetId=key, assetName=asset["name"], assetSha256=asset["sha256"],
                        cleanSha256=digest, mixedSha256=file_hash(path), noiseStartMs=0)
            row.metadata["audio_path"] = path.name
            # Keep generated evidence separate from arbitrary user-provided CSV columns.
            row.noise_mix = info
