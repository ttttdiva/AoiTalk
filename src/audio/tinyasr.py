"""TinyASR (Telegram) on the CPU through its official C API.

The library and the model are GPL-3.0-or-later. They are not part of this
repository: ``scripts/prepare_tinyasr.py`` puts them in the folder named by
``AOITALK_TINYASR_DIR``, and nothing here is offered until they are there.
"""

from __future__ import annotations

import ctypes
import gzip
import json
import os
import threading
from pathlib import Path
from typing import Any

import numpy as np

SAMPLE_RATE = 16000
LIBRARY = "tinyasr.dll" if os.name == "nt" else "libtinyasr.so"
MODEL = "ja.tzf.gz"
VAD = "silero_vad.onnx.gz"
WASM = "tinyasr.wasm"
# What a browser needs to recognize on its own.
WEB_FILES = (WASM, MODEL, VAD)
THREADS = 4
# Past 20 s the library cuts by itself, and in Japanese the words around that cut are lost.
PIECE_SECONDS = (6, 14)

_lock = threading.Lock()
_loaded: dict[Path, "TinyAsr"] = {}


def model_dir() -> Path | None:
    configured = os.getenv("AOITALK_TINYASR_DIR", "").strip()
    return Path(configured) if configured else None


def installed(*names: str) -> bool:
    folder = model_dir()
    return folder is not None and all(
        (folder / name).is_file() for name in names or (LIBRARY, *WEB_FILES)
    )


def load() -> "TinyAsr":
    """One model per process, shared by every caller."""
    folder = model_dir()
    if folder is None or not installed(LIBRARY, MODEL, VAD):
        raise RuntimeError("TinyASR is not installed")
    with _lock:
        if folder not in _loaded:
            _loaded[folder] = TinyAsr(folder)
        return _loaded[folder]


def join_words(words: list[dict[str, Any]]) -> str:
    text = ""
    for word in words:
        text += word["text"] if word.get("join") or not text else " " + word["text"]
    return text


def quiet_cut(pcm: np.ndarray) -> int:
    """The middle of the quietest 0.3 s where a piece may end."""
    frame = SAMPLE_RATE // 100
    start, stop = (seconds * SAMPLE_RATE for seconds in PIECE_SECONDS)
    energy = np.square(pcm[start:stop]).reshape(-1, frame).sum(axis=1)
    return start + (int(np.convolve(energy, np.ones(30), "valid").argmin()) + 15) * frame


class TinyAsr:
    def __init__(self, folder: Path):
        lib = ctypes.CDLL(str(folder / LIBRARY))
        pointer, size, text = ctypes.c_void_p, ctypes.c_size_t, ctypes.c_char_p
        for name, result, arguments in (
            ("load", pointer, (text, size, text, size, text, size)),
            ("set_threads", None, (pointer, ctypes.c_uint32)),
            ("session_new", pointer, (pointer, text, pointer, ctypes.c_uint32, ctypes.c_int, text, size)),
            ("session_push", text, (pointer, pointer, size)),
            ("session_finish", text, (pointer,)),
            ("session_free", None, (pointer,)),
            ("file_new", pointer, (pointer, text, ctypes.c_uint32, text, size)),
            ("file_push", None, (pointer, pointer, size)),
            ("file_finish", None, (pointer,)),
            ("file_next", text, (pointer,)),
            ("file_free", None, (pointer,)),
        ):
            function = getattr(lib, "tinyasr_" + name)
            function.restype, function.argtypes = result, arguments
        self._lib = lib
        model = gzip.decompress((folder / MODEL).read_bytes())
        vad = gzip.decompress((folder / VAD).read_bytes())
        self._models = self._create(lib.tinyasr_load, model, len(model), vad, len(vad))
        lib.tinyasr_set_threads(self._models, THREADS)

    @staticmethod
    def _create(function: Any, *arguments: Any) -> int:
        error = ctypes.create_string_buffer(512)
        handle = function(*arguments, error, len(error))
        if not handle:
            raise RuntimeError("TinyASR: " + error.value.decode("utf-8", "replace"))
        return handle

    def transcribe(self, pcm: np.ndarray) -> list[dict[str, Any]]:
        """Full-context pass over a finished recording: words with their times."""
        words: list[dict[str, Any]] = []
        start = 0
        while start < len(pcm):
            rest = pcm[start:]
            part = rest[: quiet_cut(rest)] if len(rest) > PIECE_SECONDS[1] * SAMPLE_RATE else rest
            for index, word in enumerate(self._piece(np.ascontiguousarray(part, np.float32))):
                times = {key: word[key] + start / SAMPLE_RATE for key in ("start", "end") if key in word}
                words.append({**word, **times, "join": word.get("join", False) or index == 0})
            start += len(part)
        return words

    def _piece(self, pcm: np.ndarray) -> list[dict[str, Any]]:
        lib = self._lib
        file = self._create(lib.tinyasr_file_new, self._models, b"ja", 0)
        words: list[dict[str, Any]] = []
        try:
            lib.tinyasr_file_push(file, pcm.ctypes.data, len(pcm))
            lib.tinyasr_file_finish(file)
            while (found := lib.tinyasr_file_next(file)) is not None:
                words += json.loads(found)
        finally:
            lib.tinyasr_file_free(file)
        return words

    def session(self) -> "TinyAsrSession":
        return TinyAsrSession(self)


class TinyAsrSession:
    """Live audio. Each call returns the events described in ``tinyasr.h``."""

    def __init__(self, engine: TinyAsr):
        self._lib = engine._lib
        self._session: int | None = engine._create(
            self._lib.tinyasr_session_new, engine._models, b"ja", None, 0, 0
        )

    def push(self, pcm: np.ndarray) -> list[dict[str, Any]]:
        part = np.ascontiguousarray(pcm, np.float32)
        return json.loads(self._lib.tinyasr_session_push(self._session, part.ctypes.data, len(part)) or b"[]")

    def finish(self) -> list[dict[str, Any]]:
        if self._session is None:
            return []
        events = json.loads(self._lib.tinyasr_session_finish(self._session) or b"[]")
        self.close()
        return events

    def close(self) -> None:
        if self._session is not None:
            self._lib.tinyasr_session_free(self._session)
            self._session = None

    def __del__(self) -> None:
        self.close()
