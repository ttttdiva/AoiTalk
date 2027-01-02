"""Move legacy workspace namespaces without discarding their contents.

With writers stopped, apply the same plan again to resume an interrupted move.
The manifest contains filesystem paths only. Database references are updated
in a separate transaction after the filesystem phase.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import uuid

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

APP_NAMES = ("instances", "artifacts", "action_files", "action_runs")
CONTROL = {
    ".locks": "locks", ".trash": "trash", "_recycle_bin": "recycle_bin",
    ".project-upload-backups": "project-upload-backups",
}
AGENT = {
    "agent_jobs": "jobs", "agent_job_inputs": "inputs", "agent_job_internal": "internal",
    "_agent_sessions": "sessions", "_muse_chat": "muse",
}


def namespaces(ws: Path, data: Path) -> dict[Path, Path]:
    result = {ws / f"_app_{name}": ws / ".aoitalk/apps" / name for name in APP_NAMES}
    result.update({ws / k: ws / ".aoitalk" / v for k, v in CONTROL.items()})
    result.update({ws / k: data / "agents" / v for k, v in AGENT.items()})
    result[ws / "_client_engagements"] = data / "clients/engagements"
    return result


def link_kind(path: Path) -> str:
    info = path.lstat()
    tag = getattr(info, "st_reparse_tag", 0)
    if tag == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003):
        return "junction"
    if stat.S_ISLNK(info.st_mode):
        return "dirlink" if getattr(info, "st_file_attributes", 0) & 16 else "symlink"
    if tag:
        raise ValueError(f"Unsupported reparse point: {path}")
    return ""


def plain_ancestors(path: Path) -> None:
    for parent in (path, *path.parents):
        if os.path.lexists(parent) and (link_kind(parent) or not parent.is_dir()):
            raise ValueError(f"Expected an ordinary directory: {parent}")


def redirect(path: Path, mapping: dict[Path, Path]) -> Path:
    for old, new in mapping.items():
        if path.is_relative_to(old):
            return new / path.relative_to(old)
    return path


def git(*args: str) -> str:
    result = subprocess.run(["git", *args], capture_output=True, encoding="utf-8", errors="replace")
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or f"Git exited with status {result.returncode}")
    return result.stdout.strip()


def target_path(raw: str) -> Path:
    if os.name == "nt" and raw.startswith("\\\\?\\UNC\\"):
        return Path("\\\\" + raw[8:])
    return Path(raw.removeprefix("\\\\?\\")) if os.name == "nt" else Path(raw)


def scan(root: Path, mapping: dict[Path, Path], *, allow_worktree: bool) -> tuple[list, str]:
    links = []
    common = ""
    stack = [root]
    while stack:
        parent = stack.pop()
        with os.scandir(parent) as entries:
            for entry in entries:
                path = Path(entry.path)
                kind = link_kind(path)
                if kind:
                    raw = os.readlink(path)
                    target = target_path(raw)
                    if target.is_absolute():
                        actual = redirect(target, mapping)
                    else:
                        absolute = Path(os.path.abspath(parent / target))
                        actual = Path(os.path.relpath(redirect(absolute, mapping), redirect(parent, mapping)))
                    if actual != target:
                        links.append(dict(path=str(redirect(path, mapping)), old=raw,
                                          new=str(actual), kind=kind))
                elif entry.name == ".git":
                    if entry.is_file(follow_symlinks=False):
                        if parent != root or not allow_worktree:
                            raise ValueError(f"Nested linked worktree needs separate relocation: {parent}")
                        if Path(git("-C", str(root), "rev-parse", "--show-toplevel")) != root:
                            raise ValueError(f"Unexpected worktree identity: {root}")
                        common = git("-C", str(root), "rev-parse", "--path-format=absolute", "--git-common-dir")
                    elif (path / "worktrees").is_dir() and any((path / "worktrees").iterdir()):
                        raise ValueError(f"Repository has other linked worktrees: {parent}")
                elif entry.is_dir(follow_symlinks=False):
                    stack.append(path)
    return links, common


def plan_moves(mapping: dict[Path, Path], ws: Path) -> dict:
    moves, links, parents = [], [], []
    for old, new in mapping.items():
        if not os.path.lexists(old):
            continue
        plain_ancestors(old)
        plain_ancestors(new.parent)
        if os.path.lexists(new):
            raise ValueError(f"Destination exists, reconcile explicitly: {new}")
        existing = next(p for p in new.parents if p.exists())
        if identity(old)[0] != identity(existing)[0]:
            raise ValueError(f"Same-volume rename required: {old} -> {new}")
        split = old == ws / "agent_jobs"
        if split:
            parents.append((str(old), str(new)))
            items = [(p, new / p.name) for p in sorted(old.iterdir())]
        else:
            items = [(old, new)]
        for source, target in items:
            if link_kind(source) or not source.is_dir():
                raise ValueError(f"Unexpected namespace entry: {source}")
            found, common = scan(source, mapping, allow_worktree=split)
            if common and redirect(Path(common), mapping) != Path(common):
                raise ValueError(f"Source repository would also move: {common}")
            links.extend(found)
            moves.append(dict(source=str(source), target=str(target), common=common,
                              identity=list(identity(source))))
    return dict(version=1, moves=moves, links=links, parents=parents)


def identity(path: Path) -> tuple[int, int]:
    st = path.stat()
    return st.st_dev, st.st_ino


def validate_plan(plan: dict, mapping: dict[Path, Path], ws: Path) -> None:
    jobs = ws / "agent_jobs"
    if any((Path(a), Path(b)) != (jobs, mapping[jobs]) for a, b in plan["parents"]):
        raise ValueError("Unexpected split namespace in manifest")
    for step in plan["moves"]:
        old, new = Path(step["source"]), Path(step["target"])
        if old not in mapping and old.parent != jobs:
            raise ValueError(f"Source outside selected namespaces: {old}")
        if ".." in old.parts or new != redirect(old, mapping):
            raise ValueError(f"Destination differs from layout: {new}")
    inverse = {new: old for old, new in mapping.items()}
    for step in plan["links"]:
        path = Path(step["path"])
        if ".." in path.parts or redirect(path, inverse) == path:
            raise ValueError(f"Link outside selected namespaces: {path}")
        old_target = target_path(step["old"])
        if old_target.is_absolute():
            expected = redirect(old_target, mapping)
        else:
            origin = redirect(path, inverse).parent / old_target
            expected = Path(os.path.relpath(redirect(Path(os.path.abspath(origin)), mapping), path.parent))
        if expected != Path(step["new"]):
            raise ValueError(f"Link destination differs from layout: {path}")


def perform_moves(plan: dict) -> None:
    for old_s, new_s in plan["parents"]:
        plain_ancestors(Path(new_s))
        Path(new_s).mkdir(parents=True, exist_ok=True)
    for step in plan["moves"]:
        old, new = Path(step["source"]), Path(step["target"])
        plain_ancestors(old.parent)
        plain_ancestors(new.parent)
        if os.path.lexists(new):
            if os.path.lexists(old) or link_kind(new) or list(identity(new)) != step["identity"]:
                raise ValueError(f"Conflicting destination: {new}")
            continue
        plain_ancestors(old)
        if list(identity(old)) != step["identity"]:
            raise ValueError(f"Source identity changed: {old}")
        new.parent.mkdir(parents=True, exist_ok=True)
        if identity(old)[0] != identity(new.parent)[0]:
            raise ValueError(f"Same-volume rename required: {old} -> {new}")
        if step["common"]:
            actual_common = git("-C", str(old), "rev-parse", "--path-format=absolute", "--git-common-dir")
            if Path(actual_common) != Path(step["common"]):
                raise ValueError(f"Git registration changed: {old}")
            git("--git-dir", step["common"], "worktree", "move", str(old), str(new))
        else:
            old.rename(new)
        if list(identity(new)) != step["identity"]:
            raise ValueError(f"Unexpected destination identity: {new}")
    for old_s, _ in plan["parents"]:
        old = Path(old_s)
        if old.exists():
            old.rmdir()


def remove_link(path: Path, kind: str) -> None:
    if link_kind(path) != kind:
        raise ValueError(f"Link changed: {path}")
    if kind == "junction":
        path.rmdir()
    else:
        path.unlink()


def norm_target(raw: str) -> str:
    return os.path.normcase(os.path.normpath(target_path(raw)))


def create_junction(path: Path, target: str) -> None:
    import _winapi
    try:
        _winapi.CreateJunction(target, str(path))
    except FileNotFoundError:
        # CreateJunction opens the target; existing QA fixtures can contain
        # intentional dangling junctions. cmd's built-in supports these.
        # Keep both paths in environment values, outside the command syntax.
        if os.path.exists(target):
            raise
        command = 'cmd.exe /d /v:on /c mklink /J "!AOITALK_LAYOUT_LINK!" "!AOITALK_LAYOUT_TARGET!"'
        subprocess.run(command, executable=str(Path(os.environ["SystemRoot"]) / "System32/cmd.exe"),
                       env={**os.environ, "AOITALK_LAYOUT_LINK": str(path), "AOITALK_LAYOUT_TARGET": target},
                       capture_output=True, check=True)


def apply_links(plan: dict) -> None:
    for step in plan["links"]:
        path = Path(step["path"])
        plain_ancestors(path.parent)
        # The backup survives a crash between rename and link creation.
        backup = path.with_name(".aoi-layout-" + uuid.uuid5(uuid.NAMESPACE_URL, str(path)).hex[:16])
        kind = step["kind"]
        if os.path.lexists(backup):
            if link_kind(backup) != kind or os.readlink(backup) != step["old"]:
                raise ValueError(f"Unexpected link backup: {backup}")
        if os.path.lexists(path):
            if link_kind(path) != kind:
                raise ValueError(f"Link changed: {path}")
            current = os.readlink(path)
            if norm_target(current) == norm_target(step["new"]):
                if os.path.lexists(backup):
                    remove_link(backup, kind)
                continue
            if current != step["old"] or os.path.lexists(backup):
                raise ValueError(f"Link target changed: {path}")
            path.rename(backup)
        elif not os.path.lexists(backup):
            raise ValueError(f"Missing link: {path}")
        try:
            if kind == "junction":
                create_junction(path, step["new"])
            else:
                os.symlink(step["new"], path, target_is_directory=(kind == "dirlink"))
            if norm_target(os.readlink(path)) != norm_target(step["new"]):
                raise ValueError(f"Link verification failed: {path}")
        except BaseException:
            if not os.path.lexists(path):
                backup.rename(path)
            raise
        remove_link(backup, kind)


def prune_empty_tree(root: Path) -> bool:
    if not os.path.lexists(root) or link_kind(root) or not root.is_dir():
        return False
    dirs = [root]
    for parent in dirs:
        for child in parent.iterdir():
            if link_kind(child) or not child.is_dir():
                return False
            dirs.append(child)
    for parent in reversed(dirs):
        parent.rmdir()
    return True


def save_manifest(path: Path, value: dict) -> None:
    plain_ancestors(path.parent)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with tmp.open("x", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def change_value(value, mapping: dict[Path, Path], key: str = ""):
    if isinstance(value, dict):
        return {k: (v if k in {"proxy_approval", "execution_manifest", "resolved_execution_manifest", "binding_snapshot"}
                    else change_value(v, mapping, k)) for k, v in value.items()}
    if isinstance(value, list):
        return [change_value(v, mapping, key) for v in value]
    if not isinstance(value, str) or not value or any(c in value for c in "\r\n\0"):
        return value
    if key not in {"path", "cwd", "workspace", "root", "read_paths", "write_paths", "read_roots", "write_roots", "allowed_paths"} and not key.endswith(
        ("_path", "_root", "_dir", "_directory", "_cwd")
    ):
        return value
    path = Path(value)
    if not path.is_absolute():
        return value
    updated = redirect(path, mapping)
    if updated == path:
        return value
    return updated.as_posix() if os.name == "nt" and "/" in value and "\\" not in value else str(updated)


# Only mutable location records consumed by the runtime. Never rewrite prose,
# signed execution manifests, published artifact identities, or event history.
DB_FIELDS = {
    "agent_jobs": {"workspace_json": True},
    "agent_job_artifacts": {"path": False, "metadata_json": True},
    "agent_work_items": {"output_json": True},
    "agent_runs": {"run_metadata": True},
}


def update_locations(session, mapping, apply: bool) -> dict:
    from sqlalchemy import text
    counts = {}
    selected = {"agent_runs": ("api_llm_workspace", "api_llm_job_workspace"),
                "agent_work_items": ("in_place_facts", "candidate_facts")}
    for table, fields in DB_FIELDS.items():
        for col, structured in fields.items():
            # The database may contain JSON-escaped backslashes, so select by
            # namespace component and let change_value enforce the exact prefix.
            candidates = [f"%{path.name}%" for path in mapping if path.name in {
                *AGENT, "_client_engagements", "_agent_dialogues", *("_app_" + n for n in APP_NAMES)
            }]
            keys = selected.get(table, ())
            prefilter = f'("{col}"::jsonb ?| CAST(:keys AS text[])) AND ' if keys else ""
            params = {"patterns": candidates}
            if keys:
                params["keys"] = list(keys)
            rows = session.execute(text(f'SELECT id,"{col}" FROM "{table}" WHERE {prefilter}"{col}"::text LIKE ANY(:patterns)'),
                                   params).all()
            changed = 0
            for row_id, original in rows:
                if keys:
                    updated = {**original, **{k: change_value(original[k], mapping) for k in keys if k in original}}
                else:
                    updated = change_value(original, mapping, "path")
                if updated == original:
                    continue
                changed += 1
                if apply:
                    statement = f'UPDATE "{table}" SET "{col}"='
                    statement += 'CAST(:v AS json)' if structured else ':v'
                    session.execute(text(statement + ' WHERE id=:id'),
                                    {"v": json.dumps(updated, ensure_ascii=False) if structured else updated, "id": row_id})
            if changed:
                counts[f"{table}.{col}"] = changed
    return counts


def check_client_root(ws: Path) -> None:
    explicit = os.environ.get("AOITALK_CLIENT_WORKSPACES_DIR")
    if explicit and Path(str(explicit)).expanduser().resolve() == ws / "_client_engagements":
        raise ValueError("Explicit client workspace setting points at the old namespace. "
                         "Update that setting before migrating.")


def check_registered_repositories(session, mapping: dict[Path, Path]) -> None:
    from sqlalchemy import text
    for value in session.execute(text("SELECT path FROM app_repositories WHERE path IS NOT NULL")).scalars():
        path = Path(value)
        if path.is_absolute() and redirect(path, mapping) != path:
            raise ValueError(f"Registered repository identity includes its physical path: {path}. "
                             "Migrate this repository through its owning registry first.")


def ensure_idle(session, ws: Path) -> None:
    from scripts.maintenance.workspace_layout_app_activity import ensure_app_idle
    ensure_app_idle(session, ws)
    from sqlalchemy import text
    active = session.execute(text("SELECT count(*) FROM agent_jobs WHERE status NOT IN "
                                  "('succeeded','failed','cancelled')")).scalar_one()
    if active:
        raise RuntimeError(f"{active} unfinished agent jobs; allow them to finish before relocating worktrees")


def prune_terminal_scratch(session, jobs: Path) -> int:
    from sqlalchemy import text
    if not jobs.is_dir():
        return 0
    count = 0
    for job_id, cfg in session.execute(text("SELECT id,workspace_json FROM agent_jobs WHERE status IN "
                                             "('succeeded','failed','cancelled')")):
        cfg = cfg or {}
        if cfg.get("keep") or cfg.get("repo_path") or cfg.get("mode") == "in_place":
            continue
        candidate = jobs / str(job_id)
        if cfg.get("path") and Path(cfg["path"]) != candidate:
            continue
        if (os.path.lexists(candidate) and not link_kind(candidate)
                and candidate.is_dir() and not any(candidate.iterdir())):
            candidate.rmdir()
            count += 1
    return count


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--installation-root", type=Path, default=ROOT)
    parser.add_argument("--workspace-root", type=Path)
    parser.add_argument("--data-root", type=Path)
    parser.add_argument("--archive-reviewed-qa", action="store_true",
                        help="Preserve reviewed top-level _tmp and _canary outside workspaces")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--writers-stopped", action="store_true")
    args = parser.parse_args()
    if args.apply and not args.writers_stopped:
        parser.error("--apply requires stopped workspace writers and --writers-stopped")
    from dotenv import load_dotenv
    from sqlalchemy import text
    install = args.installation_root.absolute()
    load_dotenv(install / ".env")
    from src.services.agent_storage import data_root
    from src.memory.database import get_database_manager
    configured_ws = Path(os.environ.get("AOITALK_WORKSPACES_DIR") or "workspaces").expanduser()
    ws = (args.workspace_root or install / configured_ws).absolute()
    configured_data = Path(os.environ.get("AOITALK_DATA_DIR") or "data").expanduser()
    data = (args.data_root or (install / configured_data if args.installation_root != ROOT else data_root())).absolute()
    for path in (ws, data):
        plain_ancestors(path)
    mapping = namespaces(ws, data)
    mapping[ws / "_agent_dialogues"] = data / "agents/legacy-dialogues"
    if args.archive_reviewed_qa:
        mapping[ws / "_tmp"] = install / "temp/workspace-archive/legacy-tmp"
        mapping[ws / "_canary"] = install / "artifacts/qa-runs/workspace-legacy-canary"
    if data.is_relative_to(ws) or ws.is_relative_to(data):
        raise ValueError("Data root and workspace root must be distinct trees")
    manifest = data / "maintenance/workspace-layout-v2.json"
    plain_ancestors(manifest.parent)
    expected = {str(k): str(v) for k, v in mapping.items()}
    with get_database_manager().SyncSessionLocal() as session, session.begin():
        if not args.apply:
            session.execute(text("SET TRANSACTION READ ONLY"))
        if not session.execute(text("SELECT pg_try_advisory_xact_lock(183857269, 2)")).scalar_one():
            raise RuntimeError("Another workspace layout migration is active")
        if manifest.exists():
            if link_kind(manifest):
                raise ValueError("Unexpected migration manifest link")
            plan = json.loads(manifest.read_text(encoding="utf-8"))
            if plan.get("version") != 1 or plan.get("mapping") != expected:
                raise ValueError("Stored migration plan does not match the selected roots/options")
        else:
            plan = plan_moves(mapping, ws)
            plan["mapping"] = expected
        check_client_root(ws)
        check_registered_repositories(session, mapping)
        validate_plan(plan, mapping, ws)
        if plan.get("complete"):
            regenerated = [p.name for p in mapping if os.path.lexists(p)]
            if regenerated:
                raise ValueError(f"Legacy namespaces reappeared after migration: {regenerated}")
            print(json.dumps({"mode": "already-migrated", "remaining_legacy": []}))
            return 0
        if args.apply:
            ensure_idle(session, ws)
            if not manifest.exists():
                save_manifest(manifest, plan)
            if not plan.get("filesystem_complete"):
                perform_moves(plan)
                apply_links(plan)
                plan["filesystem_complete"] = True
                save_manifest(manifest, plan)
        db = update_locations(session, mapping, args.apply)
        summary = dict(mode="apply" if args.apply else "dry-run", moves=len(plan["moves"]),
                       git_worktrees=sum(bool(s["common"]) for s in plan["moves"]),
                       relink=len(plan["links"]), changed_rows=db)
        if args.apply:
            summary["removed_empty_scratch"] = prune_terminal_scratch(session, data / "agents/jobs")
            summary["removed_empty_legacy"] = [
                p.name for p in (ws / "cache", ws / ".local") if prune_empty_tree(p)
            ]
    if args.apply and not plan.get("complete"):
        plan["complete"] = True
        save_manifest(manifest, plan)
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
