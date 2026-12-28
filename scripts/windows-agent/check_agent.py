"""No cloud calls or ADB commands. Test the packaged Agent imports and clock logic."""
import hashlib
from pathlib import Path
import sys
import shutil
import os

root = Path(__file__).resolve().parent
sys.path.insert(0, str(root / "src"))
os.environ["ECHO_EVAL_AGENT_RUNTIME_ROOT"] = str(root)

def verify():
    print("S50 Agent  |  @VERSION@  |  离线自检")
    if sys.platform != 'win32' or sys.maxsize <= 2**32:
        raise RuntimeError("请使用随包提供的 Windows x64 Python 运行 CHECK.cmd")
    fail = []
    manifest = (root / "SHA256SUMS.txt").read_text(encoding="utf-8").splitlines()
    for line in manifest:
        key, rel = line.split("  ", 1)
        file = root / rel
        if not file.is_file() or hashlib.sha256(file.read_bytes()).hexdigest() != key:
            fail.append(rel)
    if fail:
        raise RuntimeError("文件缺失或已修改，请核对解压目录 " + ", ".join(fail[:8]))
    print("文件一致性检查通过，共", len(manifest), "个文件")
    import tkinter
    import yaml, websockets, openpyxl, edge_tts
    from echo_eval import agent_gui, cloud_agent
    from echo_eval.judge import dialogue_qa as qa, dialogue_quality
    from echo_eval.runner import cloud_voice
    from echo_eval.config import REPO_ROOT, load_config
    if REPO_ROOT != root or not Path(qa.__file__).resolve().is_relative_to(root / "src"):
        raise RuntimeError("加载的代码路径与当前目录不一致")
    load_config(root / "configs/device.yaml.example")
    print("依赖与评分入口通过，Python", sys.version.split()[0], "Tcl", tkinter.Tcl().eval("info patchlevel"))
    scope = dict(session_id="s", request_id="r", generation=1, run="run")
    final = dict(scope, event="ASR_FINAL", time="2026-01-01 00:00:01.000 +0000", turn="user", complete=True, text="ok")
    output = dict(scope, event="TTS_FIRST_OUTPUT", time="2026-01-01 00:00:03.000 +0000", request_turn="user", record_seq=3, output_epoch=1)
    link = dict(session_id="s", record_seq=3, source_turn=1, asr_turn="user", output_ms=qa.device_ms(output), output_epoch=1)
    meta = dict(turn=1, asr_turn="user", match_status="matched", attribution={"outputs":[link]})
    for text, expected in [(final, {"final_to_output_ms": 2000}), (dict(final, run="other"), {})]:
        result = {}
        qa.segments(meta, [text, output], result)
        if result != expected:
            raise RuntimeError("设备事件配对检查失败")
    print("时延复算通过，已排除跨运行记录。")
    from echo_eval.runner import dialogue_diagnostics as diag, dialogue_voice as voice
    from echo_eval.judge.dialogue_evidence import asr_score
    header = dict(final, revision="2", utterance=1, text_id=3, text_length=3, record_seq=1)
    header.pop("text")
    part = dict(header, text="你好呀", part=1, parts=1, record_seq=2)
    part.pop("text_length")
    data = [header, part, output]
    sample = dict(wake_event=scope, expected_text="你好吗", speech_offset_ms=4100, question_playback_completed=True,
                  question_event_index=0, question_device_start_ms=qa.device_ms(header)-500)
    result = voice.evidence(data, sample["expected_text"], scope, True)
    score = asr_score(dict(sample, **result), data)
    if (not result["tts_first_output"] or score.get("errors") != 1 or score.get("reference_units") != 3
            or voice.joined_parts([header, dict(part, text="错")]) is not None
            or voice.joined_parts([header]) is not None):
        raise RuntimeError("摘要与识别正文配对检查失败")
    diagnostics = diag.observe(sample, [header, output])
    if (diagnostics["asr_log"] != diag.MISSING or diagnostics["linked_output_delta_ms"] != -1600
            or diag.observe(sample, [header, dict(header, turn="user2")])["user_turns"] != 2):
        raise RuntimeError("缺原文、拆句或提前播报检查失败")
    print("模拟数据检查通过，已验证摘要与正文配对、错字计分、缺原文、疑似拆句及提前播报。")
    from echo_eval.runner import dialogue_barge as barge
    from types import SimpleNamespace
    cfg = barge.parse_plan('{"policy":"second","turns":[],"delayMs":3000,"windowMs":2000}')
    if barge.targets(SimpleNamespace(rounds=[SimpleNamespace(turn=n) for n in (1,2,3)]),cfg)!={2}:
        raise RuntimeError("插话计划模拟自检失败")
    from echo_eval.judge import dialogue_asr_tail
    bounds = [sample["question_device_start_ms"] - 10, sample["question_device_start_ms"] + 10]
    probe = dict(sample, mic_start_device_bounds_ms=bounds, attribution=dict(status="window", asr_turns=["user"]))
    tail = dialogue_asr_tail.measure(probe, data, dict(question_tail_ms=300))
    pending = dialogue_asr_tail.measure(probe, data + [dict(header, revision="3", record_seq=4)], dict(question_tail_ms=300))
    stats = barge.metrics([dict(outcome="passed", overlap=True, stop_ms=180), dict(outcome="skipped")])
    if (tail.get("raw_ms") != 200 or pending["status"] != "缺证据"
            or stats["coverage"] != .5 or stats["latency"]["stop_ms"]["p90"] != 180):
        raise RuntimeError("尾字时延或打断统计检查失败")
    paired = barge.metrics([dict(outcome="uncertain", overlap=True, stop_pair_verified=True,
                                 request_ms=180, flush_ms=12, stop_ms=192)])
    from echo_eval.judge.dialogue_waveform import _peak
    import random
    rng = random.Random(26)
    ref = [rng.randrange(-900, 900) for _ in range(800)]
    lag, score = _peak(ref, [0]*40 + ref + [0]*60, 0, 100)
    if (paired["decided"] or paired["latency"]["stop_ms"]["count"]
            or paired["paired_latency"]["stop_ms"]["mean"] != 192 or lag != 40 or score < .99):
        raise RuntimeError("停播事件配对或波形定位检查失败")
    print("端侧打断和 ASR 尾字时延检查通过，已核对插话计划、覆盖率、缺失终稿、事件配对及波形定位。")
    from echo_eval.runner import dialogue_recovery as recovery
    from types import SimpleNamespace
    played = dict(turn=1, question_playback_completed=True)
    uncertain = dict(turn=2, question_playback_started=True, question_playback_completed=False)
    case = SimpleNamespace(case_id="105", rounds=[SimpleNamespace(turn=n) for n in (1,2,3)])
    segment = dict(outcome="reply_output_logged", rounds=[dict(turn=3, question_playback_completed=True)])
    row = recovery.join_segments(case, [played, uncertain], segment, [dict(next_turn=3)])
    if (row["outcome"] != "session_interrupted" or row["played_rounds"] != 2
            or recovery.unplayed(uncertain) or not recovery.unplayed(dict(question_playback_completed=False))
            or recovery.missing_turns([case], [row]) != {"105":[2]}
            or qa.decide(dict(played, context_reset_at=1), {}, {})[0] != "待确认"):
        raise RuntimeError("断点续播模拟自检失败")
    print("无人值守批跑检查通过，已核对未播清单、禁止重播和跨会话评分隔离。")
    from echo_eval.runner import dialogue_health as health
    live = dict(wake_event=dict(scope, event="WAKE_ACCEPTED", device_pid=10), asr_text="问题",
                question_playback_completed=True, recording_end_reason="no_progress_timeout",
                window_diagnostics=dict(user_turns=1, timing_log_setup="enabled"))
    if (not health.enabled(SimpleNamespace(unattended=True, wake_mode="adb", barge=cfg)) or
            health.signal(live, [final], barge=True) is not None or
            health.signal(live, [final]) != health.STALLED or
            health.signal(live, [final, dict(scope, event="TTS_TEXT")]) != health.CAPTION):
        raise RuntimeError("混合批次恢复及无回复识别检查失败")
    from echo_eval.judge import dialogue_stop
    close = dict(meta, wake_event=live["wake_event"], question_playback_completed=True,
                 question_event_index=0, tts_first_output=True, recording_end_reason="session_finished",
                 idle_at_decision_seconds=8, session_close=dict(ok=True, status="会话已自然结束"))
    stop = dict(scope, device_pid=10, origin="cloud_playback_stop", interrupt_sequence=4)
    events = [dict(final, record_seq=2), output,
              dict(stop, event="INTERRUPT_REQUESTED", record_seq=4, time="2026-01-01 00:00:11.000 +0000"),
              dict(stop, event="INTERRUPT_STOPPED", record_seq=5, time="2026-01-01 00:00:11.018 +0000", confirmed=True),
              dict(event="round_finished", device_pid=10, log_time="01-01 00:00:11.024")]
    if (dialogue_stop.stop_kind(close, events) != "session_end" or
            dialogue_stop.stop_kind(close, events[:-1]) != "interrupted"):
        raise RuntimeError("会话收尾与中途打断的区分失败")
    print("混合批次恢复与自然收尾检查通过，已核对插话保护和中途打断。")
    from array import array
    import wave
    from tempfile import TemporaryDirectory
    from echo_eval.cases import dialogue_noise
    from echo_eval.runner.noise_mix import mix, read_pcm
    with TemporaryDirectory() as folder:
        source, target = Path(folder)/"input.wav", Path(folder)/"mixed.wav"
        with wave.open(str(source), "wb") as audio:
            audio.setparams((1, 2, 24000, 0, "NONE", ""))
            audio.writeframes(array("h", [3000,-3000]*1200).tobytes())
        noise = mix(source, target, array("h", [200,500,-450]), {}, 5)
        pcm, rate = read_pcm(target)
        if (len(dialogue_noise.catalog()["assets"]) != 62 or rate != 24000 or len(pcm) != 2400
                or abs(noise["measuredSnrDb"] - 5) > .01):
            raise RuntimeError("问句混噪检查失败")
    print("问句混噪自检通过，已核对 62 条素材清单、24 kHz 问句时长与合成信噪比。")
    from echo_eval.s50_local.__main__ import check as check_environment
    from echo_eval.s50_local.releases import available
    from echo_eval.s50_local.cloud import pending
    from echo_eval.s50_local.catalog import catalog
    pairs = catalog()
    if all((root / "apks" / data["name"]).is_file() for site in ("CN-B", "EG") for data in pairs[site].values()):
        check_environment(root / "apks", print)
    else:
        print("已核对清单及语言工具，首次领取三语任务时将自动获取配套 APK。")
    if not available():
        raise RuntimeError("请核对三语环境依赖和发布公钥")
    if pending():
        print("检测到上次的环境恢复记录，请连接原机，使用本目录 Agent 恢复。")
    for name in ["adb", "ffmpeg", "ffprobe", "scrcpy"]:
        print(name, shutil.which(name) or "未在 PATH 找到，请核对现场工具路径")
    print("离线自检完成。未连接设备、云端或读写个人配置。")

if __name__ == "__main__":
    verify()
