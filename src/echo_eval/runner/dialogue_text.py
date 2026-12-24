"""Join S50 INFO envelopes to DEBUG text fragments within one capture window."""
from collections import defaultdict
from contextlib import contextmanager
import shlex
import subprocess

from echo_eval.device.adb import AdbError
from echo_eval.device.logs import shell_bytes

TEXT_EVENTS = {"ASR_FIRST_TEXT", "ASR_TEXT", "ASR_FINAL", "TTS_TEXT"}
IDENTITY = ("run", "request_id", "generation", "session_id", "event", "utterance",
            "turn", "revision", "text_id")
FLAGS = ("complete", "gap", "interrupted", "suppressed", "afterAudioClosed")
TAG = "log.tag.AISF_VOICE_TIMING"


def compact(row):
    return (row.get("event") in TEXT_EVENTS and row.get("text") is None
            and type(row.get("text_length")) is int)


def utf16_length(text):
    # VoiceInteractionRecords.emitText uses Java String.length(), not code points.
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def join_fragments(rows):
    if not rows:
        return None
    count = rows[-1].get("parts", 1)
    if type(count) is not int or not 1 <= count <= len(rows):
        return None
    parts = {}
    for e in rows:
        i, text = e.get("part", 1), e.get("text")
        if (type(i) is not int or not 1 <= i <= count or type(e.get("parts", 1)) is not int
                or e.get("parts", 1) != count or not isinstance(text, str)
                or (i in parts and parts[i] != text)):
            return None
        parts[i] = text
    return "".join(parts[i] for i in range(1, count + 1)) if len(parts) == count else None


def text_events(events):
    """Return a scoring view. Preserve original entries and sequence numbers in raw logs.

    Only remove a compact header when its exact matching payload is complete.
    Withhold contradictory or incomplete payloads from all downstream consumers.
    No cache crosses a question boundary.
    """
    if not any(compact(e) for e in events):
        return events
    groups = defaultdict(list)
    for i, e in enumerate(events):
        if e.get("event") in TEXT_EVENTS:
            groups[tuple(e.get(k) for k in IDENTITY)].append(i)
    skip = set()
    for key, indices in groups.items():
        headers = [i for i in indices if compact(events[i])]
        if not headers:
            continue
        bodies = [i for i in indices if not compact(events[i])]
        if not bodies:
            continue
        text = join_fragments([events[i] for i in bodies])
        header = events[headers[0]]
        if (all(x is not None and x != "" for x in key) and text is not None
                and all(events[i]["text_length"] == utf16_length(text) for i in headers)
                and all(events[i].get(k) == header.get(k) for k in FLAGS for i in indices)):
            skip.update(headers)
        else:
            skip.update(bodies)
    return [e for i, e in enumerate(events) if i not in skip]


def joined_parts(rows):
    return join_fragments(text_events(rows))


@contextmanager
def debug_timing(adb):
    """Temporarily enable dialogue payloads. Report setup separately from capture."""
    def read():
        return shell_bytes(adb, "getprop " + TAG, timeout=3).strip()

    errors = (OSError, AdbError, subprocess.TimeoutExpired)
    changed = False
    try:
        try:
            try:
                previous = read()
            except errors:
                # The worker normally reconnects TCP devices later. Do it here
                # as well so a cold start cannot miss the logging setup.
                if ":" not in adb.serial:
                    raise
                adb.connect(timeout_sec=5)
                previous = read()
            if previous.upper() not in ("V", "VERBOSE", "D", "DEBUG"):
                changed = True
                shell_bytes(adb, "setprop " + TAG + " DEBUG", timeout=3)
                if read().upper() != "DEBUG":
                    raise AdbError("设备未接受 DEBUG 日志级别")
            status = "enabled" if changed else "already_enabled"
            print("已核对 AISF_VOICE_TIMING 调试级别，等待设备返回识别和回复原文。", flush=True)
        except errors as exc:
            status = "unavailable"
            print(f"[WARN] 无法开启语音调试日志，继续采集，部分评分可能缺少原文。{exc}", flush=True)
        yield status
    finally:
        if changed:
            try:
                # Do not overwrite an operator's concurrent change.
                if read().upper() == "DEBUG":
                    shell_bytes(adb, f"setprop {TAG} {shlex.quote(previous)}", timeout=3)
                    if read() != previous:
                        raise AdbError("恢复后读回值不同")
            except errors as exc:
                print(f"请核对设备 {TAG}，未确认恢复原日志级别。{exc}", flush=True)
