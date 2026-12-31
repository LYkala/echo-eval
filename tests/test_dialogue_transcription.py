"""Exercise both local subprocess contracts with generated PCM, never a real model."""
import copy
import json
import os
import subprocess
from pathlib import Path

import pytest

from echo_eval.judge import dialogue_transcription as tx
from echo_eval.judge.dialogue_evidence import scored_clip
from echo_eval.judge.dialogue_timing import turn_timing
from test_dialogue_acoustic import _capture


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    for name in ("ECHO_EVAL_REPLY_RECOGNIZER", "ECHO_EVAL_REPLY_WHISPER_MODEL",
                 "ECHO_EVAL_REPLY_RECOGNIZER_REVISION"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture()
def sample(tmp_path):
    meta = _capture(tmp_path)
    timing = turn_timing(tmp_path, meta, [])
    wav, info = scored_clip(tmp_path, meta, timing)
    return wav, meta, dict(played=True, reply="", timing=timing, mos=info)


def plugin(tmp_path, monkeypatch, script):
    program = tmp_path / "local recognizer.py"
    program.write_text(script, encoding="utf-8")
    monkeypatch.setenv("ECHO_EVAL_REPLY_RECOGNIZER", str(program))
    return tx.configured()


def test_default_off_even_with_executable_in_job(sample):
    wav, meta, row = sample
    meta.update(ECHO_EVAL_REPLY_RECOGNIZER="ignored", recognizer="ignored")
    assert tx.configured() is None
    assert tx.transcribe(None, wav, meta, row)["status"] == "skipped"


def test_local_stdin_only_audio_and_bounded_fingerprint_cache(sample, tmp_path, monkeypatch):
    monkeypatch.setenv("ECHO_EVAL_AGENT_TOKEN", "private")
    monkeypatch.setenv("OPENAI_API_KEY", "private")
    engine = plugin(tmp_path, monkeypatch, """
import os, sys, json
data = sys.stdin.buffer.read()
assert data.startswith(b'RIFF') and len(sys.argv) == 1
assert not any(key in os.environ for key in ['OPENAI_API_KEY','ECHO_EVAL_AGENT_TOKEN','ECHO_EVAL_REPLY_RECOGNIZER'])
print(json.dumps({'text': '  你好\\n 今天   天晴  '}))
""")
    before = copy.deepcopy(sample)
    first = tx.transcribe(engine, *sample)
    assert first["status"] == "transcribed" and first["source"] == "local_recognizer"
    assert first["text"] == "你好 今天 天晴" and not first["reused"]
    assert sample == before and str(tmp_path) not in str(first)
    cache = (None, dict(first, text="\0"), first)
    hits = []
    monkeypatch.setattr(tx, "_recognize", lambda engine, wav: hits.append(len(wav)) or "new")
    second = tx.transcribe(engine, *sample, previous=cache)
    assert second == dict(first, reused=True) and hits == []
    wav, meta, row = sample
    changed = wav[:-1] + bytes([wav[-1] ^ 1])
    assert tx.transcribe(engine, changed, meta, row, cache)["text"] == "new"
    monkeypatch.setenv("ECHO_EVAL_REPLY_RECOGNIZER_REVISION", "model-update")
    assert tx.transcribe(tx.configured(), *sample, cache)["text"] == "new"
    assert tx.transcribe(engine, *sample, (dict(first, status="error"),))["text"] == "new"
    assert len(hits) == 3


def test_whisper_cli_uses_disposable_audio_and_rejects_stale_model(sample, tmp_path, monkeypatch):
    model = tmp_path / "model.bin"
    model.write_bytes(b"v1")
    monkeypatch.setenv("ECHO_EVAL_REPLY_WHISPER_MODEL", str(model))
    engine = plugin(tmp_path, monkeypatch, """
import sys
from pathlib import Path
assert sys.argv[1:] == ['-m',sys.argv[2],'-l','auto','-f','reply.wav','-otxt','-of','result']
assert Path('reply.wav').read_bytes().startswith(b'RIFF')
Path(sys.argv[2]).with_suffix('.tmpdir').write_text(str(Path.cwd()),encoding='utf-8')
Path('result.txt').write_text('外部转写',encoding='utf-8')
print('ignored output')
""")
    first = tx.transcribe(engine, *sample)
    assert first["status"] == "transcribed" and first["text"] == "外部转写"
    assert not Path(model.with_suffix(".tmpdir").read_text(encoding="utf-8")).exists()
    model.write_bytes(b"new-model")
    assert tx.transcribe(engine, *sample, (first,))["status"] == "configuration_error"
    second = tx.transcribe(tx.configured(), *sample, (first,))
    assert second["fingerprint"] != first["fingerprint"] and not second["reused"]


@pytest.mark.parametrize("change", [
    {"context_reset_at": 1}, {"planned_interruption": True}, {"reply_interrupted": True},
    {"attribution": {"reply_source_turns": [1]}}, {"attribution": {"status": "review"}},
    {"match_status": "ambiguous"}, {"question_playback_completed": False},
    {"recording_end_reason": "playback_timeout"}, {"barge": {"outcome": "ok"}},
    {"attribution": {"outputs": [{"source_turn": 2}]}}, {"noise_mix": {"snrDb": 10}},
])
def test_invalid_window_never_launches(sample, change):
    wav, meta, row = sample
    assert tx.transcribe(object(), wav, dict(meta, **change), row)["status"] == "skipped"


def test_require_complete_aligned_clip_and_missing_reply(sample):
    wav, meta, row = sample
    for update in (dict(reply="已归属回复"), dict(played=False), dict(interrupted_caption="打断"),
                   dict(text_evidence=dict(eligible=True)), dict(timing={}),
                   dict(mos=dict(row["mos"], clip="segment.wav")),
                   dict(mos=dict(row["mos"], eligible=True)), dict(mos=dict(row["mos"], end_ms=1))):
        assert tx.transcribe(object(), wav, meta, dict(row, **update))["status"] == "skipped"
    for audio in (b"", None, wav[:-5], wav[:44] + b"\0" * (len(wav)-44)):
        assert tx.transcribe(object(), audio, meta, row)["status"] == "skipped"


def test_confirmed_output_without_acoustic_clip(sample, tmp_path, monkeypatch):
    engine = plugin(tmp_path, monkeypatch, """print('{"text":"hello"}')""")
    wav, meta, row = sample
    row["timing"].pop("acoustic_clip_ready")
    meta.update(playback_end_confirmed=True, tts_first_output=True, match_status="matched")
    assert tx.transcribe(engine, wav, meta, row)["text"] == "hello"


@pytest.mark.parametrize("script,status", [
    ("raise RuntimeError('secret')", "error"), ("print('secret')", "error"),
    ("""print('{"text":"secret","key":"private"}')""", "error"),
    ("""print('{"text":" "}')""", "skipped"), ("""print('{"text":"[BLANK_AUDIO]"}')""", "skipped"),
    ("print('x'*40000)", "error"),
    ("import json;print(json.dumps({'text':'x'*4100}))", "error"),
])
def test_child_failures_do_not_disclose_content(sample, tmp_path, monkeypatch, script, status):
    engine = plugin(tmp_path, monkeypatch, script)
    result = tx.transcribe(engine, *sample)
    assert result["status"] == status and "text" not in result
    assert all(token not in str(result) for token in ("secret", "private", str(tmp_path)))


def test_bad_configuration_and_timeout_are_isolated(sample, tmp_path, monkeypatch):
    for path in ("relative", r"\\server\share\program.exe", str(tmp_path / "absent.exe")):
        monkeypatch.setenv("ECHO_EVAL_REPLY_RECOGNIZER", path)
        assert tx.transcribe(tx.configured(), *sample)["status"] == "configuration_error"
    engine = plugin(tmp_path, monkeypatch, "pass")

    def timeout(*args, **kwargs):
        assert not kwargs["shell"] and 0 < kwargs["timeout"] <= 30
        raise subprocess.TimeoutExpired(["secret"], 1)

    monkeypatch.setattr(subprocess, "run", timeout)
    result = tx.transcribe(engine, *sample)
    assert result["status"] == "error" and "超时" in result["reason"] and "secret" not in str(result)


def test_audio_manifest_explicit_transcription_never_invokes_grader(tmp_path, monkeypatch):
    from echo_eval.judge import dialogue_audio_batch, dialogue_quality
    from test_dialogue_audio_batch import _row, _save, _result

    def unexpected(*args, **kwargs):
        pytest.fail("offline transcription must not invoke a grading model")

    monkeypatch.setattr(dialogue_quality, "configured", unexpected)
    monkeypatch.setattr(dialogue_quality, "evaluate_metric", unexpected)
    monkeypatch.setenv("ECHO_EVAL_SCORE_LOCAL_REPLY", "1")
    plugin(tmp_path, monkeypatch, """print('{"text":"local answer"}')""")
    source = tmp_path / "captures"
    _save(source, [_row(source, 1, mixed=True), _row(source, 2, mixed=True, response="two")])
    baseline, enabled = tmp_path / "baseline", tmp_path / "enabled"
    dialogue_audio_batch.score_audio_batch(source, baseline)
    assert "transcription" not in _result(baseline, 1)
    dialogue_audio_batch.main([str(source), str(enabled), "--transcribe"])
    whole = _result(enabled, 1)
    assert whole["transcription"]["text"] == "local answer"
    assert whole["reply"] == "" and whole["asr"]["status"] == "skipped"
    assert "qa" not in whole and "transcript_content" not in whole
    assert whole["timing"] == _result(baseline, 1)["timing"]
    segment = _result(enabled, 2)
    assert segment["segment_mos"]["eligible"] and "transcription" not in segment
    assert not list(enabled.rglob("*.wav"))


def test_builtin_mode_is_explicit_and_incompatible_with_whisper_model(sample, monkeypatch, tmp_path):
    monkeypatch.setenv("ECHO_EVAL_REPLY_RECOGNIZER", "windows-zh")
    model = tmp_path / "model.bin"
    model.write_bytes(b"unrelated")
    monkeypatch.setenv("ECHO_EVAL_REPLY_WHISPER_MODEL", str(model))
    engine = tx.configured()
    assert engine.windows_zh and engine.program.name == "powershell.exe"
    result = tx.transcribe(engine, *sample)
    assert result["status"] == "configuration_error"
    assert result["engine"] == "windows-zh" and str(tmp_path) not in str(result)


def test_windows_program_uses_only_constant_script_and_wav_stdin(sample, monkeypatch, tmp_path):
    wav, meta, row = sample
    meta.update(recognizer="from-task", question="from-task", executable="from-task")
    row.update(question="from-task")
    monkeypatch.setenv("ECHO_EVAL_REPLY_RECOGNIZER", "windows-zh")
    monkeypatch.setenv("ECHO_EVAL_AGENT_TOKEN", "private")
    monkeypatch.setattr(tx.Recognizer, "fingerprint", lambda *_: "stub")
    monkeypatch.setattr(tx.tempfile, "tempdir", str(tmp_path))

    def native(args, **options):
        assert args[1:] == ["-NoLogo", "-NoProfile", "-NonInteractive", "-Command", tx.WINDOWS_ZH]
        assert options["input"] == wav and options["shell"] is False
        assert "from-task" not in str(args) and "private" not in str(options["env"])
        assert "SetInputToWaveStream" in args[-1] and "SetInputToDefaultAudioDevice" not in args[-1]
        assert os.listdir(options["cwd"]) == []
        options["stdout"].write(json.dumps(dict(text="今天晴天"), ensure_ascii=False).encode("utf-8"))

    monkeypatch.setattr(tx.subprocess, "run", native)
    result = tx.transcribe(tx.configured(), wav, meta, row)
    assert result["status"] == "transcribed" and result["text"] == "今天晴天"
    assert result["source"] == "local_recognizer" and result["engine"] == "windows-zh"


def test_missing_windows_language_pack_is_a_configuration_issue(sample, monkeypatch):
    monkeypatch.setenv("ECHO_EVAL_REPLY_RECOGNIZER", "windows-zh")
    monkeypatch.setattr(tx.Recognizer, "fingerprint", lambda *_: "stub")

    def missing(*args, **options):
        raise subprocess.CalledProcessError(44, ["secret"])

    monkeypatch.setattr(tx.subprocess, "run", missing)
    result = tx.transcribe(tx.configured(), *sample)
    assert result["status"] == "configuration_error" and "简体中文" in result["reason"]
    assert "secret" not in str(result)
