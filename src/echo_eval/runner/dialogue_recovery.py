"""Bounded retries for unattended ADB dialogue capture.

The scoring worker consumes a sealed prefix of numeric case directories. Move
only unplayed cases in the pending suffix. Never recycle a published slot.
"""
from __future__ import annotations

from collections import Counter
from pathlib import Path

from echo_eval.device.logs import write_json
from echo_eval.runner import progress


def started(row):
    return bool(row.get("question_playback_started") or row.get("question_playback_completed"))


def unplayed(record):
    return not record.get("played_rounds") and not any(started(t) for t in record.get("rounds", [record]))


def missing_turns(cases, records):
    missing = {}
    for i, case in enumerate(cases):
        record = records[i] if i < len(records) else {}
        done = {r.get("turn") for r in record.get("rounds", [record]) if r.get("question_playback_completed")}
        left = [row.turn for row in case.rounds if row.turn not in done]
        if left:
            missing[case.case_id] = left
    return missing


class BatchRecovery:
    # The first failure retries the same case. The second queues one final
    # attempt behind all cases that have not yet had their first chance.
    attempts = 3
    delays = (0, 2, 5, 10, 20, 30, 60, 90, 90)

    def __init__(self, batch: Path):
        self.batch = batch
        self.failures = Counter()
        self.events = []
        self.reason = ""

    def log(self, case, kind, **fields):
        self.events.append(dict(case_id=case.case_id, kind=kind, **fields))
        write_json(self.batch / "recovery.json", self.events)

    def archive(self, directory):
        if not directory.exists():
            return None
        dest = self.batch / "recovery" / str(len(self.events) + 1)
        dest.parent.mkdir(exist_ok=True)
        directory.rename(dest)
        return dest

    def defer(self, cases, index, record):
        case = cases[index - 1]
        key = case.case_id
        if not unplayed(record):
            raise ValueError("问句已经开始播放，禁止重复入队")
        self.failures[key] += 1
        count = self.failures[key]
        reason = record.get("error") or record.get("note") or record["outcome"]
        saved = self.archive(self.batch / str(index))
        progress.defer_unplayed(key, run_dir=saved)
        if count >= 2:
            # Keep exhausted entries last, including when another case fails
            # during its final retry. Leave their progress rows pending.
            cases.append(cases.pop(index - 1))
            cases[index - 1:] = sorted(cases[index - 1:],
                                       key=lambda c: self.failures[c.case_id] >= self.attempts)
        action = "原位重试" if count == 1 else "排至队尾补跑" if count < self.attempts else "保留待补跑"
        self.reason = f"用例 {key} 未播放，{action}（第 {count} 次失败）"
        self.log(case, "unplayed", attempt=count, reason=reason, action=action,
                 evidence=str(saved.relative_to(self.batch)) if saved else None)
        print(f"{self.reason}：{reason}", flush=True)


def join_segments(case, prefix, segment, breaks, *, pending=False):
    """Retain the latest wake for the next handover and every earlier turn for audit."""
    rounds = [*prefix, *segment.get("rounds", [])]
    result = dict(segment, case_id=case.case_id, rounds=rounds, planned_rounds=len(case.rounds),
                  played_rounds=sum(bool(t.get("question_playback_completed")) for t in rounds),
                  session_breaks=list(breaks))
    if pending:
        result["outcome"] = "in_progress"
    else:
        reason = "原会话中断，已尝试从未播轮次重新建会，保留原例失败"
        result.update(note=reason, error="；".join(filter(None, [reason, segment.get("error")])))
        if result["outcome"] == "reply_output_logged":
            result["outcome"] = "session_interrupted"
    return result
