from __future__ import annotations

import logging
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from src.memory.models import AgentRun
from src.llm.call_observation import MODEL_ID_RE, response_model_sink
from .state import _open_session, _close_session

logger = logging.getLogger(__name__)
BOOT_ID = uuid.uuid4().hex


def _uuid(value):
    try:
        return uuid.UUID(str(value)) if value else None
    except (ValueError, TypeError, AttributeError):
        return None


async def _save(server, run_id, values, *, create):
    session = None
    try:
        session = await _open_session(server)
        if create:
            session.add(AgentRun(id=run_id, **values))
        else:
            row = await session.get(AgentRun, run_id)
            if row is None:
                return
            for key, value in values.items():
                setattr(row, key, value)
        await session.commit()
    except Exception:
        logger.warning("AoiDots inference telemetry could not be saved", exc_info=True)
        if session is not None:
            try:
                await session.rollback()
            except Exception:
                logger.debug("AoiDots telemetry rollback failed", exc_info=True)
    finally:
        if session is not None:
            await _close_session(session)


@asynccontextmanager
async def inference_record(server, *, owner, session_id=None, job_id=None, role, provider, model, effort=None, harness=None, ledger_id=None):
    """Persist metadata only; a telemetry failure must never alter inference routing."""
    started = datetime.now(timezone.utc).replace(tzinfo=None)
    run_id = uuid.uuid4()
    # OpenRouter's routing alias does not identify the model that answered.
    selected_model = None if str(model or "").lower() == "openrouter/free" else model
    await _save(server, run_id, {
        "user_id": str(owner) if owner is not None else None,
        "session_id": None, "job_id": None, "run_type": "aoidots_inference",
        "title": "", "objective": "", "status": "running", "provider": provider, "model": selected_model,
        "route_json": {"effort": effort, "executor": harness,
                       **({"options": {"ledger": {"id": ledger_id, "use": role}}} if ledger_id else {})},
        "run_metadata": {"role": role, "requested_model": model, "session_id": str(_uuid(session_id)) if _uuid(session_id) else None,
                         "job_id": str(_uuid(job_id)) if _uuid(job_id) else None, "boot_id": BOOT_ID,
                         "model_source": "requested_route" if selected_model else "unknown"},
        "created_at": started, "updated_at": started, "started_at": started,
    }, create=True)
    state = {"status": "succeeded", "response_models": set()}
    previous_sink = response_model_sink.get()
    def capture(value):
        if previous_sink is not None:
            try:
                previous_sink(value)
            except Exception:
                logger.debug("previous response model sink failed", exc_info=True)
        if isinstance(value, str) and MODEL_ID_RE.fullmatch(value):
            state["response_models"].add(value)
    token = response_model_sink.set(capture)
    status = "failed"
    failure = None
    try:
        yield state
        status = state["status"]
        if status == "failed":
            failure = "invalid_output"
    except Exception as exc:
        # Record only the existing failure taxonomy, not prompts, errors or secrets.
        try:
            from src.jobs.executors.failure import classify_failure, is_edge_bridge_error
            kind = getattr(exc, "failure", None) or classify_failure(exc)
            if not is_edge_bridge_error(exc):
                failure = getattr(kind, "value", None)
        except Exception:
            pass
        raise
    finally:
        response_model_sink.reset(token)
        ended = datetime.now(timezone.utc).replace(tzinfo=None)
        models = sorted(state["response_models"])
        observed = models[0] if len(models) == 1 else None
        await _save(server, run_id, {
            "status": status, "failure_class": failure, "updated_at": ended, "ended_at": ended,
            "model": None if len(models) > 1 else observed or selected_model,
            "run_metadata": {"role": role, "requested_model": model, "session_id": str(_uuid(session_id)) if _uuid(session_id) else None,
                         "job_id": str(_uuid(job_id)) if _uuid(job_id) else None, "boot_id": BOOT_ID,
                             "provider_response_models": models if len(models) > 1 else [],
                             "model_source": "multiple" if len(models) > 1 else
                             "provider_response" if observed else "requested_route" if selected_model else "unknown"},
        }, create=False)
