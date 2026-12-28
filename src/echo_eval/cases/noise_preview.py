"""Render the first selected question with the very same allocation and mixer as Windows."""
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from echo_eval.cases.cloud_voice_dataset import archive_cases
from echo_eval.cases import dialogue_noise as noise_plan
from echo_eval.cases.dialogue_noise import allocate, file_hash, parse_plan
from echo_eval.cases.voice_assets import audio_file
from echo_eval.runner.noise_mix import mix, read_pcm


def preview(package, plan, selection, library):
    plan = parse_plan(plan)
    wanted = {s.strip() for s in selection.split(",") if s.strip()}
    with ZipFile(package) as archive, TemporaryDirectory() as tmp:
        cases = archive_cases(archive)
        assignment = allocate(cases, plan)
        if wanted - {c.case_id for c in cases}:
            raise ValueError("请检查用例编号")
        case = next(c for c in cases if not wanted or c.case_id in wanted)
        row = case.rounds[0]
        key = assignment[row.source_row]
        asset = noise_plan.catalog()["assets"][key]
        noise = library / (key + ".wav")
        if not noise.is_file() or noise.is_symlink() or file_hash(noise) != asset["sha256"]:
            raise ValueError("背景音缺失或版本不匹配，请检查服务器噪声库")
        name = audio_file(row, Path(tmp)).name.casefold()
        members = [m for m in archive.infolist() if Path(m.filename).name.casefold() == name]
        if len(members) != 1 or members[0].file_size > 16 * 1024 * 1024:
            raise ValueError("无法读取要试听的问句")
        source = Path(tmp) / "clean.wav"
        source.write_bytes(archive.read(members[0]))
        expected = row.metadata.get("audio_sha256")
        if expected and file_hash(source) != str(expected).lower():
            raise ValueError("问句校验失败")
        output = Path(tmp) / "preview.wav"
        mix(source, output, read_pcm(noise, noise=True)[0], row.metadata, plan["snrDb"])
        return output.read_bytes()


if __name__ == "__main__":
    try:
        root = Path(os.environ.get("S50_NOISE_DIR") or "/opt/VoxTest/voxtest/household_noise")
        data = preview(Path(sys.argv[1]), json.loads(sys.argv[2]), sys.argv[3], root)
        sys.stdout.buffer.write(data)
    except ValueError as exc:
        sys.exit("NOISE: " + str(exc))
