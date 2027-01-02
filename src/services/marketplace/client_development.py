"""CrowdWorks development workspaces and project bindings."""
from __future__ import annotations

import contextlib
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from src.runtime_paths import HOME_ROOT
from ...memory.models import AgentProjectGrant, Project
from ...memory.models.operations import EngagementOpportunity
from ...utils.subprocess_env import build_aoitalk_subprocess_env
from .crowdworks_specialist_assessment import specialist_agent_binding
from .crowdworks_specialists import WORKER_LABELS, normalize_worker_kind

REPO_ROOT = HOME_ROOT
CLIENT_WORKSPACE_NAMESPACE = "_client_engagements"
TERMINAL_DEVELOPMENT_STATES = {"running", "uncertain"}


@dataclass(frozen=True)
class FulfillmentJobCandidate:
    source_id: str
    source_revision: str
    project_id: str | None
    assigned_agent_id: str
    agent_revision_id: str
    discovery_updated_at: datetime | None = None
    discovery_id: str | None = None

class ClientWorkspaceError(RuntimeError):
    """The customer workspace cannot be used safely."""


def _git(args: list[str], cwd: Path, *, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    env = build_aoitalk_subprocess_env(
        extra_env={
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_SYSTEM": os.devnull,
            "GIT_ATTR_NOSYSTEM": "1",
            "GIT_CEILING_DIRECTORIES": str(cwd.parent),
        }
    )
    return subprocess.run(
        ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-c", f"core.hooksPath={os.devnull}", *args], cwd=str(cwd), env=env, text=True, capture_output=True, timeout=timeout, check=False
    )


def _is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def client_workspace_root(*, repo_root: Path = REPO_ROOT, opportunity_id: str | UUID | None = None) -> Path:
    """Resolve the root for customer workspaces and prove it is not AoiTalk source.

    New engagements use ``<AOITALK_DATA_DIR>/clients/engagements``.
    Existing engagements may continue in the legacy location.
    ``AOITALK_CLIENT_WORKSPACES_DIR`` may move it outside the repository.
    """

    configured = os.environ.get("AOITALK_CLIENT_WORKSPACES_DIR")
    if configured:
        root = Path(str(configured)).expanduser().resolve()
    else:
        from ..agent_storage import data_root
        from ..app_storage import get_workspaces_root

        root = data_root() / "clients" / "engagements"
        if opportunity_id is not None:
            name = f"opportunity_{UUID(str(opportunity_id))}"
            legacy = get_workspaces_root() / CLIENT_WORKSPACE_NAMESPACE
            if not (root / name).exists() and (legacy / name).is_dir():
                root = legacy
    repo = repo_root.resolve()
    if root == repo or _is_relative_to(repo, root):
        raise ClientWorkspaceError("client workspace root must not contain the AoiTalk repository")
    if _is_relative_to(root, repo):
        # A root inside the checkout is acceptable only when git ignores it
        # (for example the default ``workspaces/``); tracked AoiTalk source
        # must never become a customer workspace.
        probe = root / ".aoitalk-client-root-probe"
        result = _git(["check-ignore", "-q", str(probe)], repo) if shutil.which("git") else None
        if result is None or result.returncode != 0:
            raise ClientWorkspaceError("client workspace root inside the repository must be git-ignored")
    root.mkdir(parents=True, exist_ok=True)
    return root


async def ensure_engagement_project(session, opportunity: EngagementOpportunity, *, owner_user_id: Any, commit: bool = True) -> str | None:
    """Create one Project per development engagement and grant the specialist.

    Uses the existing Project/ProjectMember repository and AgentProjectGrant
    ACL; the client workspace itself stays outside the Project file tree.
    """

    metadata = dict(opportunity.metadata_json or {})
    kind = normalize_worker_kind(metadata.get("worker_kind"))
    binding = await specialist_agent_binding(session, kind)
    project_id: UUID | None = None
    existing_engagement_id = metadata.get("engagement_project_id")
    if existing_engagement_id:
        with contextlib.suppress(TypeError, ValueError):
            candidate = await session.get(Project, UUID(str(existing_engagement_id)))
            candidate_metadata = dict(candidate.project_metadata or {}) if candidate is not None else {}
            if candidate is not None and candidate_metadata.get("kind") == "client_engagement" and candidate_metadata.get("opportunity_id") == str(opportunity.id):
                project_id = candidate.id

    # Older rows reused the source/connection project in ``opportunity.project_id``.
    # Preserve it as provenance, but never reuse it for a new customer engagement.
    if project_id is None and opportunity.project_id is not None:
        metadata.setdefault("origin_project_id", str(opportunity.project_id))
        with contextlib.suppress(TypeError, ValueError):
            candidate = await session.get(Project, opportunity.project_id)
            candidate_metadata = dict(candidate.project_metadata or {}) if candidate is not None else {}
            if candidate is not None and candidate_metadata.get("kind") == "client_engagement" and candidate_metadata.get("opportunity_id") == str(opportunity.id):
                project_id = candidate.id

    if project_id is None:
        from ...memory.project_repository import ProjectRepository

        project = await ProjectRepository.create_project(
            session,
            UUID(str(owner_user_id)),
            name=f"CrowdWorks: {str(opportunity.title or '案件')[:150]}",
            description=(
                f"CrowdWorks受注案件（{WORKER_LABELS.get(kind, kind)}）の開発管理Project。"
                "顧客成果物はAoiTalk本体とは別の独立ワークスペースで開発する。"
            ),
            allow_join_requests=False,
            project_metadata={
                "kind": "client_engagement",
                "provider": "crowdworks",
                "opportunity_id": str(opportunity.id),
                "worker_kind": kind,
            },
            commit=False,
        )
        project_id = project.id
    opportunity.project_id = project_id
    if binding is not None:
        # Only bootstrap a relationship that has never been granted. A
        # revoked/expired grant is a durable operator decision, not a missing
        # setup step; repeated contract discovery must never resurrect it.
        existing = await session.scalar(
            select(AgentProjectGrant).where(
                AgentProjectGrant.agent_id == binding["agent"].id,
                AgentProjectGrant.project_id == project_id,
            ).limit(1)
        )
        if existing is None:
            session.add(
                AgentProjectGrant(
                    agent_id=binding["agent"].id,
                    project_id=project_id,
                    role="member",
                    permissions={
                        "read": True,
                        "write": True,
                        "delete": False,
                        "manage_members": False,
                        "manage_settings": False,
                    },
                    state="active",
                    granted_by=UUID(str(owner_user_id)),
                )
            )
    metadata["engagement_project_id"] = str(project_id)
    opportunity.metadata_json = metadata
    if commit:
        await session.commit()
    return str(project_id)


def development_source_revision(
    opportunity: EngagementOpportunity,
    kind: str,
    *,
    agent_revision_id: str,
) -> str:
    """Return the canonical source revision for one CW development claim."""

    metadata = dict(opportunity.metadata_json or {})
    try:
        requirements_revision = max(
            0,
            int(metadata.get("development_requirements_revision") or 0),
        )
    except (TypeError, ValueError):
        requirements_revision = 0
    revision_material = ":".join(
        [
            str(opportunity.source_snapshot_hash or "no-snapshot"),
            str(metadata.get("latest_evaluation_id") or "no-evaluation"),
            str(kind),
            str(agent_revision_id),
            f"requirements-r{requirements_revision}",
        ]
    )
    # Preserve the pre-recovery digest until an explicit retry is requested.
    recovery_revision = metadata.get("development_recovery_revision", 0)
    if type(recovery_revision) is not int or recovery_revision < 0:
        raise ValueError("invalid development recovery revision")
    if recovery_revision > 0:
        revision_material += f":recovery-r{recovery_revision}"
    return "crowdworks-development-v2:" + hashlib.sha256(
        revision_material.encode("utf-8")
    ).hexdigest()


async def development_candidate(session, opportunity: EngagementOpportunity, kind: str) -> FulfillmentJobCandidate | None:
    metadata = dict(opportunity.metadata_json or {})
    development = metadata.get("development") if isinstance(metadata.get("development"), dict) else {}
    recovery_revision = metadata.get("development_recovery_revision", 0)
    if type(recovery_revision) is not int or recovery_revision < 0:
        return None
    if development.get("status") in TERMINAL_DEVELOPMENT_STATES:
        return None
    binding = await specialist_agent_binding(session, kind)
    if binding is None or binding.get("state") != "active":
        return None
    source_revision = development_source_revision(
        opportunity,
        kind,
        agent_revision_id=binding["agent_revision_id"],
    )
    return FulfillmentJobCandidate(
        source_id=str(opportunity.id),
        source_revision=source_revision,
        project_id=str(opportunity.project_id) if opportunity.project_id else None,
        assigned_agent_id=binding["agent_id"],
        agent_revision_id=binding["agent_revision_id"],
    )
