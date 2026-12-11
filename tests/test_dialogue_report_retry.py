"""Windows report contention must not cause a second evaluation of the same turn."""
from pathlib import Path

import pytest

from echo_eval import file_access
from echo_eval.judge.dialogue_quality import publish
from echo_eval.judge.dialogue_table import open_report


def lock_error(winerror):
    error = PermissionError("report currently open")
    error.winerror = winerror
    return error


@pytest.mark.parametrize("filename", ["turns.html", "turns.csv", "ASR待复核.csv", "summary.json"])
def test_publish_retries_only_the_locked_report(tmp_path, monkeypatch, filename):
    expected = tmp_path / "baseline"
    expected.mkdir()
    publish(expected, [], 1, "completed")
    output = tmp_path / "output"
    output.mkdir()
    target = output / filename
    target.write_bytes(b"previous")
    replace = Path.replace
    attempts, delays = [], []

    def replace_locked(source, dest):
        attempts.append((source, dest))
        if dest == target and len(delays) < 3:
            assert target.read_bytes() == b"previous"
            raise lock_error((5, 32, 33)[len(delays)])
        return replace(source, dest)

    monkeypatch.setattr(file_access.time, "sleep", delays.append)
    monkeypatch.setattr(Path, "replace", replace_locked)
    publish(output, [], 1, "completed")
    assert delays == [0.025, 0.05, 0.1]
    assert len(attempts) == 7  # Four files and three extra attempts for the same temp file.
    assert len({src for src, dst in attempts if dst == target}) == 1
    assert {p.name: p.read_bytes() for p in output.iterdir()} == {
        p.name: p.read_bytes() for p in expected.iterdir()
    }


@pytest.mark.parametrize("winerror, expected_delays", [
    (5, [0.025, 0.05, 0.1, 0.2, 0.4, 0.8]),
    (19, []),
    (None, []),
])
def test_failed_replacement_leaves_prior_report_and_propagates(tmp_path, monkeypatch, winerror, expected_delays):
    target = tmp_path / "turns.html"
    target.write_bytes(b"previous")
    attempts, delays = [], []
    error = lock_error(winerror)

    def blocked(source, dest):
        attempts.append(source)
        raise error

    monkeypatch.setattr(Path, "replace", blocked)
    monkeypatch.setattr(file_access.time, "sleep", delays.append)
    with pytest.raises(PermissionError) as exc:
        with open_report(target) as report:
            report.write("updated")
    assert exc.value is error
    assert delays == expected_delays
    assert len(attempts) == 1 + len(delays)
    assert list(tmp_path.iterdir()) == [target]
    assert target.read_bytes() == b"previous"
