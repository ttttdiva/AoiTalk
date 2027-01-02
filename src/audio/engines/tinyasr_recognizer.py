"""TinyASR recognition: Japanese on the CPU, live or from a finished recording."""

from __future__ import annotations

import re
from typing import Any, Dict, Generator, Optional, Tuple

import numpy as np

from .. import tinyasr
from ..base import SpeechRecognizerInterface


class TinyAsrRecognizer(SpeechRecognizerInterface):
    def __init__(self, config: Dict[str, Any] = None):
        self.config = config or {}
        self._engine = tinyasr.load()
        self._session: tinyasr.TinyAsrSession | None = None

    @staticmethod
    def _samples(audio_data: bytes, sample_rate: int, channels: int, sample_width: int) -> np.ndarray:
        if sample_width != 2:
            raise ValueError("TinyASR needs 16-bit audio")
        pcm = np.frombuffer(audio_data, np.int16).astype(np.float32) / 32768
        if channels > 1:
            pcm = pcm.reshape(-1, channels).mean(axis=1)
        if sample_rate != tinyasr.SAMPLE_RATE:
            length = round(len(pcm) * tinyasr.SAMPLE_RATE / sample_rate)
            pcm = np.interp(np.linspace(0, len(pcm), length, endpoint=False), np.arange(len(pcm)), pcm)
        return pcm

    def recognize(
        self,
        audio_data: bytes,
        sample_rate: int = 16000,
        channels: int = 1,
        sample_width: int = 2,
        language: str = None,
        prompt: Optional[str] = None,
    ) -> Optional[str]:
        pcm = self._samples(audio_data, sample_rate, channels, sample_width)
        return tinyasr.join_words(self._engine.transcribe(pcm)) or None

    def start_stream(self) -> None:
        if self._session is not None:
            self._session.close()
        self._session = self._engine.session()

    @staticmethod
    def _committed(events: list[dict[str, Any]]) -> str:
        words = [word for event in events if event["type"] == "commit" for word in event["words"]]
        # A live sentence can end in both the model's own mark and an added period.
        return re.sub(r"(?<=[。！？])\.", "", tinyasr.join_words(words))

    def process_audio_chunk(
        self, audio_data: bytes, sample_rate: int = 16000, channels: int = 1, sample_width: int = 2
    ) -> Generator[Tuple[bool, Optional[str]], None, None]:
        if self._session is None:
            self.start_stream()
        events = self._session.push(self._samples(audio_data, sample_rate, channels, sample_width))
        if text := self._committed(events):
            yield True, text
        for event in events:
            if event["type"] == "partial" and (words := event["open"] + event["tail"]):
                yield False, tinyasr.join_words(words)

    def finish_stream(self) -> Optional[str]:
        if self._session is None:
            return None
        events, self._session = self._session.finish(), None
        return self._committed(events) or None

    def configure(self, config: Dict[str, Any]) -> None:
        self.config.update(config)

    def get_engine_info(self) -> Dict[str, Any]:
        return {"engine": "tinyasr", "model": tinyasr.MODEL, "language": "ja", "device": "cpu"}
