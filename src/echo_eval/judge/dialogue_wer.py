"""Word error rate with the Windows language-specific segmenter."""
from __future__ import annotations

import json
import subprocess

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


def word_error(reference, hypothesis, language):
    payload = {"language": language or "und", "sentences": [reference, hypothesis]}
    proc = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", SEGMENT],
                          input=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                          capture_output=True, timeout=12)
    if proc.returncode:
        raise ValueError("Windows 分词失败：" + proc.stderr.decode("utf-8", errors="replace")[-500:])
    left, right = (row["tokens"] for row in json.loads(proc.stdout.decode("utf-8-sig")))
    if not left:
        raise ValueError("参考文本分词后为空")
    edits = edit_distance(left, right)
    return {"word_errors": edits, "reference_words": len(left), "wer": edits / len(left),
            "reference_tokens": left, "recognized_tokens": right, "tokenizer": "Windows.Data.Text.WordsSegmenter",
            "language": language}
