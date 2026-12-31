"""Turn-local checkpoints. Never resend an unresolved paid request on restart."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar


# Scoped to a single synchronous evaluation. Parallel workers and tests never
# inherit another turn's destination, model settings or input.
current = ContextVar("dialogue_request", default=None)
FIELDS = ("text", "transcription", "transcript_content", "mos", "segment_mos")


@contextmanager
def tracking(journal):
    token = current.set(journal)
    try:
        yield
    finally:
        current.reset(token)


def restore(cache):
    """Retain unvisited successes across another interrupted recovery pass."""
    saved = cache.get("resume_cache")
    if not isinstance(saved, dict):
        return cache
    return {**{k: saved[k] for k in FIELDS if k in saved}, **cache}


class Journal:
    def __init__(self, path, record, old, write, *, original=None, retry=False):
        self.path, self.record, self.old = path, record, old
        self.write, self.original, self.retry = write, original, retry
        self.pending = {}
        self.reused = set()

    def begin(self, name, fingerprint):
        # The marker contains no model credentials, prompts or audio. It
        # survives a forced exit between submission and the atomic result write.
        marker = self.path.parent / f".request-{name}-{fingerprint}.json"
        if not self.retry and (marker.exists() or (
                self.original is not None and (self.original / marker.name).exists())):
            return False
        self.write(marker, dict(metric=name, fingerprint=fingerprint))
        self.pending[name] = marker
        return True

    def save(self, *, final=False):
        if self.reused:
            self.record["metric_reused"] = sorted(self.reused)
        payload = self.record
        if not final:
            keep = {k: self.old[k] for k in FIELDS if k not in self.record and k in self.old}
            payload = dict(self.record, in_progress=True, resume_cache=keep)
        self.write(self.path, payload)
        for name, marker in list(self.pending.items()):
            item = self.record if name == "e2e_mos" else self.record.get(name)
            if (isinstance(item, dict) and item.get("error_code") != "outcome_unknown"
                    and item.get("status") in ("scored", "skipped", "error", "unsupported_audio")):
                marker.unlink(missing_ok=True)
                del self.pending[name]
