"""Direct, bounded automation execution independent of Job/Step/Attempt.

Procedures are server-registered capabilities, not shell commands supplied by
an LLM. AI steps are single text-generation calls with no tools or planner.
"""
from __future__ import annotations

from src import feature_modules

import asyncio
import json
import logging
import os
import sys
import subprocess
import tempfile
from time import monotonic
from dataclasses import dataclass
from contextvars import ContextVar
from collections.abc import Awaitable, Callable

from src.runtime_paths import HOME_ROOT, SOURCE_ROOT
from .. import aoidots_speed
from ..model_fallback import MODEL_ATTEMPT_SECONDS
from .schemas import AutomationStep

logger = logging.getLogger(__name__)


class DirectExecutionError(RuntimeError):
    retryable = False

    def __init__(self, code):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class DirectContext:
    owner: str
    run_id: str
    definition_id: str
    project_id: str | None
    agent_id: str
    goal: str
    source: str
    facts: dict
    reserve_attempt: Callable[[float], Awaitable[None]] | None = None


# Only explicitly registered, owner-authorized functions can run. The names
# below are part of the public definition contract; internal system handlers
# are not callable just by guessing a name.
SCRIPT_ROOT = SOURCE_ROOT / "scripts" / "automations"


def _script_entry(parameters):
    script_id = parameters.get("script_id")
    if not isinstance(script_id, str) or not script_id or len(script_id) > 120:
        raise DirectExecutionError("automation_script_id_required")
    if set(parameters) - {"script_id", "input"} or not isinstance(parameters.get("input", {}), dict):
        raise DirectExecutionError("automation_script_parameters_invalid")
    try:
        manifest = json.loads((SCRIPT_ROOT / "manifest.json").read_text(encoding="utf-8"))
        entry = manifest[script_id]
        root = SCRIPT_ROOT.resolve()
        path = (root / entry["file"]).resolve(strict=True)
        if not path.is_file() or not path.is_relative_to(root) or path.suffix.lower() not in {".py", ".ps1"}:
            raise ValueError()
        timeout = min(120, max(1, int(entry.get("timeout_seconds", 60))))
        return path, timeout
    except (OSError, ValueError, TypeError, KeyError):
        raise DirectExecutionError("automation_script_unavailable") from None


async def run_registered_script(runtime, ctx, parameters, previous):
    from src.memory.models import User
    from uuid import UUID
    async with await runtime._session() as session:
        user = await session.get(User, UUID(ctx.owner))
        if user is None or not user.is_active or user.role != "admin":
            raise DirectExecutionError("automation_script_admin_required")
    path, timeout = _script_entry(parameters)
    # Manifest entries are trusted installed code; never execute inline model
    # code, shell expressions, downloaded scripts, or arbitrary host paths.
    if path.suffix.lower() == ".py":
        command = [sys.executable, "-I", str(path)]
    else:
        command = ["powershell.exe", "-NoProfile", "-NonInteractive", "-File", str(path)]
    payload = json.dumps({"run_id": ctx.run_id, "input": parameters.get("input", {}),
                          "previous": previous}, ensure_ascii=False).encode("utf-8")
    if len(payload) > 100000:
        raise DirectExecutionError("automation_input_too_large")
    # Do not pass process-level API credentials to custom scripts.
    env = {key: value for key, value in os.environ.items()
           if key.upper() in {"PATH", "SYSTEMROOT", "WINDIR", "PROGRAMDATA", "TEMP", "TMP", "COMSPEC", "PATHEXT", "USERPROFILE", "LOCALAPPDATA"}}
    env["PYTHONUTF8"] = "1"
    # The Windows API server uses a selector event loop for async Postgres.
    # Popen + a worker thread works on both selector and proactor loops.
    scratch = HOME_ROOT / "temp" / "automation-scripts"
    scratch.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryFile(dir=scratch) as output:
        proc = subprocess.Popen(command, cwd=str(path.parent), env=env,
            stdin=subprocess.PIPE, stdout=output, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        task = asyncio.create_task(asyncio.to_thread(proc.communicate, input=payload, timeout=timeout))
        try:
            await asyncio.shield(task)
            if proc.returncode != 0:
                raise DirectExecutionError("automation_script_failed")
            output.seek(0)
            raw = output.read(100001)
            if len(raw) > 100000:
                raise DirectExecutionError("automation_script_output_too_large")
            try:
                return json.loads(raw.decode("utf-8"))
            except (UnicodeError, ValueError):
                raise DirectExecutionError("automation_script_output_invalid") from None
        except subprocess.TimeoutExpired:
            raise DirectExecutionError("automation_script_timeout") from None
        finally:
            if proc.poll() is None:
                proc.kill()
            await asyncio.gather(task, return_exceptions=True)
            await asyncio.to_thread(proc.wait)


_browser_authority = ContextVar("direct_automation_browser_authority", default=None)


async def current_browser_instruction(turn):
    authority = _browser_authority.get()
    if authority is None:
        return None
    runtime, ctx, goal = authority
    if str(turn.user_id) != ctx.owner or str(turn.session_id) != ctx.run_id or turn.job_id:
        raise DirectExecutionError("browser_automation_scope_changed")
    await runtime.assert_direct_current(ctx.run_id)
    return ctx.run_id, goal


def validate_jev(parameters):
    from urllib.parse import urlsplit
    if set(parameters) - {"goal", "start_url", "completion_text", "completion_url"}:
        raise DirectExecutionError("automation_jev_parameters_invalid")
    if any(not isinstance(v, str) or len(v) > 4000 for v in parameters.values()):
        raise DirectExecutionError("automation_jev_parameters_invalid")
    if not parameters.get("goal", "").strip() or not parameters.get("start_url"):
        raise DirectExecutionError("automation_jev_goal_required")
    for key in ("start_url", "completion_url"):
        if parameters.get(key):
            parsed = urlsplit(parameters[key])
            if parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username or parsed.password:
                raise DirectExecutionError("automation_jev_url_invalid")
    if not parameters.get("completion_text") and not parameters.get("completion_url"):
        raise DirectExecutionError("automation_jev_completion_required")


async def run_jev(runtime, ctx, parameters, previous):
    from src.tools.browser_agent import build_dedicated_browser_agent_tool
    from src.services.turn_context import set_turn_context, reset_turn_context
    validate_jev(parameters)
    # Saved browser instruction, not the preceding model's output, establishes
    # the authority. No automatic reuse of credentials or human chat identity.
    await runtime.assert_direct_current(ctx.run_id)
    token = _browser_authority.set((runtime, ctx, ctx.goal))
    turn = set_turn_context(user_id=ctx.owner, project_id=ctx.project_id,
        session_id=ctx.run_id, message_id=ctx.run_id, agent_id=ctx.agent_id,
        agent_execution_config=runtime.config, strict_project_scope=True,
        suppress_automatic_context=True)
    try:
        tool = build_dedicated_browser_agent_tool(runtime.config)
        result = await tool.function(**parameters)
        if not isinstance(result, dict) or result.get("completion_verified") is not True:
            raise DirectExecutionError("automation_jev_completion_unverified")
        return result
    finally:
        reset_turn_context(turn)
        _browser_authority.reset(token)


def validate_decision_step(parameters):
    from .decision import validate_decision
    validate_decision(parameters)


async def run_decision_step(runtime, ctx, parameters, previous):
    from .decision import run_decision
    return await run_decision(runtime, ctx, parameters, previous)


USER_PROCEDURES = {"registered_script": _script_entry, "jev_browser": validate_jev,
                   "jev_decision": validate_decision_step}
BUILTIN_HANDLERS = {"registered_script": run_registered_script, "jev_browser": run_jev,
                    "jev_decision": run_decision_step}


def validate_direct_steps(spec):
    steps = [AutomationStep.model_validate(item) for item in spec.get("steps", [])]
    for step in steps:
        if step.kind == "procedure":
            validate = USER_PROCEDURES.get(step.procedure)
            if validate is None:
                raise DirectExecutionError("automation_procedure_unavailable")
            validate(step.parameters)


# When a route that ran out of time, or could not answer, may go first again. Until then every other one
# is asked before it.
_RESTS = {}
_SLOW_FOR = 1800
_FAILED_FOR = 180

# The least time a model gets to answer. A sweep asks fewer models rather than give each less than this, and
# running out of a shorter remainder says nothing about how fast the model is.
_FAIR_SECONDS = 20

# A route whose free allowance is used up cannot answer until the allowance is
# replenished, so asking it again inside the same window only repeats the same
# refusal: the sweep spends its whole budget, the caller waits, and every
# occurrence asks the same dead models. Such a route stays out of rotation until
# the deadline while any other route can still answer.
_EXHAUSTED = {}
_EXHAUSTED_FOR = 1800
_EXHAUSTED_CODES = frozenset({
    "quota_exhausted", "http_402",
})


def _out_of_allowance(code):
    if code in _EXHAUSTED_CODES:
        return True
    # edition:personal begin free-team
    if isinstance(code, str) and code.startswith("free_team_"):
        return True
    # edition:personal end free-team
    return False


def _reads_images(entry):
    from src.services.llm_model_catalog import model_supports_vision
    if entry.executor == "pool":
        return True  # Every free Gemini API model takes images.
    return model_supports_vision(entry.provider or "", entry.model or "") is True


async def generate_text(board, owner, agent_id, project_id, instruction, data, *, role="worker",
                        local_only=False, max_characters=20000, difficulty="light",
                        agent_revision_id=None, validate_output=None,
                        timeout_seconds=None, attempt_seconds=MODEL_ATTEMPT_SECONDS,
                        route_attempts=None, blocked_routes=None,
                        max_output_tokens=4096, max_input=100000, skip_models=(), image=None,
                        quick=False, prepaid=False, reserve_attempt=None):
    """Use the live model selection and API billing admission of every other AI run.

    Background work gives each model its own attempt. Only a waiting caller sets
    ``timeout_seconds`` to share a deadline across the available models.
    ``skip_models`` holds (provider, model) pairs that already failed this request.
    ``image`` is one attachment for the models that can read it.

    ``prepaid``: when no free model answers, ask one that is paid from a balance.

    Do not borrow remote agents or automatically fall back to metered routes.
    A direct generation owns no tools and cannot turn input into a command.
    """
    from src.jobs import model_ledger, model_priority, routing
    from src.services.turn_context import override_turn_context, reset_turn_context
    from src.services.ephemeral_llm import EphemeralGenerationFailure, EphemeralGenerationStopped
    from src.jobs.types import StepKind
    from src.memory.models import Agent, AgentRevision
    from src.services.agent_model_routing import AgentModelRoute
    from src.services.route_generation import generate_with_route
    # edition:personal begin free-team
    from src.llm.gemini_free_models import BY_POOL as GEMINI_FREE_POOLS
    # edition:personal end free-team
    from src.jobs.team_detection import detect_providers
    from uuid import UUID
    from sqlalchemy import select

    if board is None:
        raise DirectExecutionError("automation_model_unavailable")
    async with board.session() as session:
        agent = await session.get(Agent, UUID(str(agent_id)))
        if agent is None or agent.state != "active":
            raise DirectExecutionError("automation_agent_unavailable")
        revision = (await session.scalars(select(AgentRevision).where(
            AgentRevision.agent_id == agent.id
        ).order_by(AgentRevision.version.desc()).limit(1))).first()
        if revision is None or (agent_revision_id and str(revision.id) != str(agent_revision_id)):
            raise DirectExecutionError("automation_agent_unavailable")
        revision_id = str(revision.id)
        config, registry = board.config, board.executors
        rules = await model_priority.load_active_rules_safe(session, owner)

        def plan(free_only):
            return routing.resolve_route_plan(
                revision, StepKind.WORK, config, registry, difficulty=difficulty,
                free_only_api=free_only, local_only=local_only, quality_use=role,
                purpose_use=role if role in model_ledger.SYSTEM_USES else None,
                provider_rows=detect_providers(config, registry),
                priorities=model_priority.active_priority_map(rules),
                exclude_exhausted_main=True,
                allocation_role="worker",
            )
        routes = plan(True)
        if not local_only and any(entry.options.get("ledger") for entry in routes.entries):
            # The same persistent holds, provider deadlines and capacity as the board, even for a short summary.
            routes, _ = await routing.balance_route_plan(
                routes, session, config=config, owner_user_id=str(owner), ranking_difficulty=difficulty,
                priorities=model_priority.active_priority_map(rules), one_per_allowance=False)
            if role in ("worker", "research") and difficulty in ("light", "standard"):
                from src.jobs import model_selection
                from src.services import aoidots_choice

                aoidots_choice._by_work(routes.entries, model_selection.settings(config).get("free_trial_jobs", 10))
        paid = plan(False).entries if prepaid and not local_only and image is None else ()
    prompt = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, default=str)
    if len(prompt) > max_input:
        raise DirectExecutionError("automation_input_too_large")
    invalid_output = False
    timed_out = False
    outcomes: dict[str, int] = {}
    deadline = monotonic() + timeout_seconds if timeout_seconds is not None else None
    eligible = []
    for entry in routes.entries:
        pool_id = None
        # edition:personal begin free-team
        if entry.executor == "pool" and entry.pool in GEMINI_FREE_POOLS:
            pool_id = entry.pool
        # edition:personal end free-team
        if entry.executor not in {"api_llm", "local_llm"} and pool_id is None:
            continue
        if (entry.provider, entry.model) in skip_models:
            continue
        if image is not None and not _reads_images(entry):
            continue
        if not routing.route_within_policy(entry, config, free_only_api=True, local_only=local_only):
            continue
        if entry.executor == "api_llm" and not entry.provider:
            continue
        provider = entry.provider or "local"
        # The route billing layer applies explicit free admission. Reject any
        # ambiguous/paid route rather than inheriting a provider's paid default.
        billing = entry.options.get("billing") or entry.options.get("route_billing")
        if entry.executor == "api_llm" and billing != "free":
            continue
        if blocked_routes is not None and entry.key() in blocked_routes:
            continue
        eligible.append((entry, AgentModelRoute(provider=provider, model=entry.model if pool_id is None else "free-team",
                            pool_id=pool_id,
                            effort=entry.effort, billing=billing, campaign=entry.options.get("campaign"),
                            agent_id=str(agent_id), agent_revision_id=revision_id,
                            route_source="automation_direct")))
    def route_key(entry):
        return f"{entry.provider or 'local'}/{entry.model}/{entry.effort or 'default'}"

    async def from_balance(code):
        from src.jobs.prepaid_allowance import AUTO_PROVIDERS

        for entry in paid:
            if entry.executor != "api_llm" or entry.provider not in AUTO_PROVIDERS or (
                    entry.options.get("billing") or entry.options.get("route_billing")) != "paid":
                continue
            route = AgentModelRoute(provider=entry.provider, model=entry.model, effort=entry.effort, billing="paid",
                                    agent_id=str(agent_id), agent_revision_id=revision_id, route_source="automation_direct")
            if reserve_attempt:
                await reserve_attempt(attempt_seconds)
            token = override_turn_context(trusted_plain_generation=True, route_sweep=True)
            try:
                async with asyncio.timeout(attempt_seconds):
                    result = await generate_with_route(config, prompt, system_prompt=instruction,
                        route=feature_modules.restrict_generation_route(config, route),
                        owner_user_id=owner, project_id=project_id, propagate_errors=True,
                        max_output_tokens=max_output_tokens, max_requests=1)
                if not result.strip():
                    continue
                if validate_output is not None:
                    validate_output(result)
                logger.info("無料モデルが使えないため残高のモデルで答えました (%s)", route_key(entry))
                return {"text": result[:max_characters],
                        "model": {**route.provenance(), "provider": entry.provider, "model": entry.model}}
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("残高のモデルも使えませんでした (%s, %s)", route_key(entry), getattr(exc, "code", type(exc).__name__))
            finally:
                reset_turn_context(token)
        raise DirectExecutionError(code)

    if eligible:
        now = monotonic()
        live = [pair for pair in eligible if _EXHAUSTED.get(route_key(pair[0]), 0) <= now
                and not aoidots_speed.resting(pair[0].provider, pair[0].model)]
        if live:
            # Only local slowness is advisory; shared provider waits above are mandatory.
            eligible = [pair for pair in live if _RESTS.get(route_key(pair[0]), 0) <= now] or live
        else:
            # Nothing can answer until an allowance is replenished. Repeating the
            # sweep only reproduces the same refusals, so stop here and let the
            # next occurrence ask again after the rest window.
            logger.warning("無料モデルはすべて枠切れのため今回は呼び出しません (%d件)", len(eligible))
            return await from_balance("automation_free_model_unavailable")

    eligible.sort(key=lambda pair: _RESTS.get(route_key(pair[0]), 0) > monotonic())
    if quick:
        # Someone waits for this answer: a model that lately needed most of its time, or takes no requests, goes last.
        def late(entry):
            pace = aoidots_speed.summary(entry.provider, entry.model)
            return aoidots_speed.resting(entry.provider, entry.model) or bool(pace and pace[0] * 2 > attempt_seconds)
        eligible.sort(key=lambda pair: late(pair[0]))
    if route_attempts is not None:
        # Retain configured priority for routes of equal health. Reuse a route
        # proven to return a valid result in this occurrence before spending
        # each candidate's budget on the same previously failing providers.
        def health(pair):
            counts = route_attempts.get(route_key(pair[0]), {})
            completed = counts.get("completed", 0)
            failures = sum(counts.values()) - completed
            if completed and completed >= failures:
                return 0
            return 1 if not failures else 2
        eligible.sort(key=health)
    for index, (entry, route) in enumerate(eligible):
        attempt_timeout = attempt_seconds
        if deadline is not None:
            # Leave time for up to two more candidates when someone is waiting.
            least = min(_FAIR_SECONDS, attempt_seconds, timeout_seconds / 3)
            remaining = deadline - monotonic()
            if remaining <= 0 or index and remaining < least / 2:
                timed_out = True
                break
            share = max(least, remaining / min(3, len(eligible) - index))
            attempt_timeout = min(attempt_seconds, share if remaining - share >= least else remaining)
        fair = attempt_timeout >= min(_FAIR_SECONDS, attempt_seconds)
        if reserve_attempt:
            await reserve_attempt(attempt_timeout)
        outcome = "provider_unavailable"
        began = monotonic()
        token = override_turn_context(trusted_plain_generation=True, route_sweep=True)
        try:
            async with asyncio.timeout(attempt_timeout):
                result = await generate_with_route(config, prompt, system_prompt=instruction,
                    route=feature_modules.restrict_generation_route(config, route),
                    owner_user_id=owner, project_id=project_id, propagate_errors=True,
                    max_output_tokens=max_output_tokens, max_requests=1, image=image)
            if not result.strip():
                outcome = "empty_response"
                continue
            if validate_output is not None:
                try:
                    validate_output(result)
                except (ValueError, DirectExecutionError):
                    invalid_output = True
                    outcome = "invalid_output"
                    continue
            outcome = "completed"
            return {"text": result[:max_characters],
                    "model": {**route.provenance(), "provider": entry.provider or "local", "model": entry.model}}
        except asyncio.CancelledError:
            raise
        except (TimeoutError, EphemeralGenerationStopped):
            timed_out = True
            outcome = "timeout"
        except EphemeralGenerationFailure as exc:
            outcome = exc.code
            timed_out |= exc.category == "timeout"
            # edition:personal begin free-team
            if blocked_routes is not None and exc.code in {
                "quota_exhausted", "free_team_budget_insufficient", "free_team_unavailable", "http_402"
            }:
                blocked_routes.add(entry.key())
            # edition:personal end free-team
        except Exception:
            # Do not persist provider exception text, which can contain
            # credentials or request content.
            outcome = "provider_exception"
        finally:
            reset_turn_context(token)
            key = route_key(entry)
            if outcome != "completed":
                logger.info("無料モデルが使えず次へ回します (%s, %s, %.0f秒)", key, outcome, monotonic() - began)
            if outcome == "completed" or outcome == "timeout" and fair:
                aoidots_speed.record(entry.provider, entry.model, monotonic() - began)
            if outcome == "completed":
                _RESTS.pop(key, None)
                _EXHAUSTED.pop(key, None)
            else:
                if outcome in {"http_429", "rate_limited"}:
                    _EXHAUSTED[key] = monotonic() + _FAILED_FOR
                elif _out_of_allowance(outcome):
                    # Keep the route out of the next sweeps until its allowance
                    # may be replenished; a retry inside that window is a no-op.
                    _EXHAUSTED[key] = monotonic() + _EXHAUSTED_FOR
                if outcome == "timeout":
                    if fair:
                        _RESTS[key] = monotonic() + _SLOW_FOR
                elif outcome not in {"empty_response", "invalid_output"}:
                    _RESTS[key] = max(_RESTS.get(key, 0), monotonic() + _FAILED_FOR)
            if route_attempts is not None:
                counts = route_attempts.setdefault(key, {})
                counts[outcome] = counts.get(outcome, 0) + 1
            outcomes[outcome] = outcomes.get(outcome, 0) + 1
    # One line per sweep: the per-route refusals are the steps of this line and
    # are logged as details, so a caller reading the log sees the whole story
    # without counting one warning per attempted model.
    digest = ", ".join(f"{code}={count}" for code, count in sorted(outcomes.items())) or "no-route"
    logger.warning("無料モデルの巡回が全滅しました outcomes=%s", digest)
    return await from_balance("automation_invalid_model_output" if invalid_output else
                              "generation_timeout" if timed_out else "automation_free_model_unavailable")


async def execute_direct(runtime, spec, ctx):
    validate_direct_steps(spec)
    steps = [AutomationStep.model_validate(item) for item in spec.get("steps", [])]
    if not steps:
        steps = [AutomationStep(kind="ai", instruction=spec["goal"])]
    previous = None
    outputs = []
    for step in steps:
        await runtime.assert_direct_current(ctx.run_id)
        if step.kind == "ai":
            previous = await generate_text(runtime.board(), ctx.owner, ctx.agent_id,
                ctx.project_id, step.instruction, {"trigger": ctx.facts, "previous": previous},
                reserve_attempt=ctx.reserve_attempt)
        else:
            handler = BUILTIN_HANDLERS.get(step.procedure)
            if handler is not None:
                previous = await handler(runtime, ctx, dict(step.parameters), previous)
            else:
                handler = runtime.user_procedures.get(step.procedure)
                if handler is None:
                    raise DirectExecutionError("automation_procedure_unavailable")
                previous = await handler(ctx, dict(step.parameters), previous)
        if len(json.dumps(previous, ensure_ascii=False, default=str)) > 100000:
            raise DirectExecutionError("automation_output_too_large")
        outputs.append({"kind": step.kind, "procedure": step.procedure, "result": previous})
    return {"steps": outputs, "output": previous}
