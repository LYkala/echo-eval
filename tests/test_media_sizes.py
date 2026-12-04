from echo_eval.runner.media_sizes import job_media_bytes


def test_counts_current_media_and_keeps_each_capture_once(tmp_path):
    capture = tmp_path / "capture"
    frames = capture / "frames"
    frames.mkdir(parents=True)
    video = capture / "capture.mp4"
    video.write_bytes(b"video")
    image = frames / "frame.JPG"
    image.write_bytes(b"image-data")
    (capture / "timeline.json").write_text('{"recorded":true}', encoding="utf-8")

    old_attempt = tmp_path / "old-capture"
    old_attempt.mkdir()
    (old_attempt / "reply.wav").write_bytes(b"old audio")
    tasks = {
        "run": [str(capture), str(capture), str(old_attempt), str(tmp_path / "missing")],
        "empty": [],
        "unavailable": None,
    }
    assert job_media_bytes(tasks) == {"run": 24, "empty": 0, "unavailable": None}

    video.unlink()
    image.unlink()
    assert job_media_bytes(tasks)["run"] == 9
