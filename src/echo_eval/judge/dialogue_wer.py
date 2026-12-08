"""Word error rate with the Windows language-specific segmenter."""
from __future__ import annotations

import json
import subprocess
import unicodedata
from functools import lru_cache

SEGMENT = """$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = New-Object System.Text.UTF8Encoding($false)
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$data = [Console]::In.ReadToEnd() | ConvertFrom-Json
$segmenter = [Windows.Data.Text.WordsSegmenter,Windows.Data.Text,ContentType=WindowsRuntime]::new($data.language)
$result = foreach ($value in $data.sentences) {
    $tokens = @($segmenter.GetTokens($value) | ForEach-Object { $_.Text })
    [PSCustomObject]@{ tokens = $tokens }
}
ConvertTo-Json -Compress -InputObject @($result)"""


def edit_distance(reference, hypothesis):
    previous = list(range(len(hypothesis) + 1))
    for index, word in enumerate(reference, 1):
        current = [index]
        for col, candidate in enumerate(hypothesis, 1):
            current.append(min(current[-1] + 1, previous[col] + 1,
                               previous[col-1] + (word != candidate)))
        previous = current
    return previous[-1]


def normalized(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    return " ".join("".join(ch for ch in text if not unicodedata.category(ch).startswith("P")).split())


def word_error(reference, hypothesis, language):
    return word_errors([(reference, hypothesis)], language)[0]


def word_errors(pairs, language):
    """Segment all reference/hypothesis pairs in one invocation of the same tokenizer."""
    payload = {"language": language or "und", "sentences": [s for pair in pairs for s in pair]}
    proc = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", SEGMENT],
                          input=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                          capture_output=True, timeout=12)
    if proc.returncode:
        raise ValueError("Windows 分词失败：" + proc.stderr.decode("utf-8", errors="replace")[-500:])
    tokens = [r["tokens"] for r in json.loads(proc.stdout.decode("utf-8-sig"))]
    if len(tokens)!=2*len(pairs):
        raise ValueError("分词结果与输入对数不符")
    results=[]
    for left,right in zip(tokens[::2],tokens[1::2]):
        if not left:
            raise ValueError("参考文本分词后为空")
        edits=edit_distance(left,right)
        results.append(dict(word_errors=edits,reference_words=len(left),wer=edits/len(left),
                            reference_tokens=left,recognized_tokens=right,tokenizer="Windows.Data.Text.WordsSegmenter",language=language))
    return results


@lru_cache(maxsize=512)
def _diagnostic_wer(reference, text, language):
    # The capture CSV is regenerated at each checkpoint.
    return word_error(normalized(reference), normalized(text), language)["wer"]


def late_asr_note(previous, current):
    """Compare individual finals to the two adjacent spoken questions for reporting."""
    session = previous.get("empty_final_session_id")
    if (not session or previous.get("missing_asr_kind") != "empty_final" or previous.get("asr_text")
            or not current.get("case_id") or current["case_id"] != previous.get("case_id")
            or type(previous.get("turn")) is not int or current.get("turn") != previous["turn"] + 1):
        return ""
    for row in (previous, current):
        if not (row.get("question_playback_completed") and row.get("expected_text")
                and row.get("transcript_reliable", True)):
            return ""
    texts = dict.fromkeys(s["text"] for s in current.get("asr_segments", [])
                          if s.get("session_id") == session and s.get("scope") == "本次请求"
                          and s.get("before_question") is False and s.get("text"))
    notes = []
    for text in texts:
        try:
            prev_wer = _diagnostic_wer(previous["expected_text"], text, previous.get("language") or "zh")
            curr_wer = _diagnostic_wer(current["expected_text"], text, current.get("language") or "zh")
        except (OSError, ValueError, subprocess.TimeoutExpired):
            notes.append("ASR 跨轮 WER 比对未完成")
            break
        if prev_wer <= 0.20 and curr_wer >= 0.50:
            notes.append(f"疑似上一轮 ASR 迟到（终稿“{text}”，上一句 WER {prev_wer:.2%}，本句 WER {curr_wer:.2%}）")
    return "；".join(notes)
