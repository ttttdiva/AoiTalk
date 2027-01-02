"""Lifespan worker for the versioned 87 CLI, with durable DB/project reconciliation."""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import os
import shutil
import uuid
from pathlib import Path

from sqlalchemy import select, text

from ..memory.database import get_db_session
from ..services.storage_roots import assert_no_links
from . import production, service
from .models import CharacterRig, CharacterRigBuild
from .package_import import FORMAT, MAX_UPLOAD, PackageError, immutable_copy, validate_package

logger = logging.getLogger(__name__)


def project_root(tool_path):
    # Path resolution is read-only; the authorized87 CLI creates the project.
    path = Path(tool_path) / "projects"
    assert_no_links(path, allow_missing=True)
    return path


def project_path(project_id, tool_path):
    value = str(uuid.UUID(project_id))
    path = project_root(tool_path) / value
    assert_no_links(path, allow_missing=True)
    return path


async def update(build_id, stage=None, **values):
    async with await get_db_session() as db, db.begin():
        build = (await db.execute(select(CharacterRigBuild).where(CharacterRigBuild.id == build_id).with_for_update())).scalar_one()
        if build.status == "archived":
            return False
        if (build.config or {}).get("cancel_requested") and stage not in {None, "cancelled"}:
            return False
        if stage is not None:
            build.status = stage
        for key, value in values.items():
            setattr(build, key, value)
        return True


async def cancellation(build_id):
    async with await get_db_session() as db:
        build = await db.get(CharacterRigBuild, build_id)
        return build is None or bool((build.config or {}).get("cancel_requested"))


def report(result):
    # Do not expose host executable/recipe paths, environment, logs or agent prompts.
    output = {"project_status": str(result.get("status", ""))[:60], "stage": str(result.get("stage", ""))[:100],
              "artistic_review_required": True}
    for key in ("problems", "deficits"):
        entries = result.get(key, [])
        output[key] = []
        if isinstance(entries, list):
            for item in entries[:64]:
                if isinstance(item, str):
                    output[key].append(item[:500] if not (":/" in item or ":\\" in item or item.startswith("/")) else "製作プロジェクトの入力・環境を確認してください")
                elif isinstance(item, dict):
                    output[key].append({k: v for k, v in item.items() if k in {"role", "kind", "message", "crop"} and isinstance(v, (str, int, float, bool, list))})
    return output


async def authoring_state(build_id, *, job_id=None, ready=False, clear=False):
    """Keep the Job binding durable across worker restarts and manual resumes."""
    async with await get_db_session() as db, db.begin():
        build = (await db.execute(select(CharacterRigBuild).where(
            CharacterRigBuild.id == build_id).with_for_update())).scalar_one()
        config = dict(build.config or {})
        if clear:
            config.pop("authoring_card_id", None)
            config.pop("authoring_workspace_ready", None)
            config["authoring_generation"] = int(config.get("authoring_generation", 0)) + 1
        elif job_id is not None:
            config["authoring_card_id"] = str(job_id)
        if ready:
            config["authoring_workspace_ready"] = True
        build.config = config
        return config.get("authoring_card_id"), int(config.get("authoring_generation", 0)), bool(config.get("authoring_workspace_ready"))


def _check_tree(path: Path) -> None:
    assert_no_links(path, allow_missing=False)
    if path.is_dir():
        for root, dirs, files in os.walk(path, followlinks=False):
            for name in dirs + files:
                assert_no_links(Path(root) / name, allow_missing=False)


def prepare_authoring_workspace(project: Path, build_id, generation: int, *, required: bool = False) -> Path:
    """Create one persistent, isolated project snapshot for each authoring card."""
    _check_tree(project)
    token = hashlib.sha256(str(build_id).encode("utf-8")).hexdigest()
    parent = project.parent / ".aoitalk-authoring" / token
    destination = parent / str(generation)
    assert_no_links(destination, allow_missing=True)
    parent.mkdir(parents=True, exist_ok=True)
    if not destination.exists():
        if required:
            raise production.ProductionError("保存済みの製作作業領域が見つかりません", 409)
        temporary = parent / f"{generation}.copying"
        if temporary.exists():
            _check_tree(temporary)
            shutil.rmtree(temporary)
        shutil.copytree(project, temporary)
        temporary.rename(destination)
    _check_tree(destination)
    return destination


def apply_authoring_outputs(workspace: Path, project: Path) -> None:
    """Publish only the two editable project directories, never copied inputs."""
    for name in ("recipe", "material"):
        source, target = workspace / name, project / name
        backup, staged = workspace.parent / f"{workspace.name}.{name}.backup", workspace.parent / f"{workspace.name}.{name}.staged"
        for item in (source, target, backup, staged):
            assert_no_links(item, allow_missing=True)
            if item.exists():
                _check_tree(item)
                if not item.is_dir():
                    raise production.ProductionError("製作成果の形式が不正です", 409)
        if backup.exists():
            if not target.exists():
                backup.rename(target)
            else:
                shutil.rmtree(backup)
        if staged.exists():
            shutil.rmtree(staged)
        if not source.exists():
            continue
        shutil.copytree(source, staged)
        try:
            if target.exists():
                target.rename(backup)
            staged.rename(target)
        except Exception:
            if backup.exists() and not target.exists():
                backup.rename(target)
            raise
        if backup.exists():
            shutil.rmtree(backup)


async def run_project_agent(workspace: Path, build_id, owner: str):
    """Run project authoring as a card and wait for its result."""
    from ..services.aoidots_kanban import get_kanban

    saved, generation, ready = await authoring_state(build_id)
    project = workspace
    workspace = await asyncio.to_thread(prepare_authoring_workspace, project, build_id, generation, required=ready or bool(saved))
    if not ready:
        await authoring_state(build_id, ready=True)
    config = await production.config_snapshot()
    instruction_file = workspace / "agent-instructions.md"
    assert_no_links(instruction_file, allow_missing=False)
    if instruction_file.stat().st_size > 65536:
        raise production.ProductionError("製作手順が大きすぎます", 409)
    prompt = ("Work only inside the project. Author recipe/material data using the existing project instructions. "
              "Do not change immutable input/source or project identity, send images/data to external services, "
              "or claim artistic QA. The host runs the 87 CLI stages. Report missing artwork as needs_input.\n"
              + instruction_file.read_text(encoding="utf-8"))
    board = get_kanban()
    card = await board.get(owner, saved) if saved else await board.add(
        owner, "アバターの製作素材の準備", prompt, key=f"rig-production:{build_id}:{generation}", source="rig",
        source_ref=str(build_id), assignee="codex", folder=str(workspace),
        options={"in_place": True, "quiet": True, "model": (config.get("codex_cli") or {}).get("model")})
    if not saved:
        await authoring_state(build_id, job_id=str(card.id))
    try:
        while card.status in ("queued", "running"):
            card = await board.wait(owner, card.id, 30)
    except asyncio.CancelledError:
        if await asyncio.shield(cancellation(build_id)):
            await asyncio.shield(board.cancel(owner, card.id))
            await asyncio.shield(authoring_state(build_id, clear=True))
        raise
    if card.status != "done":
        await authoring_state(build_id, clear=True)
        raise production.ProductionError("製作素材の準備を完了できません。チャットを確認してください", 503)
    await asyncio.to_thread(apply_authoring_outputs, workspace, project)
    return card


async def run_build(build_id):
    async with await get_db_session() as db:
        build = await db.get(CharacterRigBuild, build_id)
        rig = await db.get(CharacterRig, build.rig_id) if build else None
        if not build or not rig or service.model_format(build) != FORMAT:
            return
        config = dict(build.config or {})
        source_path, rig_id, owner, character_id = build.source_path, rig.id, rig.owner_id, str(rig.character_id)
    cancel = asyncio.Event()
    path = Path(config["production_path"])
    pid = str(uuid.UUID(config["project_id"]))
    args = ["--project", pid, "--projects-root", str(project_root(path))]
    watch_task = None
    try:
        saved = await production.settings()
        if saved.get("enabled") is not True:
            await update(build_id, "needs_input", error="製作機能はOFFです")
            return
        production.require_personal()
        if production.effective_path(saved) != path:
            raise production.ProductionError("製作環境が変更されました。元の設定を復元してください", 409)
        source = service.root_path(source_path)
        assert_no_links(source, allow_missing=False)
        if hashlib.sha256(source.read_bytes()).hexdigest() != config["source_sha256"]:
            raise production.ProductionError("immutable sourceのhashが一致しません", 409)
        await update(build_id, "creating")
        # Idempotent create verifies owner, character and source on every restart.
        state = await production.cli(path, "project-create", ["--source", str(source), "--project-id", pid,
                                                            "--owner", owner, "--character", character_id,
                                                            "--projects-root", str(project_root(path))])
        if state.get("project_id") != pid or state.get("owner") != owner or state.get("character") != character_id:
            raise production.ProductionError("製作projectの所有者が一致しません", 409)
        if state.get("source_sha256") != config["source_sha256"]:
            raise production.ProductionError("製作projectのsource hashが一致しません", 409)

        async def watch():
            while True:
                if await cancellation(build_id):
                    cancel.set()
                    with contextlib.suppress(Exception):
                        await production.cli(path, "project-cancel", args, timeout=30)
                    return
                await asyncio.sleep(1)
        watch_task = asyncio.create_task(watch())
        if await cancellation(build_id):
            await production.cli(path, "project-cancel", args)
            await update(build_id, "cancelled")
            return
        await update(build_id, "running")
        # Always recheck 87 status/source. Its process locks own GPU/stage caches.
        state = await production.cli(path, "project-status", args)
        while state.get("status") == "running" and not cancel.is_set():
            await asyncio.sleep(3)
            state = await production.cli(path, "project-status", args)
        if state.get("status") != "completed":
            command = "project-resume" if config.get("resume_requested") else "project-run"
            state = await production.cli(path, command, args, timeout=7200, cancel=cancel)
        if cancel.is_set():
            await update(build_id, "cancelled")
            return
        if state.get("status") == "needs_input" and state.get("stage") != "environment":
            agent_task = asyncio.create_task(run_project_agent(project_path(pid, path), build_id, owner))
            cancel_task = asyncio.create_task(cancel.wait())
            try:
                done, _pending = await asyncio.wait({agent_task, cancel_task}, return_when=asyncio.FIRST_COMPLETED)
                if cancel_task in done:
                    agent_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError): await agent_task
                    await update(build_id, "cancelled")
                    return
                await agent_task
            finally:
                if not agent_task.done():
                    agent_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await agent_task
                cancel_task.cancel()
                with contextlib.suppress(asyncio.CancelledError): await cancel_task
            state = await production.cli(path, "project-run", args, timeout=7200, cancel=cancel)
            await authoring_state(build_id, clear=True)
        if state.get("status") in {"needs_input", "cancelled", "failed"}:
            await update(build_id, state["status"], report=report(state), error=None)
            return
        await update(build_id, "exporting", report=report(state))
        # Export reconciles 87 project/cache before returning immutable package.
        state = await production.cli(path, "project-export", args, timeout=600, cancel=cancel)
        if state.get("status") != "completed" or not state.get("output_package"):
            await update(build_id, "needs_input", report=report(state), error="製作packageがまだ完成していません")
            return
        candidate = Path(state["output_package"])
        assert_no_links(candidate, allow_missing=False)
        if not candidate.resolve().is_relative_to(project_path(pid, path).resolve() / "history"):
            raise production.ProductionError("製作packageがプロジェクト外を参照しています", 409)
        if candidate.stat().st_size > MAX_UPLOAD:
            raise production.ProductionError("製作packageが大きすぎます", 413)
        await update(build_id, "validating")
        package = await asyncio.to_thread(validate_package, candidate.read_bytes())
        if package.manifest["project_id"] != pid or package.manifest["source_sha256"] != config["source_sha256"]:
            raise production.ProductionError("製作packageのproject/source identityが一致しません", 409)
        relative = f"{rig_id}/packages/{package.digest}"
        # Hold rig lock while immutable copy and final candidate publication happen.
        async with await get_db_session() as db, db.begin():
            rig = (await db.execute(select(CharacterRig).where(CharacterRig.id == rig_id).with_for_update())).scalar_one()
            build = (await db.execute(select(CharacterRigBuild).where(CharacterRigBuild.id == build_id).with_for_update())).scalar_one()
            if build.status == "archived":
                return
            if (build.config or {}).get("cancel_requested"):
                build.status = "cancelled"
                return
            await asyncio.to_thread(immutable_copy, package, service.root_path(relative))
            build.asset_path, build.status, build.error = relative, "ready", None
            build.config = service.package_config(package, build.config)
            build.report = {**report(state), "validated": True}
    except asyncio.CancelledError:
        # Persisted phase remains resumable; process() kills its own child tree.
        raise
    except Exception as exc:
        if await cancellation(build_id):
            await update(build_id, "cancelled")
        elif getattr(exc, "code", None) == "busy":
            await update(build_id, "running", error=None)
        else:
            logger.exception("See-through production build %s failed", build_id)
            message = str(exc) if isinstance(exc, (production.ProductionError, PackageError)) else "製作処理に失敗しました"
            await update(build_id, "failed", error=message[:1000])
    finally:
        if watch_task:
            watch_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await watch_task


class ProductionWorker:
    def __init__(self):
        self.task = None

    async def start(self):
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self.loop(), name="seethrough-production")

    async def stop(self):
        if self.task:
            self.task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.task
            self.task = None

    async def loop(self):
        while True:
            try:
                async with await get_db_session() as lock_db, lock_db.begin():
                    acquired = True
                    if lock_db.bind.dialect.name == "postgresql":
                        acquired = (await lock_db.execute(text("SELECT pg_try_advisory_xact_lock(4102026, 931)"))).scalar()
                    if acquired:
                        async with await get_db_session() as db:
                            rows = (await db.execute(select(CharacterRigBuild).where(
                                CharacterRigBuild.status.not_in(service.FINAL)
                            ).order_by(CharacterRigBuild.created_at))).scalars().all()
                            build = next((b for b in rows if service.model_format(b) == FORMAT and (b.config or {}).get("production_path")), None)
                            bid = build.id if build else None
                        if bid:
                            await run_build(bid)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("See-through worker poll failed")
            await asyncio.sleep(3)
