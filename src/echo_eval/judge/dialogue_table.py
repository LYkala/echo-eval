"""Render turn metrics and one MOS per dialogue session."""
import csv
import json
from contextlib import contextmanager
from html import escape
from pathlib import Path
from tempfile import NamedTemporaryFile

from echo_eval.file_access import retry_windows_file_access
from echo_eval.judge import dialogue_asr_tail, dialogue_health, dialogue_qa, dialogue_mos_result as speech_mos
from echo_eval.judge import dialogue_supplementary as supplement
from echo_eval.judge import dialogue_reply_audio
from echo_eval.judge.dialogue_evidence import units
from echo_eval.judge.dialogue_independent import CONTEXT_SCOPE, RECORDING_LABELS, STANDALONE_SCOPE
from echo_eval.judge.dialogue_wer import edit_distance


METRICS = ("ASR 字符准确率", "端到端首音时延（ms）", "文本回复质量（百分制）",
           "端到端 MOS（每场一次，5 分制）", "TTS 播报 MOS（5 分制）", "ASR 首字时延（ms）")
HEADERS = ("用例 ID", "轮次", *METRICS, "ASR 评分原文", "备注")
SEGMENT_SCORE = "片段 MOS（5 分制）"
HEALTH_COLUMNS = ("纯录音导入", "音频文件完整", "有单轮指标", "平台排查项", "排查建议")
SEGMENT_COLUMNS = (SEGMENT_SCORE, "片段可评", "片段起点(ms)", "片段终点(ms)", "片段切分",
                   "片段SHA256", "片段状态", "片段说明", "片段会话重建")
SDK_INTERVALS = {"sdk_asr_ms": "上行首包到识别首字", "sdk_output_ms": "首次终稿到首个播放输出"}


WAVE_COLUMNS = {"asr_first_ms": "ASR 首字", "asr_tail_ms": "ASR 尾字", "tail_to_output_ms": "尾音至首播",
                "first_audio_ms": "录音首音", "output_to_audio_ms": "首播至首音", "tail_to_final_ms": "尾音至末次终稿"}


def character_counts(record):
    asr = record["asr"]
    if asr["status"] != "scored":
        return 0, 0
    if asr["metric"] == "CER":
        return asr["errors"], asr["reference_units"]
    # The original English / Arabic scorer compares words. Use its normalized
    # transcript, then compare characters for this cross-language display.
    lang = asr["language"]
    reference = "".join(units(record["question"], lang))
    hypothesis = "".join(units(asr["text"], lang))
    return edit_distance(reference, hypothesis), len(reference)


def note_for(record):
    asr, mos, text, timing = (record[name] for name in ("asr", "mos", "text", "timing"))
    notes = []
    if timing.get("status") == "error":
        notes.append(timing["reason"])
    if timing.get("acoustic_reason"):
        notes.append("录音复核：" + timing["acoustic_reason"])
    for metric, label in (("text", "文本"), ("mos", "播报 MOS"), ("segment_mos", "片段 MOS"), ("e2e_mos", "整场 MOS")):
        item = record.get(metric, {})
        if item.get("reused_from_report"):
            notes.append(label + " 沿用历史评分")
        if item.get("retry_reasons") and not (metric == "mos" and item.get("mos_retry")):
            notes.append(label + (" 重试成功" if item.get("status") == "scored" else " 重试未出分"))
    for key, label in SDK_INTERVALS.items():
        if timing.get(key) is not None:
            notes.append(f"端侧日志 {label} {timing[key]} ms")
    if asr.get("status")=="scored":
        notes.append("ASR 推定归属" if asr.get("ownership") else "ASR 正文终稿")
    if mix := record.get("noise_mix"):
        notes.append(f"问句混噪 {mix.get('assetName','未知')}，合成信噪比 {mix.get('measuredSnrDb','—')} dB，增益 {mix.get('gainDb','—')} dB")
    if record.get("reply_anomaly"):
        notes.append("回复异常 · " + record["reply_anomaly"])
    if record.get("reply_basis"):
        notes.append("回复依据 " + record["reply_basis"])
    evidence = record.get("text_evidence") or {}
    if evidence.get("eligible"):
        if evidence.get("standalone"):
            notes.append("会话重建，文本仅评当前轮，排除跨轮连贯性")
        if evidence.get("without_output"):
            notes.append("只评字幕内容，无本轮首播证据")
    if timing.get("recording_status") in RECORDING_LABELS:
        notes.append(RECORDING_LABELS[timing["recording_status"]] +
                     (f'（观察 {timing["observed_ms"]} ms）' if timing.get("observed_ms") is not None else ""))
    if timing.get("clock_offset_ms"):
        notes.append(f'设备时钟已校准（估算偏移 {timing["clock_offset_ms"]:+d} ms）')
    if timing.get("question_suffix_ms"):
        notes.append(f'首音搜索排除问句标注后余音 {timing["question_suffix_ms"]} ms，计时起点不变')
    if timing.get("local_drain_quiet_ms"):
        notes.append(f'本轮播放器已排空，录音尾部静音 {timing["local_drain_quiet_ms"]} ms，推定本地播完')
    if timing.get("pre_output_stop_ms"):
        notes.append(f'同会话最近一次停播确认早于本轮首播 {timing["pre_output_stop_ms"]} ms，不计为本轮打断')
    if timing.get("player_drain_quiet_ms"):
        notes.append(f'本轮首播与播放器已关联，播放器已排空，录音尾部静音 {timing["player_drain_quiet_ms"]} ms，'
                     '推定播完，播放器与字幕标识未匹配，未计入成功')
    if timing.get("audio_source"):
        notes.append("首音依据 " + timing["audio_source"])
    if mos.get("end_basis"):
        notes.append("播报切分 " + mos["end_basis"])
    if asr.get("note") or asr.get("reason"):
        notes.append(asr.get("note") or asr["reason"])
    if needs_cer_review(asr):
        notes.append("CER 超过 100%，保留实测值，见 ASR待复核.csv")
    retry = speech_mos.MESSAGES.get(mos.get("mos_retry"))
    if retry:
        outcome = "已补试并取得评分" if mos.get("status") == "scored" else "补试后仍无评分"
        if mos.get("mos_retry") == "null_score":
            retry += "，录音检测到持续声音"
        notes.append(f"播报 MOS 首次返回异常（{retry}），{outcome}")
    if mos.get("status") == "unsupported_audio":
        notes.append("MOS 待补评（模型不支持音频）")
    elif mos.get("status") != "scored":
        notes.append("MOS " + {
            "configuration_error": "缺模型配置", "error": speech_mos.MESSAGES.get(mos.get("error_code"), "评分失败"),
        }.get(mos.get("status"), mos.get("reason") or "待评"))
    if text.get("status") != "scored":
        if mos.get("status") == "skipped" and "字幕" in (mos.get("reason") or "") and "完整回复" in (text.get("reason") or ""):
            notes[-1] = "MOS、文本缺本轮最终回复"
        else:
            reason = {"configuration_error":"缺模型配置", "error":"评分失败"}.get(text.get("status"))
            notes.append("文本 " + (reason or text.get("reason") or "待评"))
    review = timing.get("waveform_review") or {}
    checks = [f"{label} {review[key]} ms" for key,label in WAVE_COLUMNS.items() if review.get(key) is not None]
    if checks:
        notes.append("波形候选（未计分） " + "、".join(checks))
    if timing.get("asr_event") == "ASR_FINAL":
        notes.append("ASR 首文本取最早可见终稿")
    if timing.get("asr_high_pass"):
        notes.append("ASR 首文本使用 80 Hz 高通复核的问句起点")
    pickup_failed = (asr.get("note") or "").startswith("拾音失败")
    if timing.get("first_audio_ms") is None and not timing.get("acoustic_reason") and not pickup_failed and "first_audio_ms" not in review:
        notes.append("首音缺有效配对")
    if timing.get("asr_first_ms") is None and not pickup_failed and "asr_first_ms" not in review:
        notes.append("首文本缺事件或校时")
    session = record.get("e2e_mos")
    if session and session.get("status") != "scored":
        notes.append("端到端 MOS " + (session.get("reason") or "待评"))
    elif session and session.get("early_end"):
        notes.append(f"会话提前结束，实际 {session['actual_rounds']}/{session['planned_rounds']} 轮，{session['stop_reason']}")
    segment = record.get("segment_mos", {})
    if segment.get("eligible"):
        score = segment.get("score", "待评" if segment["status"] in ("skipped", "pending") else "未出分")
        scope = "重建后" if segment.get("context_reset") else ""
        notes.append(f'{scope}片段 MOS {score}（{segment["start_ms"]}–{segment["end_ms"]} ms）')
    elif segment and mos.get("status") == "skipped" and not mos.get("end_basis"):
        notes.append("片段未切出 · " + segment["reason"])
    return "；".join(notes)


def cells(record, counts):
    timing = record["timing"]
    errors, size = counts
    return [record["case_id"], record["turn"], f"{1-errors/size:.2%}" if size else None,
            timing.get("first_audio_ms"), record["text"].get("score"), record.get("e2e_mos", {}).get("score"),
            record["mos"].get("score"), timing.get("asr_first_ms"), record["asr"].get("text"), note_for(record)]


def needs_cer_review(asr):
    return asr.get("metric") == "CER" and (asr.get("error_rate") or 0) > 1


@contextmanager
def open_report(target: Path, *, encoding="utf-8", newline=None, binary=False):
    """Close the completed report before retrying only its atomic replacement."""
    tmp = NamedTemporaryFile("wb" if binary else "w", dir=target.parent, delete=False,
                            encoding=None if binary else encoding, newline=None if binary else newline)
    source = Path(tmp.name)
    try:
        with tmp:
            yield tmp
        retry_windows_file_access(lambda: source.replace(target))
    finally:
        source.unlink(missing_ok=True)


def write_asr_review(out, records):
    with open_report(out / "ASR待复核.csv", encoding="utf-8-sig", newline="") as tmp:
        writer = csv.writer(tmp)
        writer.writerow(["用例ID","轮次","参考问句","采集原ASR原文","ASR评分原文","参与统计","中文CER","原因","设备记录序号"])
        for record in records:
            asr = record["asr"]
            ownership = asr.get("ownership", {})
            held = ownership.get("status") == "review"
            if held or needs_cer_review(asr):
                writer.writerow([record["case_id"], record["turn"], record.get("question"), ownership.get("original_text", asr.get("text")),
                                 asr.get("text"), "否" if held else "是", asr.get("error_rate"),
                                 ownership["basis"] if held else "CER 超过 100%，核对插入字符和录音",
                                 ownership.get("evidence", {}).get("record_seq")])


def health_cells(record):
    health = record.get("platform_health")
    if not health:
        return [""] * len(HEALTH_COLUMNS)
    issues = health["issues"]
    labels = "、".join(dialogue_health.LABELS[k] for k in issues)
    notes = " · ".join(dialogue_health.NOTES[code] for reasons in issues.values() for code in reasons)
    return [*("是" if health[key] else "否" for key in ("audio_only", "captured", "measured")), labels, notes]


def write_table(out, records, summary):
    write_asr_review(out, records)
    qa = summary.get("qa")
    execution = summary.get("execution")
    interaction = summary.get("interaction")
    verdicts = bool(execution and interaction)
    asr_tail = summary.get("asr_tail")
    counts = [character_counts(record) for record in records]
    rows = [cells(record, pair) for record, pair in zip(records, counts)]
    wave_fields = WAVE_COLUMNS if summary.get("waveform_candidates") else {}
    noise_fields = {}
    if any(r.get("noise_mix") for r in records):
        noise_fields = {"assetName": "干扰素材", "assetId": "干扰素材编号", "snrDb": "目标信噪比(dB)",
                        "measuredSnrDb": "合成信噪比(dB)", "gainDb": "整体增益(dB)",
                        "region": "信噪比计量区间", "mixedSha256": "混音SHA256"}
    barge_fields = {}
    barge_details = {}
    if any(r.get("barge") for r in records):
        barge_fields = {"outcome": "端侧打断结果", "reason": "打断判定依据", "actual_delay_ms": "首播至插话放音(ms)",
                        "request_ms": "开口至停播请求(ms)", "stop_ms": "开口至端侧确认(ms)", "flush_ms": "请求至清队列(ms)",
                        "recognized": "插话已识别", "asr_match": "插话识别一致", "replied": "打断后已接话"}
        # Keep all pre-existing columns at their original positions, including the verdicts.
        barge_details = {"overlap": "已确认插话重叠", "onset_delay_ms": "首播至插话开口(ms)",
                         "clock_error_ms": "插话时钟误差上限(ms)", "acoustic_stop_ms": "插话开口至录音停声候选(ms)",
                         "acoustic_note": "停声复核说明", "stop_pair_verified": "已核对停播事件对",
                         "request_seq": "请求记录号", "ack_seq": "确认记录号",
                         "onset_candidate_ms": "首播至插话开口候选(ms)"}
    independent = summary.get("independent")
    segments = summary.get("segment_mos")
    health = summary.get("platform_health")
    extra_stats = summary.get("supplementary")
    audio_summary = summary.get("reply_audio")
    environment = summary.get("environment")

    def diagnostic(record, name):
        value = record.get(name)
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False) if value else ""
    extra_headers = ("文本可评", "文本评估范围", "文本跳过原因", "录音观察结果", "录音观察时长(ms)",
                     "录音判定依据", "独立切片就绪") if independent else ()
    with open_report(out / "turns.csv", encoding="utf-8-sig", newline="") as tmp:
        writer = csv.writer(tmp)
        writer.writerow([*HEADERS, "参考问句", "已归属回复原文", "ASR 中间文本（未评分）", "ASR 归属", "回复归属", "首音定位", "播报切分",
                         *(dialogue_qa.COLUMNS if qa else ()),
                         *(f"端侧日志 {label}（ms）" for label in SDK_INTERVALS.values()), *barge_fields.values(),
                         *(dialogue_qa.VERDICT_COLUMNS if verdicts else ()),
                         *(dialogue_asr_tail.COLUMNS if asr_tail else ()), *barge_details.values(),
                         *(f"波形候选 {name}(ms)" for name in wave_fields.values()), *noise_fields.values(), *extra_headers,
                         *(SEGMENT_COLUMNS if segments else ()), *(HEALTH_COLUMNS if health else ()),
                         *(supplement.COLUMNS if extra_stats else ()),
                         *(dialogue_reply_audio.COLUMNS if audio_summary else ()),
                         *(("回复录音证据 JSON",) if audio_summary else ()),
                         *(("现场环境诊断 JSON",) if environment else ())])
        for row, record, pair in zip(rows, records, counts):
            asr = record["asr"]
            evidence = record.get("text_evidence") or {}
            timing = record["timing"]
            if segments:
                s = record.get("segment_mos") or {}
                detail = {"configuration_error": "缺模型配置", "unsupported_audio": "模型不支持音频输入"}.get(
                    s.get("status"), s.get("reason") if s.get("status") != "scored" else None)
                extra_segment = (s.get("score"), ("是" if s.get("eligible") else "否") if s else "",
                                 s.get("start_ms"), s.get("end_ms"), s.get("end_basis"), s.get("clip_sha256"),
                                 s.get("status"), detail, "是" if s.get("context_reset") else "否" if s.get("eligible") else "")
            scope = STANDALONE_SCOPE if evidence.get("standalone") else CONTEXT_SCOPE
            extra = (("是" if evidence.get("eligible") else "否") if evidence else "",
                     scope if evidence.get("eligible") else "", evidence.get("reason"),
                     RECORDING_LABELS.get(timing.get("recording_status")), timing.get("observed_ms"),
                     timing.get("recording_reason"), "是" if timing.get("acoustic_clip_ready") else "否") if independent else ()
            basis = ("推定·"+asr["ownership"]["basis"] if asr.get("ownership") else "本轮正文终稿") if asr["status"]=="scored" else ""
            question = record.get("question")
            if question and summary.get("report_mode") in ("offline", "paired") and question.lstrip().startswith(("=", "+", "-", "@")):
                question = "'" + question
            writer.writerow([*row, question, record.get("reply"), asr.get("interim_text"), basis,
                             record.get("reply_basis"),record["timing"].get("audio_source"),record["mos"].get("end_basis"),
                             *(dialogue_qa.csv_cells(record,pair) if qa else ()),
                             *(record["timing"].get(key) for key in SDK_INTERVALS),
                             *(record.get("barge", {}).get(key) for key in barge_fields),
                             *(record["verdict"][k] for k in ("execution", "execution_reason", "interaction", "interaction_reason")
                               if verdicts),
                             *(dialogue_asr_tail.cells(record) if asr_tail else ()),
                             *(record.get("barge", {}).get(key) for key in barge_details),
                             *((record["timing"].get("waveform_review") or {}).get(key) for key in wave_fields),
                             *(record.get("noise_mix", {}).get(k) for k in noise_fields), *extra,
                             *(extra_segment if segments else ()), *(health_cells(record) if health else ()),
                             *(supplement.cells(record) if extra_stats else ()),
                             *(dialogue_reply_audio.cells(record) if audio_summary else ()),
                             *((diagnostic(record,"reply_audio"),) if audio_summary else ()),
                             *((diagnostic(record,"environment"),) if environment else ())])

    def html_row(values, tag="td", row_id=None):
        anchor = f' id="{escape(row_id, quote=True)}"' if row_id else ""
        return f"<tr{anchor}>"+"".join(f"<{tag}>{escape(str(v)) if v not in (None, '') else '—'}</{tag}>" for v in values)+"</tr>"

    def average(name, digits=2):
        value = summary[name+"_mean"]
        n = summary[name+"_count"] if name in ("first_audio_ms","asr_first_ms") else summary[name+"_status"].get("scored", 0)
        unit = "场" if name == "e2e_mos" else "轮"
        return (f"{value:.{digits}f}" if value is not None else "—") + f"（{n} {unit}）"

    reference_chars = sum(size for _, size in counts)
    accuracy = f"{1-sum(n for n, _ in counts)/reference_chars:.2%}" if reference_chars else "—"
    values = [f"{accuracy}（{sum(size > 0 for _, size in counts)} 轮）", average("first_audio_ms",1),
              average("text"), average("e2e_mos"), average("mos"), average("asr_first_ms",1)]
    footer = html_row(["批次汇总", f'{len(rows)}/{summary["planned_rounds"]}', *values, "",
                       f'终稿代理 {summary["asr_final_proxy_count"]} 轮，未计入首字均值' if qa else f'ASR 首字时延含 {summary["asr_final_proxy_count"]} 轮取最早可见终稿'])
    for suffix in ("p50", "p90"):
        first_audio = summary.get("first_audio_ms_" + suffix)
        asr_first = summary.get("asr_first_ms_" + suffix)
        footer += html_row(["时延 " + suffix.upper(), "", "",
                            f"{first_audio:.1f}" if first_audio is not None else None, "", "", "",
                            f"{asr_first:.1f}" if asr_first is not None else None, "", ""])
    diagnostics = []
    for key, label in SDK_INTERVALS.items():
        samples = [r["timing"][key] for r in records if r["timing"].get(key) is not None]
        if samples:
            diagnostics.append(f"{label}平均 {sum(samples)/len(samples):.1f} ms（{len(samples)} 轮）")
    sdk = ("<p>端侧日志校验通过的样本中，" + "，".join(diagnostics)
           + "。首次终稿可能早于后续修订，播放输出时间也可能早于实际可听首音。</p>") if diagnostics else ""
    recording = summary.get("recording")
    if independent and independent["played"]:
        text, audio = independent["text"], independent["recording"]
        sdk += (f'<p>文本可评 {text["eligible"]} 轮，已有评分 {text["scored"]} 轮。可评样本中有 '
                f'{text["standalone"]} 轮按重建后单轮评估，{text["without_output"]} 轮缺少本轮首播证据。'
                '字幕得分不代表实际播报或问答成功。</p>'
                f'<p>录音中检出语音候选 {audio["speech"]} 轮，观察窗内未检出持续回复音 {audio["no_speech"]} 轮，'
                f'证据不确定 {audio["uncertain"]} 轮，不可用 {audio["unavailable"]} 轮。'
                '录音观察结果不能单独证明设备状态。</p>')
    if recording and recording["played"]:
        reasons = "，".join(f"{escape(str(reason))} {n} 轮" for reason, n in
                            sorted(recording["missing"].items(), key=lambda pair: -pair[1])[:3])
        sdk += (f'<p>首音可测 {recording["measured"]}/{recording["played"]} 已播放轮。本次切分播报音频 '
                f'{recording["isolated"]} 轮，沿用播报 MOS {recording["reused_mos"]} 轮。'
                '切分成功不代表已获得模型评分。' + (f'首音缺失的主要原因有{reasons}。' if reasons else '') + '</p>')
    if qa:
        for row, record in zip(rows, records):
            row[9] = "；".join(filter(None,(record["qa"]["status"],record["qa"]["reason"],row[9])))
        ratio = f'{qa["success"]/qa["planned"]:.2%}' if qa["planned"] else "—"
        acc = f'{qa["asr_success_accuracy"]:.2%}' if qa["asr_success_count"] else "—"
        sdk = (f'<p>问答成功率 {ratio}（{qa["success"]}/{qa["planned"]} 轮） · 问答成功轮 ASR {acc}。'
               '各指标单独统计有效样本，失败和待确认轮保留已有测量值。设备首播与录音首音分开统计。</p>') + sdk
    if verdicts:
        completed, planned = execution["completed"], summary["planned_rounds"]
        ordinary = completed - interaction["planned_interruptions"]
        estimated = sum("player_drain_quiet_ms" in r["timing"] for r in records)
        rate = f'{completed/planned:.2%}' if planned else "—"
        success = f'{interaction["success"]/ordinary:.2%}' if ordinary else "—"
        sdk = (f'<p>执行完成率 {rate}（{completed}/{planned} 计划轮）。'
               f'设备交互成功率 {success}（{interaction["success"]}/{ordinary} 已完成普通轮，'
               f'含待确认 {interaction["pending"]} 轮，排除计划打断 {interaction["planned_interruptions"]} 轮）。'
               '交互成功需有识别、关联回复、可听首音和播完证据。识别准确率单独计分。</p>') + sdk
        if estimated:
            sdk += f"<p>有 {estimated} 轮根据播放器排空和录音尾部静音推定播完，播放器与字幕标识未匹配，保留为待确认。</p>"
        for row, record in zip(rows, records):
            v = record["verdict"]
            row[9] = " · ".join(filter(None, ("执行" + v["execution"], v["execution_reason"],
                                               "设备交互" + v["interaction"], v["interaction_reason"], "问答" + row[9])))
    if asr_tail:
        def delay(key):
            return f"{asr_tail[key]:.1f}" if asr_tail[key] is not None else "—"
        sdk += (f'<p>ASR 尾字时延（ms） · 平均 {delay("mean")} · P50 {delay("p50")} · P90 {delay("p90")}。'
                f'有效 {asr_tail["count"]} 轮，提前终稿 {asr_tail["early"]} 轮，时钟边界 {asr_tail["boundary"]} 轮，'
                f'缺证据 {asr_tail["missing"]} 轮。按问句尾音至本轮最新终稿统计，不要求设备回复。</p>')
        for row, r in zip(rows, records):
            tail = r["asr_tail"]
            raw = f' {tail["raw_ms"]} ms' if "raw_ms" in tail else ""
            row[9] = f'ASR 尾字{raw}（{tail["status"]}） · ' + row[9]
    if wave_fields:
        counts = summary["waveform_candidates"]
        sdk += "<p>补充波形候选（仅复核，不计入正式均值） · " + " · ".join(
            f"{wave_fields[k]} {count} 轮" for k, count in counts.items()) + "</p>"
    if barge_fields:
        attempts = [r["barge"] for r in records if r.get("barge")]
        passed = sum(a["outcome"] == "passed" for a in attempts)
        decided = passed + sum(a["outcome"] == "failed" for a in attempts)
        rate = f"{passed/decided:.2%}" if decided else "—"
        from echo_eval.runner.dialogue_barge import metrics
        detail = metrics(attempts)
        overlap = detail["overlap"]
        sdk += (f'<p>端侧停播确认率 {rate}（{passed}/{decided} 次可判定插话）。'
                f'确认重叠 {overlap} 次，其中识别到非空正文 {detail["recognized"]} 次，关联到新回复首播 {detail["replied"]} 次。'
                '录音停声候选仅供复核，实际停声需回听录音。</p>')
        for key, label in (("request_ms", "开口至停播请求"), ("flush_ms", "请求至清队列"),
                           ("stop_ms", "开口至端侧确认"), ("acoustic_stop_ms", "开口至录音停声候选")):
            s = detail["latency"][key]
            if s["count"]:
                sdk += (f'<p>{label}（ms） · 确认成功样本 {s["count"]} 次 · 平均 {s["mean"]:.1f} · '
                        f'P50 {s["p50"]:.1f} · P90 {s["p90"]:.1f}</p>')
        pair = detail["paired_latency"]["stop_ms"]
        if pair["count"]:
            sdk += (f'<p>确认重叠且停播事件配对 {pair["count"]} 次，含归属待确认。开口至端侧确认'
                    f'平均 {pair["mean"]:.1f} ms，P50 {pair["p50"]:.1f} ms，P90 {pair["p90"]:.1f} ms。'
                    '仅供排查，不能据此判断打断成功或实际停声。</p>')
        for row, r in zip(rows, records):
            if a := r.get("barge"):
                observed = (f'请求 {a["request_ms"]} ms，确认 {a["stop_ms"]} ms，清队列 {a["flush_ms"]} ms（事件配对）'
                            if a.get("stop_pair_verified") else "")
                row[9] = " · ".join(filter(None, (row[9], "端侧打断", a["reason"], observed)))
    if segments:
        mean = f'{segments["mean"]:.2f}' if segments["mean"] is not None else "—"
        sdk += (f'<p>片段 MOS 均分 {mean}（5 分制） · 已评 {segments["scored"]} 轮 · 可评 {segments["eligible"]} 轮'
                f'（含重建后 {segments["reset_eligible"]} 轮） · 异常 {segments["errors"]} 轮。'
                '只评可分离片段的听感，独立于整段播报与整场 MOS。录音不能单独证明说话方、播完或问答成功。</p>')
    retries = summary.get("metric_retries") or {}
    if retries.get("attempted"):
        sdk += f'<p>单项重试 {retries["attempted"]} 项，其中 {retries["recovered"]} 项已取得评分。</p>'
    if health:
        n, models = health["processed"], health["models"]
        counts_text = " · ".join(f'{label} {health["issues"][k]} 轮' for k, label in dialogue_health.LABELS.items())
        sdk += (f'<h2>平台健康</h2><p>已播 {health["played"]} 轮，已处理 {n} 轮，其中音频文件完整 {health["captured"]} 轮，'
                f'有单轮指标 {health["measured"]} 轮，纯录音导入 {health["audio_only"]} 轮。零分计入有效指标。</p>'
                f'<p>{counts_text}。排查项可重叠，仅提示复核方向。设备低分不算平台故障。</p>'
                f'<p>模型成功 {models["scored"]} 项，失败 {models["failed"]} 项（含缓存中的原请求），'
                f'另沿用历史报告 {models["reused"]} 项。跳过、未调用和重试次数不计入成功或失败项。</p>')
        for row, record in zip(rows, records):
            labels, notes = health_cells(record)[-2:]
            if labels:
                row[9] = " · ".join(filter(None, (row[9], labels, notes)))
    if extra_stats:
        x = extra_stats
        sdk += (f'<h2>补充录音证据</h2><p>多条首播 {x["multi_output"]} 轮，其中首段可评 {x["first_phrase"]} 轮。'
                f'纯录音软起音可评 {x["soft_attack"]} 轮。以上片段只计入片段 MOS，不能证明整段播完。</p>')
        if x["transcribed"] or x["transcription_errors"]:
            mean = f'{x["content_mean"]:.2f}' if x["content_mean"] is not None else "—"
            sdk += (f'<p>本机独立转写 {x["transcribed"]} 轮，转写异常 {x["transcription_errors"]} 轮。'
                    f'独立内容分 {mean}（{x["content_scored"]} 轮），评分异常 {x["content_errors"]} 轮。'
                    '单独统计，不计入设备 ASR、原文本均分或问答成功。</p>')
        for row, record in zip(rows, records):
            row[9] = " · ".join(filter(None, (row[9], supplement.note(record))))
    if audio_summary:
        totals = " · ".join(f'{label} {audio_summary["counts"].get(k,0)}' for k, label in dialogue_reply_audio.LABELS.items())
        sdk += f"<h2>回复录音</h2><p>{totals}。录音区间不证明设备播完。候选只供复核。</p>"
        for row, record in zip(rows, records):
            a = record.get("reply_audio")
            if not a:
                continue
            span = f' {a["start_ms"]}–{a["end_ms"]} ms' if "end_ms" in a else ""
            row[9] = " · ".join(filter(None, (row[9], dialogue_reply_audio.LABELS[a["status"]]+span,
                                               dialogue_reply_audio.END[a["reply_end"]], a.get("risk"))))
    if environment:
        sdk += (f'<h2>现场环境</h2><p>分析 {environment["analyzed"]} 轮，告警 {environment["warning"]} 轮。'
                '现场电平差与合成信噪比分开统计，告警仅用于排查。</p>')
        for row, record in zip(rows, records):
            env = record.get("environment") or {}
            notes = [f'{e["label"]} {e["start_ms"]}–{e["end_ms"]} ms · {e["advice"]}' for e in env.get("events", [])]
            if env.get("noise_dbfs") is not None:
                notes.insert(0, f'底噪 {env["noise_dbfs"]} dBFS')
            row[9] = " · ".join(filter(None, (row[9], *notes)))
    progress = summary.get("metric_progress")
    if progress:
        labels = {"asr":"设备 ASR", "first_audio_ms":"首音时延", "text":"字幕内容分",
                  "mos":"整段音质", "segment_mos":"片段音质", "transcription":"本机转写",
                  "transcript_content":"独立内容分", "e2e_mos":"整场音质（场）"}
        sdk += ("<h2>分项结果</h2><p>按已播轮次统计，整场音质按场计。本机转写实得指取得文字。"
                "复用和零分包含在实得中。待查回执的请求暂停自动重发。</p>"
                "<section><table><thead>"+html_row(("指标","总数","可评","本次送评","实得","复用","零分",
                                                     "失败","待查回执","跳过","未启用","进行中"), "th")+"</thead><tbody>")
        for key, item in progress["metrics"].items():
            sdk += html_row((labels[key], item["total"], item["eligible"],
                             item["submitted"] if key not in ("asr", "first_audio_ms", "transcription") else None,
                             item["scored"], item["reused"], item["zero"], item["failed"],
                             item["reasons"].get("outcome_unknown", 0), item["skipped"], item["disabled"], item["pending"]))
        sdk += "</tbody></table></section>"
    mode = summary.get("report_mode")
    if mode:
        label = {"offline": "离线复算，未调用模型", "missing": "补算缺失指标", "full": "重新评分",
                 "paired": "纯录音导入，仅对明确启用的单项送评，不判定设备识别或问答成败"}[mode]
        if mode == "offline" and any("transcription" in r for r in records):
            label = "离线复算，已启用本机转写，未调用评分模型"
        sdk = f"<p><strong>{label}</strong>。本次复算独立保存，未修改原报告。</p>" + sdk
    page = """<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>S50 主对话逐轮评测</title><style>body{font:15px/1.55 system-ui,'Microsoft YaHei',sans-serif;color:#20313b;margin:2rem 3vw}section{overflow:auto}
table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}th,td{padding:.65em;border-bottom:1px solid #d5dfe3;text-align:left}
th,tfoot{background:#eef4f5}td:first-child{overflow-wrap:anywhere;max-width:17em}td:last-child{min-width:11em}th{min-width:5em}h1{font-size:1.5rem}</style>
<h1>S50 主对话逐轮评测</h1><p>端到端首音时延从录音中的问句尾字算到回复首音。ASR 首字时延从问句首字算到首个可见正文 ASR 文本。</p>
""" + sdk + """<p><a href="ASR待复核.csv">下载 ASR 待复核清单</a></p><section><table><thead>""" + html_row(HEADERS, "th") + "</thead><tbody>" + "".join(
        html_row(row, row_id=f"case-{row[0]}" if i == 0 or rows[i-1][0] != row[0] else None)
        for i, row in enumerate(rows)) + "</tbody><tfoot>"+footer+"</tfoot></table></section></html>"
    with open_report(out / "turns.html") as tmp:
        tmp.write(page)
    return dict(zip(METRICS, values))
