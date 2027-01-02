from __future__ import annotations

from src.llm.cli_backends.antigravity import AntigravityCLIBackend
from .native_job import NativeJobExecutor


class AntigravityExecutor(NativeJobExecutor):
    id = 'antigravity'
    backend_class = AntigravityCLIBackend
    quota_scope = 'google:subscription'
    # The backend has no read-only sandbox or controlled add-dir interface.
    supports_sandbox = False
