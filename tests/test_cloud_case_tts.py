import json
from contextlib import nullcontext
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError, URLError

from echo_eval.stimulus import tts
from echo_eval.stimulus.cloud_tts import CloudTtsLibrary
from echo_eval.stimulus.tts_library import entry_key, text_hash, voice_profile

PROFILE = voice_profile("edge", "chosen")


def entry(case: str, step: int, text: str, path: str, profile: str = PROFILE):
    return {
        "key": entry_key(case_id=case, step_index=step, text=text, profile=profile),
        "case_id": case,
        "step_index": step,
        "voice_profile": profile,
        "text_hash": text_hash(text),
        "rel_path": path,
        "synth_backend": "edge",
    }


class RelayFixture:
    def __init__(self, root, entries, missing=(), unavailable=()):
        self.root = root
        self.entries = entries
        self.missing = set(missing)
        self.unavailable = set(unavailable)
        self.requests = []

    def open(self, request, timeout):
        assert request.method == "POST"
        assert request.get_header("Authorization") == "Bearer task-test"
        assert timeout > 0
        name = json.loads(request.data)["name"]
        self.requests.append(name)
        if name in self.missing:
            # Model an empty but closeable HTTP response on Python 3.9 too.
            raise HTTPError(request.full_url, 404, "missing", {}, BytesIO())
        if name in self.unavailable:
            raise URLError("test disconnect")
        out = self.root / name
        out.parent.mkdir(exist_ok=True, parents=True)
        if name == "index.json":
            out.write_text(json.dumps({"entries": self.entries}), encoding="utf-8")
        else:
            tts._write_silence_wav(out)
        return nullcontext()


def test_sync_fetches_only_selected_case_utterances_and_reuses_cached_wavs(tmp_path):
    root = tmp_path / "library"
    resolver = CloudTtsLibrary(root, "http://127.0.0.1:12345/tts", "task-test")
    relay = RelayFixture(root, [
        entry("other", 1, "first", "cache/duplicate.wav"),
        entry("current", 1, "first", "cache/exact.wav"),
        entry("current", 2, "second", "cache/wrong-voice.wav", voice_profile("edge", "other")),
        entry("shared", 8, "second", r"cache\fallback.wav"),
        entry("another-case", 3, "unrelated", "cache/unrelated.wav"),
        entry("future", 1, "later", "cache/future.wav"),
    ])
    resolver.opener = relay

    resolver.prepare("current", [(1, "first"), (2, "second")], backend="edge", voice="chosen")
    assert relay.requests == ["index.json", "cache/exact.wav", "cache/fallback.wav"]

    for i, text in enumerate(("first", "second"), 1):
        output = tmp_path / f"step_{i}.wav"
        result = tts.synthesize_with_library(
            text, output, library_dir=str(root),
            case_id="current", step_index=i, backend="edge", voice="chosen",
        )
        assert result.backend == "library"
        assert Path(result.path).is_file()

    resolver.prepare("following", [(1, "second")], backend="edge", voice="chosen")
    assert relay.requests == ["index.json", "cache/exact.wav", "cache/fallback.wav"]
    resolver.prepare("future", [(1, "later")], backend="edge", voice="chosen")
    assert relay.requests[-1] == "cache/future.wav"


def test_missing_wav_falls_back_to_normal_synthesis_and_is_not_downloaded_twice(tmp_path, monkeypatch):
    root = tmp_path / "library"
    resolver = CloudTtsLibrary(root, "http://127.0.0.1:12345/tts", "task-test")
    relay = RelayFixture(root, [entry("case", 1, "command", "missing.wav")], missing={"missing.wav"})
    resolver.opener = relay
    resolver.prepare("case", [(1, "command")], backend="edge", voice="chosen")
    resolver.prepare("case", [(1, "command")], backend="edge", voice="chosen")
    assert relay.requests == ["index.json", "missing.wav"]

    fallback_calls = []

    def synthesize(text, _output, **kwargs):
        fallback_calls.append((text, kwargs["voice"]))
        return "live synthesis"

    monkeypatch.setattr(tts, "synthesize", synthesize)
    assert tts.synthesize_with_library(
        "command", tmp_path / "case.wav",
        library_dir=str(root), case_id="case", step_index=1, voice="chosen",
    ) == "live synthesis"
    assert fallback_calls == [("command", "chosen")]


def test_connection_error_skips_remaining_remote_fetches_for_that_case(tmp_path):
    root = tmp_path / "library"
    resolver = CloudTtsLibrary(root, "http://127.0.0.1:12345/tts", "task-test")
    relay = RelayFixture(root, [
        entry("case", 1, "first", "first.wav"),
        entry("case", 2, "second", "second.wav"),
        entry("_wake_", 0, "wake", "wake.wav"),
    ], unavailable={"first.wav"})
    resolver.opener = relay

    resolver.prepare("case", [(1, "first"), (2, "second")], backend="edge", voice="chosen")
    resolver.prepare("_wake_", [(0, "wake")], backend="edge", voice="chosen", retry_after_failure=False)
    assert relay.requests == ["index.json", "first.wav"]

    relay.unavailable.clear()
    resolver.prepare("case", [(1, "first"), (2, "second")], backend="edge", voice="chosen")
    assert relay.requests[-2:] == ["first.wav", "second.wav"]
