"""Planned acoustic interruptions. All comparisons use the S50 wall clock."""
from __future__ import annotations

import json
import math
import time
from collections import Counter
from contextlib import ExitStack, contextmanager
from datetime import datetime

from echo_eval.judge.dialogue_links import device_ms, scope
from echo_eval.judge.dialogue_statistics import statistics
from echo_eval.runner.voice_followup import follow_status, logcat_wall_ms


def parse_plan(raw):
    plan = json.loads(raw)
    if not isinstance(plan, dict):
        raise ValueError("无效的打断参数")
    policy, turns = plan.get("policy"), plan.get("turns")
    delay, window = plan.get("delayMs"), plan.get("windowMs")
    if (policy not in ("second", "odd", "even", "specified")
            or not isinstance(turns, list) or len(turns) > 100
            or any(type(n) is not int or not 2 <= n <= 9999 for n in turns)
            or len(set(turns)) != len(turns) or bool(turns) != (policy == "specified")
            or type(delay) is not int or not 0 <= delay <= 120000
            or type(window) is not int or not 1 <= window <= 120000):
        raise ValueError("无效的打断轮次、延时或窗口")
    return plan


def targets(case, plan):
    if not plan:
        return set()
    policy = plan["policy"]
    return {r.turn for r in case.rounds[1:] if r.turn >= 2 and (
        (policy == "second" and r.turn == 2) or (policy == "even" and r.turn % 2 == 0)
        or (policy == "odd" and r.turn % 2 == 1)
        or (policy == "specified" and r.turn in plan["turns"]))}


def anchor(rows, info, wake, since):
    """Only a uniquely linked first output can replace the normal handoff."""
    if not info.get("tts_first_output") or not info.get("asr_turn") or not since:
        return None
    outputs = [e for e in rows if e.get("event") == "TTS_FIRST_OUTPUT"]
    if len(outputs) != 1:
        return None
    output = outputs[0]
    if (None in scope(output) or type(output.get("output_epoch")) is not int
            or type(output.get("record_seq")) is not int
            or output.get("request_turn") != info["asr_turn"]
            or any(wake.get(k) is not None and output.get(k) != wake[k]
                   for k in ("request_id", "generation", "session_id", "run"))
            or (device_ms(output) or 0) < since):
        return None
    return output


def changed(events, wake, output):
    if follow_status(events, wake["device_pid"], True) == "会话已结束或切换":
        return True
    for e in events:
        if e.get("event") in ("WAKE_DETECTED", "WAKE_ACCEPTED", "wake_attempt", "WAKE_REQUESTED"):
            return True
        if e.get("event") == "interaction" and e.get("device_pid") == wake["device_pid"]:
            f = e["fields"]
            if (f.get("generation") != str(output["generation"]) or f.get("admitted") == "false"
                    or f.get("stage") == "stop_requested" or f.get("lifecycle") in ("STOPPING", "INACTIVE")):
                return True
        if (e.get("event") == "TTS_FIRST_OUTPUT" and (device_ms(e) or 0) >= device_ms(output)
                and (scope(e) != scope(output) or e.get("output_epoch") != output["output_epoch"])):
            return True
    return False


class Capture:
    """Carry the live microphone and logcat across a planned cut, even for adjacent targets."""
    def __init__(self, plan, turns):
        self.plan = plan
        self.turns = turns
        self.pending = None
        self.stack = ExitStack()
        self.stream = self.mic = None

    def close(self):
        self.stack.close()
        self.stream = self.mic = self.pending = None

    @contextmanager
    def recording(self, stream, microphone, path):
        held = self.pending
        self.pending = None
        try:
            if held is None:
                self.stack.enter_context(stream)
                self.stream = stream
                self.recorder = self.stack.enter_context(ExitStack())
                self.mic = self.recorder.enter_context(microphone(path))
            yield self.stream, self.recorder, self.mic
        except BaseException:
            self.pending = None
            raise
        finally:
            if self.pending is None:
                self.close()

    def wait(self, monitor, mark, wake, output, device_now):
        # A log backlog can consume part or all of the selected delay.
        left = (device_ms(output) + self.plan["delayMs"] - device_now) / 1000
        if left > self.plan["delayMs"] / 1000 + 1:
            return False
        deadline = time.monotonic() + left
        while True:
            monitor.check_live()
            if changed(monitor.items[mark:], wake, output):
                return False
            left = deadline - time.monotonic()
            if left <= 0:
                return True
            with monitor.condition:
                monitor.condition.wait(min(.1, left))


def _states(events, wake, output):
    """Keep only the active process and generation, including idle transitions."""
    try:
        tz = datetime.strptime(wake["time"], "%Y-%m-%d %H:%M:%S.%f %z").tzinfo
    except (KeyError, TypeError, ValueError):
        return []
    states = []
    for e in events:
        if e.get("device_pid") != wake["device_pid"]:
            continue
        if e.get("event") == "interaction":
            f = e["fields"]
        elif e.get("event") == "playback_signal" and e.get("signal") == "COMPLETED":
            f = dict(stage="completed", playback="IDLE", generation=e.get("generation"),
                     epoch=str(output["output_epoch"]))
        else:
            continue
        if f.get("generation") != str(output["generation"]):
            continue
        try:
            stamp = logcat_wall_ms(e["log_time"], device_ms(output), tz)
        except (KeyError, TypeError, ValueError):
            continue
        if stamp >= device_ms(output):
            states.append((stamp, f))
    return sorted(states, key=lambda s: s[0])


def _player_trace(data, states, origin, until, basis):
    trace = [dict(relative_ms=t-origin, **{k: s[k] for k in (
        "stage", "epoch", "playback", "playedFrames", "lifecycle", "admitted") if k in s})
        for t, s in states if t <= until]
    data["player_trace_basis"] = basis
    data["player_trace"] = trace if len(trace) <= 128 else trace[:64] + trace[-64:]
    if len(trace) > 128:
        data["player_trace_truncated"] = True


def _pending_trace(data, output, wake, events, until):
    """Without a verified onset, retain device samples relative to first output only."""
    start = device_ms(output)
    if (start is None or type(until) is not int or until < start or type(wake.get("device_pid")) is not int
            or type(output.get("output_epoch")) is not int or None in scope(output)
            or any(wake.get(k) != output[k] for k in ("request_id", "generation", "run"))
            or wake.get("session_id") not in (None, output["session_id"])
            or output.get("device_pid", wake["device_pid"]) != wake["device_pid"]):
        return data
    data.update(output_ms=start, output_epoch=output["output_epoch"])
    _player_trace(data, _states(events, wake, output), start, until, "first_output")
    return data


def judge(output, wake, events, onset, tail, window_ms, observed_until, uncertainty=0):
    """Measure local flush evidence, never infer an acoustic end from a command."""
    data = dict(onset_ms=onset, tail_ms=tail, output_epoch=output.get("output_epoch"),
                output_ms=device_ms(output), clock_error_ms=uncertainty)

    def verdict(outcome, reason):
        return dict(data, outcome=outcome, reason=reason)

    lo, hi = onset - uncertainty, onset + uncertainty
    end = tail + window_ms
    if (data["output_ms"] is None or type(output.get("record_seq")) is not int
            or type(output.get("output_epoch")) is not int or not output.get("request_turn")
            or None in scope(output) or type(wake.get("device_pid")) is not int
            or any(wake.get(k) not in (None, output.get(k)) for k in ("request_id", "generation", "session_id", "run"))
            or not data["output_ms"] <= lo <= hi < tail <= observed_until):
        return _pending_trace(verdict("uncertain", "插话与采集的设备时钟范围不一致"),
                              output, wake, events, observed_until)
    data["onset_delay_ms"] = onset - data["output_ms"]
    states = _states(events, wake, output)
    # Retain the nearby player samples even when the outcome is uncertain.
    # The generic per-turn timeline omits interaction/IDLE transitions.
    _player_trace(data, states, onset, min(observed_until, end + uncertainty), "onset")
    prior = [(t, f) for t, f in states if t <= lo]
    if not prior:
        return verdict("uncertain", "缺少插话前的播放器状态")
    stamp, f = prior[-1]
    if f.get("stage") == "stop_requested":
        return verdict("uncertain", "插话前原会话已进入收尾")
    if f.get("playback") == "IDLE" and str(output["output_epoch"]) == f.get("epoch"):
        return verdict("no_overlap", "开口前上一轮已停止播放")
    if (f.get("playback") not in ("PLAYING", "DRAINING") or f.get("epoch") != str(output["output_epoch"])
            or f.get("lifecycle") != "ACTIVE" or f.get("admitted") != "true"):
        return verdict("uncertain", "无法确认上一轮仍在播放")
    data.update(state_ms=stamp, played_frames=f.get("playedFrames"))
    scoped = sorted(((device_ms(e), e) for e in events if scope(e) == scope(output)
                     and device_ms(e) is not None and device_ms(e) >= data["output_ms"]), key=lambda p: p[0])
    # The first new output/session and case cleanup bound the attribution window.
    other = min((t for e in events if (e.get("event") in ("WAKE_DETECTED", "WAKE_REQUESTED", "WAKE_ACCEPTED")
                 or (e.get("event") == "TTS_FIRST_OUTPUT"
                     and (scope(e) != scope(output) or e.get("record_seq") != output.get("record_seq"))))
                 and (t := device_ms(e)) is not None and t >= data["output_ms"]), default=None)
    stops = [(t, e) for t, e in scoped if e["event"] in ("INTERRUPT_REQUESTED", "INTERRUPT_STOPPED")
             and t <= observed_until and (other is None or t < other)]
    if other is not None and other <= hi:
        return verdict("uncertain", "插话前输出已切换")
    if any(t < lo for t, _ in stops):
        return verdict("uncertain", "插话前已有停播事件")
    if any(lo <= t < hi for t, _ in stops) or any(lo < t <= hi and (
            s.get("playback") == "IDLE" or s.get("stage") == "stop_requested"
            or s.get("epoch") not in (None, f.get("epoch"))) for t, s in states):
        return verdict("uncertain", "时间误差覆盖停播边界")
    # Sparse PLAYING snapshots by themselves are insufficient. Require a recent
    # sample or forward movement of the same output across speech onset.
    boundary = next((t for t, s in states if t >= hi and (s.get("playback") == "IDLE"
                     or s.get("stage") == "stop_requested" or s.get("epoch") not in (None, f.get("epoch")))), None)
    advanced = [(t, s) for t, s in states if t >= hi and t <= observed_until
                and (other is None or t < other) and (boundary is None or t < boundary)
                and s.get("epoch") == f.get("epoch") and s.get("playback") in ("PLAYING", "DRAINING")
                and str(s.get("playedFrames", "")).isdigit() and str(f.get("playedFrames", "")).isdigit()
                and int(s["playedFrames"]) > int(f["playedFrames"])]
    if hi - stamp > 1000 and not advanced:
        return verdict("uncertain", "缺少开口附近同一播放轨的进度")
    if not advanced and not (str(f.get("playedFrames", "")).isdigit() and int(f["playedFrames"]) > 0):
        return verdict("uncertain", "未取得同一播放轨的已播帧数")
    data["overlap"] = True
    if not stops:
        if observed_until >= end + uncertainty and any(t >= end + uncertainty for t, _ in advanced):
            return verdict("failed", "判定窗口结束后原播报仍在继续")
        return verdict("uncertain", "缺少可归属的停播回执或持续播放证据")
    at, request = stops[0]
    seq = request.get("interrupt_sequence")
    if (request["event"] != "INTERRUPT_REQUESTED" or type(seq) is not int
            or type(request.get("record_seq")) is not int or request["record_seq"] <= output["record_seq"]
            or request.get("device_pid", wake["device_pid"]) != wake["device_pid"]
            or request.get("logcat_pid", wake["device_pid"]) != wake["device_pid"]
            or request.get("origin") != "cloud_playback_stop"
            or request.get("request_turn") not in (None, output["request_turn"])
            or request.get("output_epoch") not in (None, output["output_epoch"])):
        return verdict("uncertain", "停播请求来源或归属不明")
    # A paired command has a measurable delay even if natural teardown
    # prevents attributing the stop to this interruption.
    ended = any(t < at and (s.get("playback") == "IDLE" or s.get("stage") == "stop_requested"
                or s.get("epoch") not in (None, f.get("epoch"))) for t, s in states if t >= hi)
    data.update(request_ms=at-onset, interrupt_sequence=seq, request_seq=request.get("record_seq"))
    pairs = [(t, e) for t, e in stops[1:] if e.get("interrupt_sequence") == seq]
    if not pairs:
        return verdict("uncertain", "请求前原播放已结束或切换" if ended else "未取得同序号的端侧停播确认")
    stopped, ack = pairs[0]
    if (len(pairs) != 1 or ack["event"] != "INTERRUPT_STOPPED" or ack.get("origin") != request["origin"]
            or type(ack.get("interrupt_sequence")) is not int or type(ack.get("record_seq")) is not int
            or ack["record_seq"] <= request["record_seq"]
            or ack.get("device_pid", wake["device_pid"]) != wake["device_pid"]
            or ack.get("logcat_pid", wake["device_pid"]) != wake["device_pid"]
            or ack.get("output_epoch") not in (None, output["output_epoch"])
            or ack.get("request_turn") not in (None, output["request_turn"])):
        return verdict("uncertain", "停播确认重复、乱序或归属不明")
    if any(t <= stopped and e is not ack for t, e in stops[1:]):
        return verdict("uncertain", "多个停播事件交错，无法确认归属")
    if ack.get("confirmed") is True and stopped <= end - uncertainty:
        data.update(stop_pair_verified=True, stop_ms=stopped-onset, flush_ms=stopped-at, ack_seq=ack["record_seq"])
    if ended:
        return verdict("uncertain", "请求前原播放已结束或切换")
    if any(at <= t <= stopped and (s.get("stage") == "stop_requested"
           or s.get("epoch") not in (None, f.get("epoch"))) for t, s in states):
        return verdict("uncertain", "停播确认与会话收尾或播放器切换重叠")
    # Preserve late and negative receipts for existing per-attempt reports.
    # Only verified, in-window pairs above enter the additional statistics.
    data.update(stop_ms=stopped-onset, flush_ms=stopped-at, ack_seq=ack["record_seq"])
    if ack.get("confirmed") is False or stopped > end + uncertainty:
        return verdict("failed", "端侧未确认停止或确认超时")
    if ack.get("confirmed") is not True or stopped > end - uncertainty:
        return verdict("uncertain", "确认状态不明或靠近判定窗口边界")
    return verdict("passed", "重叠后收到同会话停播请求及端侧确认")


def metrics(attempts):
    overlap = [a for a in attempts if a.get("overlap") is True]
    passed = [a for a in overlap if a["outcome"] == "passed"]
    decided = sum(a["outcome"] in ("passed", "failed") for a in attempts)
    latencies = {key: statistics(a.get(key) for a in passed)
                 for key in ("request_ms", "stop_ms", "flush_ms", "acoustic_stop_ms")}
    latencies["onset_delay_ms"] = statistics(a.get("onset_delay_ms") for a in overlap)
    pairs = [a for a in overlap if a.get("stop_pair_verified") is True]
    paired_latency = {key: statistics(a.get(key) for a in pairs)
                      for key in ("request_ms", "stop_ms", "flush_ms")}
    recognized = sum(a.get("recognized") is True for a in overlap)
    replied = sum(a.get("replied") is True for a in overlap)
    return dict(overlap=len(overlap), decided=decided, latency=latencies, paired_latency=paired_latency,
                coverage=decided/len(attempts) if attempts else None,
                recognized=recognized, recognized_rate=recognized/len(overlap) if overlap else None,
                replied=replied, replied_rate=replied/len(overlap) if overlap else None)


def summary(cases, records, plan):
    attempts = []
    for i, case in enumerate(cases):
        rows = {r.get("turn"): r for r in records[i].get("rounds", [])} if i < len(records) else {}
        for n in sorted(targets(case, plan)):
            row = rows.get(n, {})
            a = row.get("barge") or dict(outcome="skipped", reason="未执行插话")
            attempts.append(dict(a, case_id=case.case_id, turn=n))
    counts = Counter(a["outcome"] for a in attempts)
    decided = counts["passed"] + counts["failed"]
    return dict(plan=plan, planned=len(attempts), passed=counts["passed"], failed=counts["failed"], **metrics(attempts),
                no_overlap=counts["no_overlap"], uncertain=counts["uncertain"], skipped=counts["skipped"],
                success_rate=counts["passed"]/decided if decided else None, attempts=attempts)


def _measure(previous, row, path, events, plan):
    output = previous.get("barge_output")
    if not row.get("question_playback_completed"):
        return dict(outcome="skipped", reason="插话问句未完整播放")
    if not output:
        if previous.get("playback_end_confirmed") or (previous.get("followup_device_state") or {}).get("playback_confirmed"):
            return dict(outcome="no_overlap", reason="插话前已确认播完，按普通追问执行")
        return dict(outcome="skipped", reason="未能启动连续插话，按普通追问执行")
    attribution = previous.get("attribution") or {}
    if (previous.get("match_status") != "matched" or previous.get("asr_turn") != output.get("request_turn")
            or attribution.get("reply_reassigned") or attribution.get("reply_source_turns")
            or attribution.get("status") == "uncertain" or attribution.get("mixed_finals")):
        return dict(outcome="uncertain", reason="上一轮首播归属未通过复核")
    bounds = row.get("mic_start_device_bounds_ms")
    if (not isinstance(bounds, (list, tuple)) or len(bounds) != 2
            or not all(type(x) in (float, int) and math.isfinite(x) for x in bounds)
            or not 0 <= bounds[1] - bounds[0] <= 250 or type(row.get("barge_observed_until_ms")) is not int):
        return _pending_trace(dict(outcome="uncertain", reason="录音与设备时钟无法对齐"),
                              output, previous.get("wake_event") or {}, events, row.get("barge_observed_until_ms"))
    uncertainty = math.ceil((bounds[1] - bounds[0]) / 2) + 10
    try:
        finding = json.loads((path / "first_sound.json").read_text("utf8"))
        start = float(row["speech_onset_ms"])
        end = float(row["speech_offset_ms"])
        if not 0 <= start < end or not .58 <= finding["alignment_score"] <= 1:
            raise ValueError
        # material_tail_ms is available even if the overlapped waveform has no quiet gap.
        placement = round(finding["material_tail_ms"] - end + sum(bounds)/2)
        if abs(placement - row["question_device_start_ms"]) > 500:
            raise ValueError
        onset, tail = round(placement + start), round(placement + end)
    except (ValueError, TypeError, OSError, KeyError, OverflowError):
        # Retain a second estimate without promoting a cut to confirmed overlap.
        import wave
        from echo_eval.judge.dialogue_waveform import locate
        pending = dict(outcome="uncertain", reason="未能对齐插话录音与素材人声标注",
                       clock_error_ms=uncertainty)
        _pending_trace(pending, output, previous.get("wake_event") or {}, events, row["barge_observed_until_ms"])
        try:
            mark = locate(path/"steps", row)
            delay = round(sum(bounds)/2 + mark["question_onset_ms"] - device_ms(output))
            if delay >= 0 and device_ms(output)+delay < row["barge_observed_until_ms"]:
                pending.update(onset_candidate_ms=delay, reason="仅有波形开口候选，插话重叠待复核")
        except (ValueError, TypeError, OSError, KeyError, OverflowError, EOFError, wave.Error):
            pass
        return pending
    attempt = judge(output, previous["wake_event"], events, onset, tail, plan["windowMs"],
                    row["barge_observed_until_ms"], uncertainty)
    if attempt.get("overlap"):
        attempt["acoustic_note"] = "停播归属或回执未确认，无法定位实际停声"
    if attempt["outcome"] == "passed":
        _acoustic_review(attempt, finding, output, events, end-start)
    return attempt


def _acoustic_review(attempt, finding, output, events, speech_ms):
    """Report a candidate only. The device ack is a search bound, never an acoustic measurement."""
    attempt["acoustic_note"] = "录音未能独立定位停声，需回听"
    edges = finding.get("barge_quiet_edges_ms")
    if not isinstance(edges, list) or finding.get("alignment_score", 0) < .65:
        return
    onset = finding["material_tail_ms"] - speech_ms
    error = attempt["clock_error_ms"]
    next_output = min((t for e in events if e.get("event") == "TTS_FIRST_OUTPUT"
                       and (scope(e) != scope(output) or e.get("record_seq") != output.get("record_seq"))
                       and (t := device_ms(e)) is not None and t > attempt["output_ms"]), default=None)
    candidates = [round(edge-onset) for edge in edges if type(edge) is int and edge >= onset
                  and attempt["request_ms"] - error <= edge-onset <= attempt["stop_ms"] + error + 500
                  and (next_output is None or attempt["onset_ms"] + edge-onset + 200 + error < next_output)]
    if not candidates:
        attempt["acoustic_note"] = "确认附近缺少可独立分离的持续静音边界，需回听"
    elif len(candidates) > 1:
        attempt["acoustic_note"] = "确认附近有多个静音边界，无法确定实际停声"
    else:
        attempt.update(acoustic_stop_ms=candidates[0], acoustic_note="插话素材静音区内的录音停声候选，仅供复核")


def review(capture, directory, rounds, events):
    from echo_eval.device.logs import write_json
    for i, row in enumerate(rounds):
        if row["turn"] not in capture.turns:
            continue
        path = directory / f"turn-{row['turn']}"
        previous = rounds[i-1] if i else None
        if not previous or row.get("context_reset_at"):
            attempt = dict(outcome="skipped", reason="跨会话补播不做打断判定")
        else:
            try:
                attempt = _measure(previous, row, path, events, capture.plan)
            except (TypeError, ValueError, KeyError, AttributeError, OverflowError):
                attempt = dict(outcome="uncertain", reason="打断日志或录音标注格式异常，需复核")
            if attempt.get("overlap"):
                previous["planned_interruption"] = row["turn"]
                write_json(directory / f"turn-{previous['turn']}" / "voice.json", previous)
        review = row.get("attribution") or {}
        reliable = not (review.get("status") == "uncertain" or review.get("mixed_finals") or row.get("context_reset_at"))
        text = row.get("asr_text")
        recognized = bool(isinstance(text, str) and text.strip()) if reliable else None
        replied = bool(row.get("match_status") == "matched" and row.get("tts_first_output"))
        if not reliable or review.get("reply_reassigned") or review.get("reply_source_turns"):
            replied = None
        attempt.update(actual_delay_ms=row.get("barge_delay_actual_ms"), recognized=recognized,
                       asr_match=row.get("sentence_match") if recognized else None, replied=replied)
        row["barge"] = attempt
        if path.is_dir():
            write_json(path / "voice.json", row)
        print(f"第 {row['turn']} 轮端侧打断 · {attempt['reason']}", flush=True)
