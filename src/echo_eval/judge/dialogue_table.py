"""Render CSV and browser views from the same six metric cells."""
import csv
from html import escape
from pathlib import Path
from tempfile import NamedTemporaryFile


HEADERS = ("用例 ID", "轮次", "ASR 识别准确率", "ASR 错误率（中 CER / 英阿 WER）",
           "TTS 播报 MOS（1–5）", "文本回复指令评分（0–100）", "端到端首音时延（ms）",
           "ASR 首文本时延（ms）", "备注")


def note_for(record):
    asr, mos, text, timing = (record[name] for name in ("asr", "mos", "text", "timing"))
    notes = []
    if asr.get("metric") == "WER":
        notes.append({"en":"英语 WER", "ar":"阿语 WER"}.get(asr.get("language"), "WER"))
    if asr.get("note") or asr.get("reason"):
        notes.append(asr.get("note") or asr["reason"])
    if mos.get("status") == "unsupported_audio":
        notes.append("MOS 待补评（模型不支持音频）")
    elif mos.get("status") != "scored":
        notes.append("MOS " + {
            "configuration_error": "缺模型配置", "error": "评分失败",
        }.get(mos.get("status"), mos.get("reason") or "待评"))
    if text.get("status") != "scored":
        if mos.get("status") == "skipped" and "字幕" in (mos.get("reason") or "") and "完整回复" in (text.get("reason") or ""):
            notes[-1] = "MOS、文本缺本轮最终回复"
        else:
            reason = {"configuration_error":"缺模型配置", "error":"评分失败"}.get(text.get("status"))
            notes.append("文本 " + (reason or text.get("reason") or "待评"))
    if timing.get("asr_event") == "ASR_FINAL":
        notes.append("ASR 首文本取最早可见终稿")
    pickup_failed = (asr.get("note") or "").startswith("拾音失败")
    if timing.get("first_audio_ms") is None and not pickup_failed:
        notes.append("首音缺有效配对")
    if timing.get("asr_first_ms") is None and not pickup_failed:
        notes.append("首文本缺事件或校时")
    return "；".join(notes)


def cells(record):
    asr = record["asr"]
    timing = record["timing"]
    percent = lambda key: f'{asr[key]:.2%}' if asr.get(key) is not None else None
    return [record["case_id"], record["turn"], percent("accuracy"), percent("error_rate"),
            record["mos"].get("score"), record["text"].get("score"),
            timing.get("first_audio_ms"), timing.get("asr_first_ms"), note_for(record)]


def write_table(out, records, summary):
    rows = [cells(record) for record in records]
    with NamedTemporaryFile("w", dir=out, delete=False, encoding="utf-8-sig", newline="") as tmp:
        writer = csv.writer(tmp)
        writer.writerow(HEADERS)
        writer.writerows(rows)
    Path(tmp.name).replace(out/"turns.csv")

    def html_row(values, tag="td"):
        return "<tr>"+"".join(f"<{tag}>{escape(str(v)) if v not in (None, '') else '—'}</{tag}>" for v in values)+"</tr>"

    def average(name, digits=2):
        value = summary[name+"_mean"]
        n = summary[name+"_count"] if name in ("first_audio_ms","asr_first_ms") else summary[name+"_status"].get("scored", 0)
        return f"{value:.{digits}f}（{n} 轮）" if value is not None else "—（0 轮）"

    groups = summary["asr"]
    def asr_average(key):
        return " / ".join(f'{lang} {g[key]:.2%}（{g["scored"]} 轮）' for lang,g in groups.items()) or None

    footer = html_row(["批次汇总", f'{len(rows)}/{summary["planned_rounds"]}', asr_average("accuracy"),
                       asr_average("error_rate"), average("mos"), average("text"), average("first_audio_ms",1),
                       average("asr_first_ms",1), f'首文本含 {summary["asr_final_proxy_count"]} 轮终稿代理'])
    page = """<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>S50 主对话逐轮评测</title><style>body{font:15px/1.55 system-ui,'Microsoft YaHei',sans-serif;color:#20313b;margin:2rem 3vw}section{overflow:auto}
table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}th,td{padding:.65em;border-bottom:1px solid #d5dfe3;text-align:left}
th,tfoot{background:#eef4f5}td:first-child{overflow-wrap:anywhere;max-width:17em}td:last-child{min-width:11em}th{min-width:5em}h1{font-size:1.5rem}</style>
<h1>S50 主对话逐轮评测</h1><section><table><thead>""" + html_row(HEADERS, "th") + "</thead><tbody>" + "".join(
        html_row(row) for row in rows) + "</tbody><tfoot>"+footer+"</tfoot></table></section></html>"
    with NamedTemporaryFile("w", dir=out, delete=False, encoding="utf-8") as tmp:
        tmp.write(page)
    Path(tmp.name).replace(out/"turns.html")
