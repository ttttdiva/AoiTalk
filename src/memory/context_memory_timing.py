"""Per-retrieval elapsed time without recording memory content."""

from contextvars import ContextVar
from time import perf_counter


class RetrievalTiming:
    def __init__(self):
        self.started = perf_counter()
        self.embedding_failed = False
        self.stage = "other"
        self.stage_started = self.started
        self.elapsed = {"embedding": 0.0, "database": 0.0, "other": 0.0}

    def switch(self, stage):
        now = perf_counter()
        self.elapsed[self.stage] += now - self.stage_started
        self.stage = stage
        self.stage_started = now

    def snapshot(self):
        result = self.elapsed.copy()
        result[self.stage] += perf_counter() - self.stage_started
        return result


current_timing = ContextVar("context_memory_timing", default=None)
skip_embedding = ContextVar("context_memory_skip_embedding", default=False)


def switch(stage):
    timing = current_timing.get()
    if timing is not None:
        timing.switch(stage)
