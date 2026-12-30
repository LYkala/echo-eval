"""Only fixed operation names, bounded counters and typed receipts cross the Agent boundary."""
from __future__ import annotations

from contextlib import contextmanager
import json
import re
import subprocess

from echo_eval.device.adb import AdbTimeoutError
from echo_eval.device.logs import write_json


STAGES = {
    "preflight": ("准备检查", "connect samples helper ready site cleanup"),
    "members": ("成员库检查", "capacity plan status verify identity"),
    "registration": ("注册", "locale enroll save sizes grouping"),
    "switch": ("切组", "ready marker activate verify restart"),
    "restore": ("恢复", "identity locale activate verify restart marker interrupted"),
}


def enrollment_receipt(output):
    # The helper can print arbitrary SDK lines. Never copy their text, even the error name.
    matches = re.findall(r"^ENROLL ([A-Z_]{1,64}) (-?[0-9]{1,10}) (-?[0-9]{1,10})\r?$", output, re.M)
    if len(matches) != 1:
        return {}
    name, http, business = matches[0]
    # The Java helper prints ENROLL before checking the returned identity and vector.
    ok = name == "NONE" and 200 <= int(http) <= 299 and int(business) == 0
    result = {"receipt": "accepted" if ok else "rejected"}
    if 100 <= int(http) <= 599:
        result["http_status"] = int(http)
    if -(2**31) <= int(business) < 2**31:
        result["business_code"] = int(business)
    return result


class HelperFailure(RuntimeError):
    def __init__(self, output):
        self.receipt = enrollment_receipt(output)
        self.illegal_state = bool(re.search(r"^FAIL IllegalStateException\r?$", output, re.M))
        if self.receipt.get("receipt") == "accepted":
            super().__init__("声纹注册已返回成功码，但注册结果或本机保存未确认，请检查 S50 成员库")
        else:
            super().__init__("S50 声纹操作失败" + ("，IllegalStateException" if self.illegal_state else ""))


def failure(stage, step, exc):
    if step not in STAGES[stage][1].split():
        raise ValueError("未知的声纹步骤")
    receipt = {}
    if isinstance(exc, HelperFailure):
        error = "illegal_state" if exc.illegal_state else "runtime"
        if (stage, step) == ("registration", "enroll"):
            receipt = exc.receipt
            if receipt.get("receipt") == "accepted":
                step = "save"
    elif isinstance(exc, (TimeoutError, subprocess.TimeoutExpired, AdbTimeoutError)):
        error = "timeout"
    elif isinstance(exc, OSError):
        error = "io"
    elif isinstance(exc, ValueError):
        error = "invalid"
    elif isinstance(exc, RuntimeError):
        error = "runtime"
    else:
        error = "unknown"
    return dict(stage=stage, step=step, error=error, **receipt)


@contextmanager
def operation(report, stage, step):
    """Never enclose the capture loop. A capture error is not a voiceprint error."""
    try:
        yield
    except Exception as exc:
        if report is not None:
            key = "restore_failure" if stage == "restore" else "failure"
            report.setdefault(key, failure(stage, step, exc))
        raise


def diagnostic(report):
    # Only operation() supplies the two typed failure objects. No local journal data.
    result = {"version": 1}
    for key in ("failure", "restore_failure"):
        if key in report:
            result[key] = report[key]
    for key in ("capacity", "speakers", "registered", "reused", "groups"):
        value = report.get(key)
        if type(value) is int and 0 <= value <= 100000 and (key != "capacity" or value in (3, 32)):
            result[key] = value
    if type(report.get("restored")) is bool:
        result["restored"] = report["restored"]
    return result


def stop_message(report):
    first = report.get("failure") or report["restore_failure"]
    stage = first["stage"]
    label = STAGES[stage][0]
    note = "，设备恢复未确认" if stage != "restore" and "restore_failure" in report else ""
    return f"S50 声纹{label}失败（{first['step']}）{note}"


def record_cleanup(batch, error):
    """Attach the result of the parent Agent's recovery before final upload."""
    path = batch / "summary.json"
    if not path.is_file():
        return
    summary = json.loads(path.read_bytes())
    detail = summary.setdefault("voiceprint_diagnostic", {"version": 1})
    if error is not None:
        detail.setdefault("restore_failure", failure("restore", "interrupted", error))
    detail["restored"] = error is None
    write_json(path, summary)
