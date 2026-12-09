from subprocess import CompletedProcess
from unittest.mock import Mock

from echo_eval.judge import frame_selection
from echo_eval.judge.frame_selection import FrameFilterOptions, select_changed_frames


def _paths(tmp_path, count):
    return [str(tmp_path / f"frame_{i + 1:03d}.jpg") for i in range(count)]


def _thumbnail(level):
    return bytes([level]) * (128 * 80 * 3)


def test_accumulates_small_changes_against_last_retained_frame(monkeypatch, tmp_path):
    paths = _paths(tmp_path, 5)
    data = b"".join(_thumbnail(level) for level in (0, 8, 16, 16, 16))
    monkeypatch.setattr(frame_selection, "_decode_sequence", lambda *_: data)

    selected, candidate_count = select_changed_frames(paths, FrameFilterOptions(threshold_pct=5))

    assert selected == [paths[0], paths[2], paths[4]]
    assert candidate_count == 3


def test_detects_change_confined_to_one_tile(monkeypatch, tmp_path):
    paths = _paths(tmp_path, 3)
    unchanged = _thumbnail(0)
    changed = bytearray(unchanged)
    for row in range(10):
        offset = row * 128 * 3
        changed[offset:offset + 16 * 3] = bytes([200, 0, 0]) * 16
    monkeypatch.setattr(frame_selection, "_decode_sequence", lambda *_: unchanged + bytes(changed) + unchanged)

    selected, _ = select_changed_frames(paths, FrameFilterOptions(threshold_pct=5))

    assert selected == paths


def test_protected_frames_remain_when_capping_change_candidates(monkeypatch, tmp_path):
    paths = _paths(tmp_path, 20)
    monkeypatch.setattr(frame_selection, "_decode_sequence", lambda *_: (_thumbnail(20) + _thumbnail(100)) * 10)
    options = FrameFilterOptions(5, protected_indices=(3, 4, 10))

    selected, candidate_count = select_changed_frames(paths, options, max_images=7)

    assert selected == [paths[i] for i in (0, 1, 3, 4, 10, 18, 19)]
    assert candidate_count == 20


def test_protected_overflow_spreads_anchors_and_preserves_endpoints(monkeypatch, tmp_path):
    paths = _paths(tmp_path, 8)
    monkeypatch.setattr(frame_selection, "_decode_sequence", lambda *_: _thumbnail(0) * 8)
    options = FrameFilterOptions(5, protected_indices=(1, 2, 4, 6))

    selected, candidate_count = select_changed_frames(paths, options, max_images=3)

    assert selected == [paths[i] for i in (0, 2, 7)]
    assert candidate_count == 6


def test_protected_overflow_keeps_a_transition_between_anchors(monkeypatch, tmp_path):
    paths = _paths(tmp_path, 8)
    thumbnails = b"".join(_thumbnail(level) for level in (0, 0, 0, 200, 0, 0, 0, 0))
    monkeypatch.setattr(frame_selection, "_decode_sequence", lambda *_: thumbnails)
    options = FrameFilterOptions(5, protected_indices=(1, 2, 4, 6))

    selected, _ = select_changed_frames(paths, options, max_images=3)

    assert selected == [paths[0], paths[3], paths[7]]


def test_falls_back_for_noncontiguous_frames_and_incomplete_decode(monkeypatch, tmp_path):
    paths = _paths(tmp_path, 3)
    run = Mock(return_value=CompletedProcess([], 0, _thumbnail(0) * 2, b""))
    monkeypatch.setattr(frame_selection, "resolve_ffmpeg", lambda _: "ffmpeg")
    monkeypatch.setattr(frame_selection.subprocess, "run", run)

    assert select_changed_frames([paths[0], paths[2]], FrameFilterOptions(5)) is None
    assert select_changed_frames(paths, FrameFilterOptions(0)) is None
    run.assert_not_called()
    assert select_changed_frames(paths, FrameFilterOptions(5)) is None
    run.assert_called_once()
