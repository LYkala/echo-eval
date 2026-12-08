from argparse import Namespace
from array import array
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import wave

import pytest

from echo_eval.runner import case_video as video


def test_mux_keeps_gap_and_original_wavs(tmp_path):
    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        pytest.skip("FFmpeg required for MP4 regression")
    one = tmp_path / "screen"
    one.mkdir()
    subprocess.run([ffmpeg, "-loglevel", "error", "-f", "lavfi", "-i",
                    "color=size=128x96:rate=10:duration=2", "-c:v", "mpeg4", str(one/"screen.mp4")], check=True)
    digests = {}
    for turn, delay in [(1, 250), (2, 1250)]:
        steps = tmp_path / f"turn-{turn}/steps"
        steps.mkdir(parents=True)
        wav = steps / "microphone.wav"
        with wave.open(str(wav), "wb") as f:
            f.setparams((1, 2, 8000, 0, "NONE", ""))
            f.writeframes(array("h", [9000, 9000, -9000, -9000]*800).tobytes())
        (steps/"microphone-clock.json").write_text(json.dumps([1000+delay-1,1000+delay+1]))
        digests[wav] = hashlib.sha256(wav.read_bytes()).digest()
    tracks, missing = video.wav_tracks(tmp_path, 1000)
    assert not missing and [t["offset_ms"] for t in tracks] == [250,1250]
    video.mux(one, [dict(t,file=str(tmp_path/t["file"])) for t in tracks], 2000, ffmpeg)
    mp4 = one / "capture.mp4"
    streams = json.loads(subprocess.check_output([ffprobe, "-v", "error", "-show_streams", "-of", "json", str(mp4)]))
    assert {s["codec_type"] for s in streams["streams"]} == {"video","audio"}
    raw = subprocess.check_output([ffmpeg,"-v","error","-i",str(mp4),"-map","0:a","-f","s16le","-ar","8000","-"])
    sound = array("h",raw)
    assert max(map(abs,sound[2500:4300])) > 5000 and max(map(abs,sound[10600:12200])) > 5000
    assert max(map(abs,sound[6400:8000])) < 150
    assert all(hashlib.sha256(w.read_bytes()).digest() == h for w,h in digests.items())


def test_recorder_error_does_not_hide_voice_error(tmp_path, monkeypatch):
    monkeypatch.setattr(video, "start_scrcpy_record", lambda *a, **k: (_ for _ in ()).throw(OSError("missing scrcpy")))
    args = Namespace(config=Path(__file__).resolve().parents[1]/"configs/device.yaml.example", serial="test", adb="")
    with pytest.raises(ValueError, match="voice error"):
        with video.record_case(args, tmp_path):
            raise ValueError("voice error")
    assert json.loads((tmp_path/"screen/capture-status.json").read_bytes())["status"] == "screen_failed"


def test_packet_clock_uses_visible_packet_and_excludes_header(monkeypatch):
    probe = {"streams":[{"start_time":"0.50"}], "packets":[{"pos":"64","pts_time":"0.50"},
             {"pos":"2048","pts_time":"1.50"}, {"pos":"4096","pts_time":"2.50"}]}
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **k: json.dumps(probe).encode())
    result = video.packet_zero("test.mp4", [(48,1100),(2048,1750),(3000,2400),(5000,3440)], "probe", 1000)
    assert result["estimated_zero_ms"] == 1400 and result["packet_observations"] == 3


def test_unusable_wav_is_reported(tmp_path):
    steps = tmp_path/"turn-2/steps"
    steps.mkdir(parents=True)
    (steps/"microphone.wav").write_bytes(b"")
    tracks, missing = video.wav_tracks(tmp_path, 500)
    assert not tracks and missing[0]["file"] == "turn-2/steps/microphone.wav"
