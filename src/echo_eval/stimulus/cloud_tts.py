"""Ask the local task Agent to fetch the current case's prebuilt speech."""
from __future__ import annotations

import json
import os
from collections.abc import Iterable
from functools import lru_cache
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from echo_eval.stimulus.tts_library import (
    INDEX_NAME,
    find_index_entry,
    library_file_path,
    load_index,
    resolve_library_root,
    voice_profile,
)


class CloudTtsLibrary:
    def __init__(self, root: Path, endpoint: str, token: str):
        self.root = root
        self.endpoint = endpoint
        self.token = token
        self.opener = build_opener(ProxyHandler({}))
        self._index = None
        self._missing: set[str] = set()
        self._fetch_failed = False

    def _ensure_file(self, name: str) -> bool:
        name = name.replace("\\", "/")
        target = library_file_path(self.root, name)
        if target is None:
            return False
        if target.is_file():
            return True
        if self._fetch_failed or name in self._missing:
            return False
        request = Request(
            self.endpoint, data=json.dumps({"name": name}, ensure_ascii=False).encode("utf-8"),
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with self.opener.open(request, timeout=40):
                return target.is_file()
        except HTTPError as error:
            error.close()
            if error.code == 404:
                self._missing.add(name)
                return False
            detail = f"HTTP {error.code}"
        except OSError as error:
            detail = type(error).__name__
        self._fetch_failed = True
        print(
            f"[echo-eval][warn] 预合成语音同步未完成（{detail}），使用已缓存语音或实时合成",
            flush=True,
        )
        return False

    def prepare(
        self, case_id: str, steps: Iterable[tuple[int, str]], *, backend: str, voice: str,
        retry_after_failure: bool = True,
    ) -> None:
        if retry_after_failure:
            self._fetch_failed = False
        if self._index is None:
            if not self._ensure_file(INDEX_NAME):
                return
            self._index = load_index(self.root)
        profile = voice_profile(backend, voice)
        for step_index, text in steps:
            find_index_entry(
                self._index, case_id=case_id, step_index=step_index, text=text, profile=profile,
                available=self._ensure_file,
            )


@lru_cache(maxsize=1)
def _task_library(root: Path, endpoint: str, token: str) -> CloudTtsLibrary:
    return CloudTtsLibrary(root, endpoint, token)


def task_tts_library(library_dir: str) -> CloudTtsLibrary | None:
    endpoint = os.environ.get("ECHO_EVAL_TTS_FETCH_URL")
    token = os.environ.get("ECHO_EVAL_TTS_FETCH_TOKEN")
    if not endpoint or not token or not library_dir:
        return None
    try:
        address = urlsplit(endpoint)
        port = address.port
    except ValueError:
        return None
    if address.scheme != "http" or address.hostname != "127.0.0.1" or not port or address.username is not None:
        return None
    return _task_library(resolve_library_root(library_dir), endpoint, token)
