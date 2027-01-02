"""Local PC capacities and independent desktop / managed Chromium sessions."""

import logging
import os
import shutil
from contextlib import asynccontextmanager, nullcontext
from uuid import uuid4

import psutil

from src.runtime_paths import SOURCE_ROOT
from src.jobs.team_composition import setting
from src.services.local_target.computer import _desktop_session_unavailable
from src.services.turn_context import get_turn_context

from .boundary import _context, bind_resource_context, resource_section
from .command import _call_id

log = logging.getLogger(__name__)


def _browser_available(config):
    worker = SOURCE_ROOT / "apps" / "browser"
    return bool(
        setting(config, "browser_agent.enabled", True)
        and (worker / "worker.mjs").is_file()
        and (worker / "node_modules" / "@jkudish" / "jev-browser").is_dir()
        and shutil.which("node")
    )


def pc_rows(config=None):
    """Discovery samples only. No browser launch or desktop interaction."""
    rows = [
        dict(id="desktop:local", kind="desktop", name="デスクトップ操作",
             mode="exclusive", slots=1, vram_mb=0,
             snapshot={"offline": os.name != "nt" or _desktop_session_unavailable()}),
        dict(id="browser:local", kind="browser", name="管理 Chromium",
             mode="capacity", slots=1, vram_mb=0,
             snapshot={"offline": not _browser_available(config)}),
    ]
    try:
        memory = psutil.virtual_memory()
        total = memory.total // (1024 ** 2)
        free = memory.available // (1024 ** 2)
        if total > 0 and 0 <= free <= total:
            rows.append(dict(
                id="ram:local", kind="ram", name="RAM", mode="capacity",
                slots=total, vram_mb=0, snapshot={"free_slots": free},
            ))
    except (OSError, psutil.Error):
        log.warning("RAM discovery failed", exc_info=True)
    return rows


@asynccontextmanager
async def pc_session(kind, adapter, *, before_start=None, drain=None, session_id=None):
    """Account for one server-local operation, reusing a bound Job lease."""
    turn = get_turn_context()
    context = _context.get()
    if context and turn.user_id and context[0]["owner_user_id"] != str(turn.user_id):
        raise PermissionError("resource owner mismatch")
    attempt_id = None
    if not context and (kind, adapter) == ("browser", "managed_chromium"):
        from src.services.agent_run_service import get_current_agent_run_id
        attempt_id = get_current_agent_run_id() or turn.attempt_id
    binding = nullcontext() if context else bind_resource_context(
        owner_user_id=turn.user_id, agent_id=turn.agent_id, attempt_id=attempt_id,
    )
    call = _call_id.get() or turn.tool_call_id or str(uuid4())
    identity = {"session": session_id or str(uuid4())}
    with binding:
        async with resource_section(
            kind, "local", operation_id=f"{adapter}:{call}", session=True,
            ttl_seconds=1200,
        ) as section:
            if before_start is not None:
                try:
                    await before_start()
                except BaseException:
                    await section.runtime.record_command_not_started(
                        section.request_id, section.owner, section.resource_id,
                    )
                    raise
            await section.begin_operation(adapter=adapter, identity=identity)
            returned = False
            try:
                yield section
                returned = True
            finally:
                # A cancelled desktop await can leave work on the COM thread.
                # A lost browser worker has no such barrier and stays confirming.
                if drain is not None:
                    await drain()
                if returned or drain is not None:
                    await section.finish_operation(adapter=adapter, identity=identity, confirmed=True)
