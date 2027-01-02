"""Vocabulary and plumbing for "what is this acquisition waiting for?".

The coordinator tracks a *phase* for every acquisition it owns, the client
polls it while ``/v1/acquire`` is blocked, and UI layers turn it into one
sentence. Everything here is import-light (no AoiTalk DB, no service_manager)
so the broker, the client, the engine and the API routes can share it.

``PROTOCOL_VERSION`` stays 1: phases are additive fields on status rows that
older readers ignore.
"""
from __future__ import annotations

from contextlib import contextmanager
import contextvars
import logging
import math

log = logging.getLogger(__name__)

# Waiting for another acquisition (or a stop) that holds the lifecycle lock.
PHASE_QUEUED = "queued"
# Reading the frozen settings and building the launch plan.
PHASE_PREPARING = "preparing"
# Verifying the pinned source tree / engine right before a process is spawned.
PHASE_VERIFYING = "verifying"
# Stopping the previous incarnation before a replacement may start.
PHASE_STOPPING = "stopping"
# Spawning the worker process and waiting for it to listen.
PHASE_STARTING = "starting"
# The worker is running and is loading model weights.
PHASE_LOADING = "loading"
# Taking the consumer / generation lease.
PHASE_LEASING = "leasing"

PHASE_LABELS = {
    PHASE_QUEUED: "他のモデル操作の完了待ち",
    PHASE_PREPARING: "設定確認",
    PHASE_VERIFYING: "ソース検証",
    PHASE_STOPPING: "旧モデル停止",
    PHASE_STARTING: "プロセス起動",
    PHASE_LOADING: "モデル読み込み",
    PHASE_LEASING: "リース取得",
}

STATUS_PREPARING = "local_runtime_preparing"
STATUS_READY = "local_runtime_ready"
READY_MESSAGE = "応答を生成しています"


def phase_label(phase):
    """Japanese name of a phase, or ``None`` for an unknown one."""
    return PHASE_LABELS.get(phase) if isinstance(phase, str) else None


def whole_seconds(value):
    """A non-negative integer second count, or ``None`` when ``value`` is not one."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value < 0:
        return None
    return int(value)


def blocker_summary(blocked_by):
    """Validated view of the broker's ``blocked_by`` field, or ``None``.

    A queued acquisition waits for the single owner of the lifecycle lock: another
    acquisition (``op="acquire"``) or an idle stop (``op="stop"``). The owner's
    phase and how long it has been in it say what the wait is really spent on
    (``same_profile``: the owner prepares the very model this acquisition wants)."""
    if not isinstance(blocked_by, dict):
        return None
    phase = blocked_by.get("phase")
    if phase == PHASE_QUEUED or phase_label(phase) is None:
        return None
    return {
        "phase": phase,
        "phase_elapsed_s": blocked_by.get("phase_elapsed_s"),
        "same_profile": blocked_by.get("same_profile") is True,
    }


def effective_phase(phase, blocked_by=None):
    """The phase to show: a wait behind the *same model's* own preparation is that preparation."""
    held = blocker_summary(blocked_by) if phase == PHASE_QUEUED else None
    if held is not None and held["same_profile"]:
        return held["phase"]
    return phase


def effective_phase_elapsed(phase, elapsed_s, blocked_by=None):
    """Seconds in :func:`effective_phase` (the owner's age when the wait is that model's own start)."""
    held = blocker_summary(blocked_by) if phase == PHASE_QUEUED else None
    if held is not None and held["same_profile"]:
        return held["phase_elapsed_s"]
    return elapsed_s


def acquisition_message(phase, elapsed_s=None, blocked_by=None):
    """One sentence for a waiting user, e.g. ``ローカルモデルを準備中（ソース検証 42秒）``.

    ``elapsed_s`` is the time spent in ``phase``. An unknown phase yields the
    generic sentence so a newer broker never produces a broken label.

    ``blocked_by`` (only meaningful for the ``queued`` phase) names what the lifecycle
    lock is busy with. Behind the same model's own cold start the sentence is that
    start's phase and age (``モデル読み込み 98秒``); behind another model's operation it
    says so (``他のモデルの旧モデル停止を待機 12秒``) instead of the bare queue wait."""
    held = blocker_summary(blocked_by) if phase == PHASE_QUEUED else None
    if held is not None:
        if held["same_profile"]:
            return acquisition_message(held["phase"], held["phase_elapsed_s"])
        held_label = phase_label(held["phase"])
        seconds = whole_seconds(elapsed_s)
        if seconds:
            return f"ローカルモデルを準備中（他のモデルの{held_label}を待機 {seconds}秒）"
        return f"ローカルモデルを準備中（他のモデルの{held_label}を待機）"
    label = phase_label(phase)
    seconds = whole_seconds(elapsed_s)
    if label is None:
        return "ローカルモデルを準備中"
    if seconds:
        return f"ローカルモデルを準備中（{label} {seconds}秒）"
    return f"ローカルモデルを準備中（{label}）"


_PHASE_REPORTER = contextvars.ContextVar("aoitalk_shared_runtime_phase_reporter", default=None)


@contextmanager
def phase_reporter(callback):
    """Route :func:`report_phase` calls made by the enclosed code to ``callback``.

    The coordinator wraps the work of one acquisition in this; the lifecycle
    code underneath (which knows when it is verifying, spawning or loading)
    reports without knowing about the broker."""
    token = _PHASE_REPORTER.set(callback)
    try:
        yield
    finally:
        _PHASE_REPORTER.reset(token)


def report_phase(phase):
    """Tell the coordinator the current acquisition entered ``phase`` (no-op elsewhere)."""
    reporter = _PHASE_REPORTER.get()
    if reporter is None:
        return
    try:
        reporter(phase)
    except Exception:
        # Progress is diagnostic only; it must never change a lifecycle outcome.
        log.debug("Acquisition phase report failed", exc_info=True)
