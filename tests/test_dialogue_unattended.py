"""Fault injection through the actual cloud batch loop, checkpoints and exports."""
import csv
import json
from collections import Counter
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from echo_eval.cases.dialogue_cases import DialogueCase, DialogueRound
from echo_eval.cloud_agent import case_rows
from echo_eval.judge import dialogue_qa, dialogue_session_mos
from echo_eval.runner import dialogue_voice as voice
from echo_eval.runner.dialogue_recovery import BatchRecovery
from echo_eval.runner.voice_followup import DialogueMonitor


def read(path):
    return json.loads(path.read_bytes())


class Simulation:
    def __init__(self, path, patch, plan):
        self.path = path
        self.cases = [DialogueCase(key, [DialogueRound(i, "问题", i, {}) for i in range(1, n+1)])
                      for key, n in plan]
        self.played = []
        self.wakes = []
        self.attempts = Counter()
        self.failures = {}
        self.idle_stops = set()
        self.no_reply = set()
        self.operator_stop = None
        self.uncertain = None
        self.probes = []
        self.checkpoints = []
        self.dead_stream = False
        self.adb = Mock(serial="example")
        self.adb.shell.side_effect = self.shell
        self.file = path / "progress.json"
        self.dataset = path / "sample.csv"
        self.dataset.write_text("data")
        patch.setenv("ECHO_EVAL_PROGRESS_FILE", str(self.file))
        patch.setattr(voice, "load_batch", lambda args: list(self.cases))
        patch.setattr(voice, "connected_adb", lambda args: self.adb)
        patch.setattr(voice, "DialogueMonitor", self.new_stream)
        patch.setattr(voice, "check_input_effects", Mock())
        patch.setattr(voice, "ensure_wake_service", lambda _: {"pid": 77})
        patch.setattr(voice, "dialogue_component", lambda _: "component")
        patch.setattr(voice, "capture_case", self.capture)
        patch.setattr(voice, "shell_bytes", lambda *a, **kw: "1000")
        patch.setattr(voice, "wait_followup", self.followup)
        patch.setattr(voice.time, "sleep", lambda *_: None)
        from echo_eval.judge import dialogue_quality
        worker = Mock(out=path)
        worker.checkpoint.side_effect = lambda ready, closed=False: self.checkpoints.append((ready, closed))
        patch.setattr(dialogue_quality, "BackgroundQuality", lambda *a: worker)

    def new_stream(self, adb, root):
        self.stream = DialogueMonitor(adb, root)
        self.stream.mark = lambda: len(self.stream.items)
        self.stream.check_live = Mock()
        if self.dead_stream:
            self.stream.wait_ready = Mock(side_effect=RuntimeError("logcat lost"))
            self.dead_stream = False
        return nullcontext(self.stream)

    def shell(self, cmd, **kwargs):
        assert "adbVoice probe" in cmd
        state = self.probes.pop(0) if self.probes else "idle"
        if state == "offline":
            raise voice.AdbTimeoutError("offline")
        if state == "race":
            self.stream.items.append(dict(event="wake_attempt", attempt=999, device_pid=77))
        fields = dict(pid=77, outcome="PROBED", listening="true", connected="true", runtimeAvailable="true",
                      activeMedia="true" if state == "busy" else "false", backgroundEnabled="true")
        stdout = "".join(f"INSTRUMENTATION_RESULT: {k}={v}\n" for k,v in fields.items())
        return SimpleNamespace(returncode=0, stdout=stdout+"INSTRUMENTATION_CODE: -1\n")

    def followup(self, *args):
        return "会话已结束或切换" if self.played[-1] in self.idle_stops else "可追问"

    def capture(self, args, case, index, directory, seen, strict, before_wake, **kw):
        directory.mkdir(parents=True, exist_ok=True)
        turn = kw.get("row", case.rounds[0]).turn
        key = (case.case_id, turn)
        self.attempts[key] += 1
        voice.progress.update_case(index=index, case_id=key[0], name="问题", status="running",
                                   device_status="running", touch_device_current=True,
                                   run_dir=str(directory.parent if len(case.rounds)>1 else directory))
        result = dict(case_id=key[0], turn=turn, question_playback_completed=False, wake_mode="adb")
        def finish(outcome, **fields):
            result.update(outcome=outcome, **fields)
            voice.write_json(directory/"voice.json", result)
            return result
        if key == self.operator_stop:
            return finish("interrupted", error="操作员中止")
        if before_wake:
            try:
                fresh = before_wake()
            except voice.WakeBoundaryError as exc:
                return finish("boundary_unconfirmed", error=str(exc))
            self.wakes.append((key, fresh))
        if self.attempts[key] <= self.failures.get(key, 0):
            return finish("boundary_unconfirmed", error="未确认开播")
        if before_wake:
            num = len(self.wakes)
            wake = dict(event="WAKE_ACCEPTED", request_id=str(num), device_pid=77, generation=num)
            self.stream.items.extend([dict(event="wake_attempt", device_pid=77, attempt=num), wake])
            seen.add(("request", str(num)))
            if "before_question" in kw:
                kw["before_question"](wake)
        else:
            wake = kw["inherited_wake"]
        self.played.append(key)
        if key == self.uncertain:
            return finish("capture_error", question_playback_started=True, error="播放设备断开", wake_event=wake)
        if key in self.idle_stops:
            self.stream.items.append(dict(event="interaction", device_pid=77, log_time="12-22 21:27:40.405",
                                          fields=dict(stage="stop_requested", generation=str(wake["generation"]),
                                                      reason="IDLE_TIMEOUT")))
        if turn == len(case.rounds):
            self.stream.items.extend([dict(event="round_finished", attempt=wake["generation"], device_pid=77,
                                           log_time="21:27:41.000"),
                                      dict(event="listen_ready", device_pid=77, log_time="21:27:41.100"),
                                      dict(event="service_state", state="LISTENING", device_pid=77,
                                           log_time="21:27:41.150")])
        if key in self.no_reply:
            result.update(session_close=dict(ok=False, status="close 未确认",
                                             receipt=dict(error="STOP_NOT_CONFIRMED")))
        return finish("reply_unconfirmed" if key in self.no_reply else "reply_output_logged",
                      question_playback_started=True, question_playback_completed=True, wake_event=wake,
                      adb_wake=dict(ok=True))

    def run(self):
        self.exit_code = voice.run(SimpleNamespace(output=self.path/"captures", excel=self.dataset,
                                                   wake_mode="adb", recover_ready_timeout=True, unattended=True))
        self.batch, = (self.path/"captures").glob("voice-*")
        self.state = read(self.file)
        self.summary = read(self.batch/"summary.json")
        self.results = self.summary["results"]
        assert self.checkpoints[-1] == (len(self.results), True)
        assert [x for x,closed in self.checkpoints if not closed] == list(range(1, len(self.results)+1))
        client = Mock()
        self.uploads = case_rows(client, {"taskType":"dialogue-voice"}, self.path, self.state, set(), final=True)
        assert {r["case_id"] for r in self.uploads} == {r["case_id"] for r in self.results}
        for num, row in enumerate(self.results, 1):
            assert read(self.batch/str(num)/"voice.json")["case_id"] == row["case_id"]


@pytest.mark.parametrize("probes,ready", [
    (["idle", "idle"], True), (["busy", "idle", "idle"], True),
    (["idle", "race"], False), (["idle", "busy", "idle"], False),
    (["offline"] * 3, False), (["busy"] * 3, False),
])
def test_last_close_needs_stable_idle_without_replay(tmp_path, monkeypatch, probes, ready):
    sim = Simulation(tmp_path, monkeypatch, [("39", 2)])
    sim.no_reply = {("39", 2)}
    sim.probes = probes.copy()
    sim.run()
    assert sim.played == [("39", 1), ("39", 2)]
    assert sim.state["phase_label"] == ("全部完成" if ready else "close 未确认")
    assert sim.summary["failed"] == 1 and sim.exit_code == 1
    assert read(sim.batch/"1"/"voice.json")["session_close"]["ok"] is False
    assert sim.results[-1]["wake_handover"]["preflight_probes"]


def test_overnight_63_cases(tmp_path, monkeypatch):
    cases = "14 101 164 238 312 343 418 473 514 603 680 717 811 865 914 44 105".split()
    lengths = [6,4,3,3,3,4,4,4,5,5,4,4,4,2,4,10,12,3,3,3,4,2,5,3,4,4,3,3,4,5,5,4,
               3,4,3,3,4,4,5,5,2,4,3,3,3,3,4,3,4,4,3,3,4,4,2,4,2,3,2,4,3,4,2]
    cases.extend(f"case-{i}" for i in range(18,64))
    sim = Simulation(tmp_path, monkeypatch, list(zip(cases, lengths, strict=True)))
    sim.idle_stops = {("14",5),("238",2),("680",3),("811",2)}
    sim.no_reply = {("44",10),("312",3)}
    sim.failures = {("105",1):2, ("343",1):1}
    sim.probes = ["busy", "offline", "idle"]
    sim.run()
    wanted = [(case.case_id,row.turn) for case in sim.cases for row in case.rounds]
    assert len(sim.played)==len(wanted)==240 and Counter(sim.played)==Counter(wanted)
    assert sim.state["done"] == sim.summary["executed"] == len(sim.uploads) == 63
    assert sim.summary["remaining_turns"] == {} and not sim.summary["stop_reason"]
    assert sim.results[-1]["case_id"] == "105"
    assert sim.exit_code == 1 and sim.summary["failed"] == 6
    assert read(sim.batch/"input.json")["case_ids"] == [r["case_id"] for r in sim.results]
    with (sim.batch/"turn_results.csv").open(encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 240 and all(r["正文已播放"] == "True" for r in rows)
    assert all(read(sim.batch/r["证据目录"]/"voice.json")["case_id"] == r["用例ID"] for r in rows)
    assert (("343",1),True) in sim.wakes and (("811",3),True) in sim.wakes
    resumed = read(sim.batch/"1"/"turn-6"/"voice.json")
    assert dialogue_qa.decide(resumed, {}, {})[0] == "待确认"
    assert read(sim.batch/"1"/"voice.json")["session_breaks"][0]["reason"] == "IDLE_TIMEOUT"
    with pytest.raises(ValueError, match="跨会话"):
        dialogue_session_mos.session_audio([sim.batch/"1"/f"turn-{n}" for n in range(1,7)],
                                          [dict(turn=n,case_id="14") for n in range(1,7)])


@pytest.mark.parametrize("count", [1, 3])
def test_exhausted_case_does_not_block_others(tmp_path, monkeypatch, count):
    sim = Simulation(tmp_path,monkeypatch,[("44",1),("105",count),("343",1),("514",2)])
    sim.failures = {("105",1):100}
    sim.run()
    assert sim.played == [("44",1),("343",1),("514",1),("514",2)]
    assert sim.state["done"] == 3 and sim.summary["remaining_case_ids"] == ["105"]
    assert sim.summary["remaining_turns"] == {"105": list(range(1,count+1))}
    assert sim.state["cases"][1]["status"] == "pending"
    assert sim.summary["stop_reason"] and sim.attempts["105",1] == 3
    assert len(list((sim.batch/"recovery").glob("*/**/voice.json"))) == 3


def test_recovery_refuses_continuously_busy_or_lost_device(tmp_path, monkeypatch):
    sim = Simulation(tmp_path,monkeypatch,[("312",1),("343",1),("418",1)])
    sim.failures = {("343",1):1}
    sim.probes = ["busy","offline","race"]*3
    sim.run()
    assert sim.played == [("312",1)] and sim.state["done"] == 1
    assert sim.summary["remaining_case_ids"] == ["343","418"]
    assert "恢复超时" in sim.summary["stop_reason"] and not sim.probes
    assert len([e for e in sim.summary["recovery_events"] if e["kind"]=="idle_probe"])==len(BatchRecovery.delays)


def test_broken_monitor_then_failed_final_probe(tmp_path,monkeypatch):
    sim = Simulation(tmp_path,monkeypatch,[("312",1),("343",1)])
    sim.dead_stream = True
    sim.probes = ["idle","race","idle","idle"]
    sim.run()
    assert sim.played == [("312",1),("343",1)] and sim.exit_code == 0
    assert sim.attempts["343",1]==2 and sim.wakes[-1]==(("343",1),True)


def test_new_wake_does_not_replay_existing_turn_after_followup_lost(tmp_path,monkeypatch):
    sim = Simulation(tmp_path,monkeypatch,[("14",3),("101",2)])
    sim.failures = {("14",2):2}
    sim.run()
    assert sim.attempts["14",2]==3
    assert sim.played == [("14",1),("14",2),("14",3),("101",1),("101",2)]
    assert sim.results[0]["passed"] is False and sim.results[1]["passed"]
    assert read(sim.batch/"1"/"turn-3"/"voice.json")["context_reset_at"] == 2


def test_operator_stop_never_queues_replay(tmp_path,monkeypatch):
    sim = Simulation(tmp_path,monkeypatch,[("14",3),("101",2)])
    sim.operator_stop = ("14",2)
    sim.run()
    assert sim.played == [("14",1)]
    assert not sim.summary["recovery_events"] and sim.summary["stop_reason"]


def test_started_but_not_confirmed_is_never_replayed(tmp_path, monkeypatch):
    sim = Simulation(tmp_path, monkeypatch, [("811",3), ("105",1)])
    sim.uncertain = ("811",2)
    sim.run()
    assert sim.played == [("811",1),("811",2),("811",3),("105",1)]
    assert sim.summary["remaining_turns"] == {"811":[2]}
    assert sim.summary["played_rounds"] == 3 and sim.summary["stop_reason"]
    assert sim.state["phase_label"] != "全部完成"


def test_no_retry_on_operator_stop_before_first_question(tmp_path,monkeypatch):
    sim = Simulation(tmp_path,monkeypatch,[("105",2),("343",1)])
    sim.operator_stop = ("105",1)
    sim.run()
    assert not sim.played and not sim.summary["recovery_events"]
    assert sim.summary["remaining_case_ids"] == ["105","343"] and sim.state["done"] == 0


def test_recovery_probe_rejects_active_session_even_when_media_idle(tmp_path,monkeypatch):
    sim = Simulation(tmp_path,monkeypatch,[("105",1)])
    sim.new_stream(sim.adb, tmp_path)
    sim.stream.items = [dict(event="interaction",device_pid=77,fields={"lifecycle":"ACTIVE","playback":"IDLE"})]
    status, cursor = voice.probe_idle(sim.stream, {"device_pid":77}, 0, 5)
    assert cursor is None and "变化" in status


def test_exhausted_suffix_never_prevents_remaining_case(tmp_path,monkeypatch):
    sim = Simulation(tmp_path,monkeypatch,[("811",4),("105",1)])
    sim.idle_stops = {("811",2)}
    sim.failures = {("811",3):99}
    sim.run()
    assert sim.played == [("811",1),("811",2),("105",1)]
    assert sim.attempts["811",3] == 3 and sim.summary["remaining_turns"] == {"811":[3,4]}
    assert sim.summary["stop_reason"] and not sim.results[0]["passed"]
