"""A failed scorer is distinct from a failed turn and must survive report publication errors."""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from echo_eval import cloud_agent
from echo_eval.cloud_voice_assets import scoring_progress
from echo_eval.judge.dialogue_quality import BackgroundQuality, publish


VOICE = {"taskType": "dialogue-voice", "id": "job_voice", "claimId": "test"}


def batch_dir(tmp_path):
    batch = tmp_path / "captures" / "voice-test"
    batch.mkdir(parents=True)
    (batch / "summary.json").write_text('{"played_rounds": 7}')
    return batch


@pytest.mark.parametrize("code,state,interrupted", [
    (0, "completed", False), (1, "completed", False), (1, "running", True),
    (2, "interrupted", True), (2, "running", True), (2, None, True),
])
def test_worker_exit_signal_survives_incomplete_or_missing_summary(tmp_path, code, state, interrupted):
    out = batch_dir(tmp_path) / "quality"
    out.mkdir()
    if state:
        (out / "summary.json").write_text(json.dumps({"state": state}))
    worker = SimpleNamespace(process=Mock(), out=out)
    worker.process.wait.return_value = code
    BackgroundQuality._watch_exit(worker)
    assert scoring_progress(VOICE, tmp_path)["voiceScoring"] == {"played": 7, "interrupted": interrupted}
    assert scoring_progress({"taskType": "sec-control"}, tmp_path) == {}


def test_killed_worker_is_reported_while_capture_continues(tmp_path):
    batch = batch_dir(tmp_path)
    worker = BackgroundQuality(batch, 9, tmp_path / "missing.yaml")
    try:
        assert not scoring_progress(VOICE, tmp_path)["voiceScoring"]["interrupted"]
        worker.process.kill()
        worker._watcher.join(timeout=10)
        assert not worker._watcher.is_alive()
        worker.checkpoint(0)
        assert scoring_progress(VOICE, tmp_path)["voiceScoring"]["interrupted"]
    finally:
        worker.checkpoint(0, closed=True)
        if worker.process.poll() is None:
            worker.process.kill()
        worker.process.wait(timeout=10)


def test_reported_progress_excludes_unplayed_and_pending_rows(tmp_path):
    def record(played, status):
        return dict(case_id="1", turn=1, question="test", played=played,
                    text={"status": status}, mos={"status": status}, timing={}, asr={"status": "skipped"})
    result = publish(tmp_path, [record(True, "error"), record(False, "skipped"), record(True, "pending")], 4, "running")
    assert result["processed_played_rounds"] == 1
    assert result["processed_rounds"] == 3


def test_agent_sends_interruption_without_uploading_a_report(tmp_path, monkeypatch):
    out = batch_dir(tmp_path) / "quality"
    out.mkdir()
    (out / "worker.failed").touch()
    (tmp_path / "progress.json").write_text('{"cases": []}')
    client = Mock()
    client.state.return_value = (1, {"jobId": VOICE["id"]})
    client.post.return_value = {}
    worker = Mock()
    worker.poll.side_effect = [None, 0]
    monkeypatch.setattr(cloud_agent, "wait_for_change", lambda *args: None)
    monkeypatch.setattr(cloud_agent, "upload_results", lambda *args, **kwargs: set())
    assert cloud_agent.monitor_worker(client, VOICE, tmp_path, worker, set()) is False
    assert client.post.call_args.kwargs["voiceScoring"] == {"played": 7, "interrupted": True}
