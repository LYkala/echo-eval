"""S50 instrumentation receipts and incremental device log reads."""
import json
import re
import time

from echo_eval.device.adb import AdbError


PACKAGE = "com.huawei.aisf.voiceassistant"
COMPONENT = PACKAGE + ".test/com.huawei.aisf.voiceassistant.instrumentation.ExampleInstrumentedTest"
LOG_DIR = "/data/log/aisf"
LOG_PATH = re.compile(r"/data/log/aisf/voice_\d+_\d+\.(?:log|zip)")


def receipt_fields(output):
    fields = {}
    current = None
    for line in output.splitlines():
        if line.startswith("INSTRUMENTATION_RESULT: "):
            key, _, value = line[len("INSTRUMENTATION_RESULT: "):].partition("=")
            current = key
            fields[key] = value
        elif line.startswith("INSTRUMENTATION_"):
            current = None
        elif current == "reply":
            fields[current] += "\n" + line
    return fields


def shell_bytes(adb, command, timeout=12):
    proc = adb.run(["-s", adb.serial, "shell", command], text=False, check=False, timeout=timeout)
    output = proc.stdout.decode("utf-8", errors="replace")
    error = proc.stderr.decode("utf-8", errors="replace")
    if proc.returncode:
        raise AdbError(error.strip() or output.strip() or f"ADB exit {proc.returncode}")
    return output


def log_cursor(adb):
    command = (f"cd {LOG_DIR} || exit 1; date +%s%3N; "
               'for ext in log zip; do set -- voice_*."$ext"; '
               'if [ -f "$1" ]; then stat -c "%n %s" "$@" || exit 1; fi; done')
    lines = shell_bytes(adb, command).splitlines()
    if not lines or not re.fullmatch(r"\d{13}", lines[0]):
        raise ValueError("无法获取 S50 日志窗口的毫秒时间戳")
    files = {}
    for line in lines[1:]:
        name, size = line.rsplit(" ", 1)
        remote = f"{LOG_DIR}/{name}"
        if LOG_PATH.fullmatch(remote):
            files[remote] = int(size)
    return int(lines[0]), files


def changed_log_lines(adb, before):
    _, after = log_cursor(adb)
    # Rotation preserves the stem. For a newly zipped log, the baseline offset
    # is in uncompressed bytes, never the ZIP file's byte count.
    for name, size in sorted(after.items()):
        if name in before and size == before[name]:
            continue
        zipped = name.endswith(".zip")
        plain = name[:-4] + ".log" if zipped else name
        if zipped and plain in after:
            continue
        offset = before.get(plain, 0)
        if not zipped and size < offset:
            offset = 0
        if zipped:
            command = f"unzip -p {name} | tail -c +{offset + 1}"
        else:
            command = f"tail -c +{offset + 1} {name}"
        yield from shell_bytes(adb, command).splitlines()


def write_json(path, value):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    # Windows readers may briefly deny rename on an otherwise writable file.
    deadline = time.monotonic() + 5
    while True:
        try:
            tmp.replace(path)
            return
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in (5, 32, 33) or time.monotonic() >= deadline:
                raise
            time.sleep(0.1)
