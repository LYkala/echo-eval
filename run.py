"""Run the S50 voice evaluation from a Windows terminal."""
import argparse
import hashlib
import json
import os
import sys
import tempfile
import wave
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))

from echo_eval.cases.dialogue_cases import load_dialogue_cases
from echo_eval.device.adb import AdbError
from echo_eval.runner.dialogue_voice import load_batch, run


def remaining_ids(batch, dataset):
    summary = json.loads((batch / "summary.json").read_text(encoding="utf-8-sig"))
    remaining = summary["remaining_case_ids"]
    if not summary.get("stop_reason") or not remaining:
        raise ValueError("请指定已停止且有未执行用例的批次目录")
    done = [str(r["case_id"]) for r in summary["results"]]
    planned = done + remaining
    original = load_dialogue_cases(dataset)
    ids = [c.case_id for c in original]
    manifest = batch / "input.json"
    if manifest.exists():
        source = json.loads(manifest.read_text(encoding="utf-8"))
        if (source["csv_sha256"] != hashlib.sha256(dataset.read_bytes()).hexdigest()
                or source["case_ids"] != planned):
            raise ValueError("原批次的数据集或执行清单与当前文件不匹配")
    elif (ids != planned or any(row["name"] != case.rounds[0].input_text
                                for row, case in zip(summary["results"], original))):
        raise ValueError("旧批次缺少输入指纹，其用例顺序或问句与完整数据集不匹配")
    selected = set(planned)
    if (len(selected) != len(planned) or summary["total"] != len(planned)
            or [i for i in ids if i in selected] != planned):
        raise ValueError("原批次的已执行和剩余用例清单无效")
    return ",".join(remaining)


@contextmanager
def device_lock(serial):
    import msvcrt
    key = hashlib.sha256(serial.encode()).hexdigest()
    with (Path(tempfile.gettempdir()) / f"s50-voice-{key}.lock").open("a+b") as handle:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise OSError("同一设备已有命令行采集任务运行") from exc
        yield


def main(argv=None):
    parser = argparse.ArgumentParser(description="S50 主对话语音自动化")
    commands = parser.add_subparsers(dest="command", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--data", dest="excel", type=Path, required=True, help="cases.csv 路径，WAV 与 CSV 同目录")
    common.add_argument("--wake", type=Path, default=ROOT / "assets/wake.wav", help="唤醒 WAV")
    subset = common.add_mutually_exclusive_group()
    subset.add_argument("--case-id", help="原始用例 ID，多个 ID 用逗号分隔")
    subset.add_argument("--resume-from", type=Path, help="仅选择此批次尚未开始的用例")
    commands.add_parser("check", parents=[common], help="离线校验音频和用例")
    live = commands.add_parser("run", parents=[common], help="PC2 实机采集")
    live.add_argument("--serial", required=True, help="S50 的 ADB 地址，如 192.168.1.20:5555")
    live.add_argument("--adb", help="adb.exe 路径，默认从 PATH 查找")
    live.add_argument("--output", type=Path, default=Path("results"))
    live.add_argument("--quality-model-config", type=Path, help="同时开启后台评分，传入模型配置文件")
    live.set_defaults(wake_timeout=10, observe=35, playback_timeout=180, ready_timeout=210,
                      recover_ready_timeout=True)
    from echo_eval.judge.dialogue_quality import add_score_arguments, run_score
    score = commands.add_parser("score", help="根据已有批次的证据离线回评")
    add_score_arguments(score)
    args = parser.parse_args(argv)
    try:
        if args.command == "score":
            if not (args.batch / "summary.json").is_file():
                raise ValueError("评分目录须包含 summary.json")
            return run_score(args)
        args.audio_dir = args.excel.parent
        if args.resume_from:
            args.case_id = remaining_ids(args.resume_from, args.excel)
        with wave.open(str(args.wake), "rb") as f:
            count = f.getnframes()
            if not count or len(f.readframes(count)) != count * f.getsampwidth() * f.getnchannels():
                raise ValueError("唤醒音频为空或不完整")
        if args.command == "check":
            cases = load_batch(args)
            print(f"校验通过：{len(cases)} 个用例，{sum(len(c.rounds) for c in cases)} 轮；首例 ID {cases[0].case_id}")
            return 0
        if os.name != "nt":
            raise ValueError("实机播音和录音需在 Windows PC2 上运行")
        with device_lock(args.serial):
            return run(args)
    except (OSError, ValueError, RuntimeError, KeyError, EOFError, wave.Error, AdbError) as exc:
        print(f"任务失败：{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
