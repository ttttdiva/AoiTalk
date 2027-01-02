"""Isolated, authenticated Agent QA runtime (never a production launcher).

Run with the repository venv Python. Commands:
  prepare [--node PATH] [--postgres-bin PATH]
  start --manifest PATH
  upgrade --manifest PATH
  refresh-frontend --manifest PATH
  check --manifest PATH
  browser --manifest PATH
  verify-journey --manifest PATH
  concurrency --manifest PATH  (owned app helpers must be stopped)
  migration-test --manifest PATH
  recovery-check --manifest PATH
  ui-smoke --manifest PATH  (copies only the two reviewed UI repair files)
  cleanup --manifest PATH  (drops only the owned DB and removes private files)
  stop --manifest PATH [--drop-database]

prepare uses an existing PostgreSQL admin credential only when PGPASSWORD is
explicitly available. Otherwise it creates a task-owned PostgreSQL cluster.
No live database migration, auth bypass, provider call, or canonical CI runner
is used. Next sources are copied to the run directory to isolate generated
next-env/tsconfig/build files; installed node_modules are linked read-only by
convention. Re-run prepare for a fresh source snapshot and clean fixtures.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import ipaddress
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
from uuid import UUID, uuid4


REPO = Path(__file__).resolve().parents[2]
QA_SESSION_COOKIE_NAME = "aoitalk_qa_session"
SCRIPT = Path(__file__).resolve()
PREFIX = "aoitalk_test_agent_"
IDENTIFIER = re.compile(r"aoitalk_test_agent_[0-9a-f]{32}\Z")
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
sys.dont_write_bytecode = True
sys.path.insert(0, str(REPO))


def check_identity(value: str) -> str:
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise ValueError("Refusing a database outside the exact QA UUID namespace")
    return value


def qa_run_path(name: str, repository: Path | None = None) -> Path:
    """Return the exact per-checkout run path under the current OS temp root."""
    safe_name = check_identity(name)
    repo_root = Path(repository if repository is not None else REPO).resolve()
    temp_root = Path(tempfile.gettempdir()).absolute()
    if _has_link_or_reparse_component(temp_root):
        raise ValueError("QA temp path cannot use a symlink or reparse point")
    temp_root = temp_root.resolve()
    repo_key = hashlib.sha256(os.path.normcase(str(repo_root)).encode("utf-8")).hexdigest()
    parent = temp_root / "aoitalk-qa-runs" / repo_key
    if _has_link_or_reparse_component(parent):
        raise ValueError("QA scratch parent cannot use a symlink or reparse point")
    if parent.resolve().is_relative_to(repo_root):
        raise ValueError("QA output directory must stay outside the repository")
    return parent / safe_name

def qa_artifact_path(name: str, repository: Path | None = None) -> Path:
    """Resolve the retained evidence bundle for a completed QA run."""
    safe_name = check_identity(name)
    repo_root = Path(repository if repository is not None else REPO).resolve()
    parent = (repo_root / "artifacts" / "qa-runs").resolve()
    if not parent.is_relative_to(repo_root):
        raise ValueError("QA evidence directory must stay inside the repository")
    return parent / safe_name


def _is_link_or_reparse(path: Path) -> bool:
    """Return true for symlinks, junctions, and Windows reparse entries."""

    try:
        if path.is_symlink():
            return True
        is_junction = getattr(path, "is_junction", None)
        if callable(is_junction) and is_junction():
            return True
        item_stat = path.lstat()
        return bool(
            getattr(item_stat, "st_file_attributes", 0)
            & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        )
    except FileNotFoundError:
        return False
    except (OSError, RuntimeError):
        return True


def _has_link_or_reparse_component(path: Path) -> bool:
    """Inspect existing lexical path components without following them."""

    path = Path(path)
    current = Path(path.anchor)
    for component in path.parts[1:]:
        current = current / component
        if _is_link_or_reparse(current):
            return True
    return False


def _iter_owned_entries(root: Path):
    """Walk a QA run without descending through reparse entries."""

    pending = [Path(root)]
    while pending:
        current = pending.pop()
        try:
            entries = list(current.iterdir())
        except OSError:
            raise
        for entry in entries:
            yield entry
            if entry.is_dir() and not _is_link_or_reparse(entry):
                pending.append(entry)


def read_qa_credentials() -> tuple[str, str]:
    from dotenv import dotenv_values

    values = dotenv_values(REPO / ".env.qa-login", interpolate=False)
    username = values.get("AOITALK_QA_ADMIN_USERNAME")
    password = values.get("AOITALK_QA_ADMIN_PASSWORD")
    if not username or not password:
        raise RuntimeError(".env.qa-login must define the QA admin username/password")
    return username, password


def write_json(path: Path, value: dict) -> None:
    # Only task-created artifacts; never a repository configuration file.
    temporary = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    try:
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.chmod(0o600)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def migration_hashes() -> dict[str, str]:
    return {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted((REPO / "alembic/versions").glob("*.py"))}


def source_provenance() -> dict:
    def git(*args):
        return subprocess.check_output(["git", "-C", str(REPO), *args], creationflags=HIDDEN, stderr=subprocess.PIPE)
    names = set(filter(None, (git("diff", "HEAD", "--name-only", "-z") +
        git("ls-files", "--others", "--exclude-standard", "-z")).decode("utf-8").split("\0")))
    return {"head": git("rev-parse", "HEAD").decode().strip(),
        "dirty_file_sha256": {name: hashlib.sha256((REPO / name).read_bytes()).hexdigest()
            if (REPO / name).is_file() else None for name in sorted(names)},
        "captured_at_utc": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat()}


def load_manifest(path: Path) -> dict:
    candidate = Path(path)
    if _has_link_or_reparse_component(candidate) or _is_link_or_reparse(candidate):
        raise ValueError("QA manifest path cannot use a symlink or reparse point")
    try:
        path = candidate.resolve(strict=True)
        data = json.loads(path.read_text(encoding="utf-8"))
        name = check_identity(data["database"])
        output_path = Path(data["output_dir"])
        if _has_link_or_reparse_component(output_path) or _is_link_or_reparse(output_path):
            raise ValueError("QA output path cannot use a symlink or reparse point")
        if (data.get("harness") != "ai_agent_qa" or data.get("schema") != "public"
                or path.name != "manifest.json" or path.parent.name != name
                or output_path.resolve() != path.parent
                or Path(data["repo"]).resolve() != REPO):
            raise ValueError("QA manifest identity/path mismatch")
        if name != PREFIX + UUID(data["run_id"]).hex:
            raise ValueError("QA database name and run UUID disagree")
        if data["pg_host"] != "127.0.0.1":
            raise ValueError("QA PostgreSQL must be loopback")
        for key in ("pg_port", "backend_port", "frontend_port"):
            if type(data[key]) is not int or not 1024 <= data[key] <= 65535:
                raise ValueError("QA port invalid")
        if len({data[key] for key in ("pg_port", "backend_port", "frontend_port")}) != 3:
            raise ValueError("QA ports must be distinct")
        if data["backend_port"] in (3000, 3002) or data["frontend_port"] in (3000, 3002):
            raise ValueError("Existing application ports are forbidden")
        return data
    except (OSError, UnicodeError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, ValueError) and str(exc).startswith(("QA ", "Existing ", "Refusing ")):
            raise
        raise ValueError("QA manifest identity/path mismatch") from exc


def choose_port(excluded=()) -> int:
    for _ in range(30):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        if port not in {3000, 3002, 5432, *excluded}:
            return port
    raise RuntimeError("Could not allocate a dedicated local port")


def assert_port_free(port: int) -> None:
    with socket.socket() as sock:
        if os.name == "nt":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        sock.bind(("127.0.0.1", port))


def local_settings() -> dict:
    from dotenv import dotenv_values

    values = dict(dotenv_values(REPO / ".env", interpolate=False))
    return {
        "host": "127.0.0.1",
        "port": int(values.get("POSTGRES_PORT") or 5432),
        "user": values.get("POSTGRES_USER") or "aoitalk",
        "password": values.get("POSTGRES_PASSWORD") or "",
        "admin_password": os.environ.get("PGPASSWORD") or values.get("PGPASSWORD"),
    }


def child_environment(manifest: dict, private: dict) -> dict[str, str]:
    # Explicit OS/tool environment only. Never inherit provider credentials or
    # *_FILE settings and never reload the repository .env in a QA child.
    allowed = {"SYSTEMROOT", "WINDIR", "PROGRAMDATA", "PATH", "PATHEXT", "TEMP", "TMP", "COMSPEC",
               "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)",
               "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "HOMEDRIVE", "HOMEPATH"}
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    root = Path(manifest["output_dir"])
    from urllib.parse import quote

    user, password = private["pg_user"], private["pg_password"]
    env.update({
        "PYTHONPATH": str(REPO), "PYTHONUNBUFFERED": "1", "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHON_DOTENV_DISABLED": "1", "AOITALK_PROFILE": "personal", "AIVTUBER_ENV": "personal",
        "POSTGRES_HOST": manifest["pg_host"], "POSTGRES_PORT": str(manifest["pg_port"]),
        "POSTGRES_USER": user, "POSTGRES_PASSWORD": password, "POSTGRES_DB": check_identity(manifest["database"]),
        "DATABASE_URL": f"postgres://{quote(user, safe='')}:{quote(password, safe='')}@127.0.0.1:{manifest['pg_port']}/{manifest['database']}",
        "PGOPTIONS": "-c search_path=public", "AOITALK_REQUIRE_DATABASE": "true",
        "AOITALK_ALLOW_UNAUTHENTICATED_DEV": "false",
        "FEATURE_AUTONOMOUS_AGENT_RUNTIME": "true",
        "FEATURE_CODE_AGENT": "false",
        "FEATURE_VOICE_INPUT": "true" if manifest.get("phone_fixture") else "false",
        "FEATURE_TTS_OUTPUT": "true" if manifest.get("phone_fixture") else "false",
        "FEATURE_DISCORD_BOT": "false", "FEATURE_CRAWLER_STATUS": "false",
        "FEATURE_ENTERTAINMENT": "false", "FEATURE_REMOTE_SERVER_VIEW": "false",
        "AOITALK_WORKSPACES_DIR": str(root / "workspaces"), "AOITALK_DATA_DIR": str(root / "data"),
        "AOITALK_FIELD_CRYPTO_ALLOW_ENV_KEY": "true", "AOITALK_FIELD_CRYPTO_KEY_B64": private["field_key"],
        "AOITALK_WEB_AUTH_SECRET": private["web_secret"], "NEXTAUTH_SECRET": private["next_secret"],
        "AOITALK_SESSION_COOKIE_NAME": QA_SESSION_COOKIE_NAME,
        "AUTH_SECRET": private["next_secret"], "AOITALK_JWT_SECRET": private["jwt_secret"],
        "INTERNAL_API_KEY": private["internal_key"],
        "PYTHON_API_URL": f"http://127.0.0.1:{manifest['backend_port']}",
        "NEXT_PUBLIC_AOITALK_WS_PORT": str(manifest["backend_port"]),
        "NEXTJS_URL": f"http://127.0.0.1:{manifest['frontend_port']}",
        "AOITALK_CORS_ORIGINS": f"http://127.0.0.1:{manifest['frontend_port']}",
        "NEXT_DIST_DIR": ".next-agent-qa", "NEXT_TELEMETRY_DISABLED": "1",
        "AOITALK_AGENT_QA_MANIFEST": str(root / "manifest.json"),
        "HF_HOME": str(root / "model-cache"), "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1",
    })
    # Operator-declared, non-secret overrides for one QA run (for example
    # CLAUDE_BIN pointing at an absent executable for a fallback gate).
    for key, value in (manifest.get("extra_env") or {}).items():
        env[str(key)] = str(value)
    return env


def private_state(manifest: dict) -> dict:
    state = json.loads((Path(manifest["output_dir"]) / ".runtime-private.json").read_text(encoding="utf-8"))
    if not manifest["dedicated_cluster"]:
        # Existing installation credentials remain solely at their original
        # source; do not copy them into a QA artifact.
        settings = local_settings()
        state.update(pg_password=settings["password"], admin_password=settings["admin_password"])
    return state


def pg_connect(manifest: dict, private: dict, *, admin=False, maintenance=False):
    import psycopg2

    return psycopg2.connect(host="127.0.0.1", port=manifest["pg_port"],
        user=private["admin_user" if admin else "pg_user"],
        password=private["admin_password" if admin else "pg_password"],
        dbname="postgres" if maintenance else check_identity(manifest["database"]), connect_timeout=5)


def run_logged(argv, *, cwd, env, log: Path, timeout=180) -> None:
    with log.open("ab") as stream:
        process = subprocess.Popen([str(x) for x in argv], cwd=cwd, env=env, stdout=stream,
            stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, creationflags=HIDDEN)
        try:
            code = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            import psutil
            with contextlib.suppress(psutil.NoSuchProcess):
                parent = psutil.Process(process.pid)
                owned = parent.children(recursive=True)
                for child in reversed(owned):
                    with contextlib.suppress(psutil.NoSuchProcess):
                        child.terminate()
                parent.terminate()
                psutil.wait_procs([*owned, parent], timeout=5)
            raise RuntimeError(f"QA command timed out; owned helpers stopped; see {log.name}") from None
    if code:
        raise RuntimeError(f"QA command failed ({code}); see {log.name}")


def _prepare_has_active_process(root: Path, manifest: dict) -> bool:
    """Fail closed when any process may still own a QA run directory.

    This is deliberately inspection-only.  Prepare interruption cleanup never
    terminates a process, because a PID may have been reused or may belong to
    another QA/app run.  A later explicit ``stop`` command performs the
    existing ownership checked termination flow.
    """

    try:
        import psutil

        known_pids: set[int] = set()
        for info in (manifest.get("processes") or {}).values():
            if not isinstance(info, dict) or type(info.get("pid")) is not int:
                return True
            known_pids.add(info["pid"])
        postgres_pid = manifest.get("postgres_pid")
        if postgres_pid is not None:
            if type(postgres_pid) is not int:
                return True
            known_pids.add(postgres_pid)
        pid_file = root / "postgres" / "postmaster.pid"
        if pid_file.is_file() and not _is_link_or_reparse(pid_file):
            try:
                pid = int(pid_file.read_text(encoding="utf-8").splitlines()[0])
            except (OSError, UnicodeError, ValueError, IndexError):
                return True
            known_pids.add(pid)
        for pid in known_pids:
            try:
                psutil.Process(pid)
            except psutil.NoSuchProcess:
                continue
            except (OSError, psutil.Error):
                return True
            return True
        # Also inspect command lines for an unrecorded helper.  If process
        # enumeration itself is unavailable, retain the run for an operator.
        for process in psutil.process_iter(["pid", "cmdline"]):
            try:
                if process.pid == os.getpid():
                    continue
                command = " ".join(str(item) for item in (process.info.get("cmdline") or []))
                if command and str(root) in command:
                    return True
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
            except (OSError, psutil.Error):
                return True
    except ImportError:
        return True
    return False


def _drop_owned_prepare_database(manifest: dict, private: dict) -> bool:
    """Drop only a database carrying this prepare run's exact marker."""

    if manifest.get("dedicated_cluster"):
        # A dedicated cluster's database is physically owned by the run
        # directory.  The caller already checked that its postmaster is not
        # active, so removing the run directory is the bounded cleanup.
        return True
    try:
        from psycopg2 import sql

        with contextlib.closing(pg_connect(manifest, private, admin=True, maintenance=True)) as connection:
            connection.autocommit = True
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT shobj_description(oid, 'pg_database') FROM pg_database WHERE datname=%s",
                    (manifest["database"],),
                )
                row = cursor.fetchone()
                # A crash can happen after CREATE DATABASE returns but before
                # the manifest status is advanced.  The database query is the
                # source of truth in that window.  Absence means another
                # cleanup already removed this task-owned database; continue
                # with scratch cleanup.  Any present database still needs the
                # exact run marker.
                if row is None:
                    return True
                if row[0] != "ai_agent_qa:" + manifest["run_id"]:
                    return False
                # Do not force-drop active connections.  If another process
                # still references this database, preserve the run for the
                # explicit operator cleanup path.
                cursor.execute(
                    sql.SQL("DROP DATABASE {} ").format(
                        sql.Identifier(check_identity(manifest["database"]))
                    )
                )
    except Exception:
        return False
    return True


def _cleanup_failed_prepare(root: Path, manifest: dict | None, private: dict | None, *, created: bool = False) -> bool:
    """Remove an interrupted prepare only while its ownership is provable."""

    if not created:
        return False
    if manifest is None or private is None:
        # Failure before the manifest/private state is written leaves only an
        # empty directory created by this invocation.  Remove that exact
        # collision-free path; retain anything containing unknown content.
        if manifest is not None or private is not None:
            return False
        try:
            safe_name = check_identity(Path(root).name)
            expected_root = qa_run_path(safe_name)
            if (
                Path(root).absolute() != expected_root.absolute()
                or _has_link_or_reparse_component(expected_root)
                or _is_link_or_reparse(expected_root)
                or not expected_root.is_dir()
                or any(expected_root.iterdir())
            ):
                return False
            expected_root.rmdir()
            return True
        except (OSError, ValueError, RuntimeError):
            return False
    try:
        name = check_identity(manifest["database"])
        expected_root = qa_run_path(name)
        if Path(root).absolute() != expected_root.absolute():
            return False
        if _has_link_or_reparse_component(expected_root) or _is_link_or_reparse(expected_root):
            return False
        manifest_path = expected_root / "manifest.json"
        loaded = load_manifest(manifest_path)
        if (
            loaded.get("run_id") != manifest.get("run_id")
            or loaded.get("database") != manifest.get("database")
            or Path(loaded.get("output_dir", "")).resolve() != expected_root.resolve()
        ):
            return False
        if _prepare_has_active_process(expected_root, loaded):
            return False
        # Always inspect the shared-cluster database marker.  ``status`` may
        # still be ``allocated`` when preparation was interrupted immediately
        # after CREATE DATABASE.
        if not _drop_owned_prepare_database(loaded, private):
            return False
        # A reparse entry can redirect a recursive delete.  The one known
        # producer link is the frontend dependency junction; unlinking that
        # link preserves the source node_modules tree.
        for entry in _iter_owned_entries(expected_root):
            if _is_link_or_reparse(entry):
                if entry.relative_to(expected_root).as_posix().casefold() != "frontend/node_modules":
                    return False
                entry.unlink()
        shutil.rmtree(expected_root, ignore_errors=False)
        return not expected_root.exists()
    except (OSError, ValueError, KeyError, RuntimeError):
        return False


def prepare(args) -> Path:
    read_qa_credentials()  # Fail before allocating resources; never print values.
    node = args.node or shutil.which("node")
    if not node or not Path(node).is_file():
        raise RuntimeError("Provide --node with the installed node executable")
    pg_bin = Path(args.postgres_bin)
    run_id = uuid4()
    name = check_identity(PREFIX + run_id.hex)
    root = qa_run_path(name)
    manifest: dict | None = None
    private: dict | None = None
    created = False
    try:
        if _has_link_or_reparse_component(root.parent):
            raise RuntimeError("QA scratch parent cannot use a symlink or reparse point")
        root.parent.mkdir(parents=True, exist_ok=True)
        root.mkdir(mode=0o700)
        created = True
        settings = local_settings()
        dedicated_cluster = not settings["admin_password"]
        pg_port = choose_port() if dedicated_cluster else settings["port"]
        backend_port = choose_port([pg_port])
        frontend_port = choose_port([pg_port, backend_port])
        manifest = {"harness": "ai_agent_qa", "run_id": str(run_id), "database": name, "schema": "public",
            "repo": str(REPO), "output_dir": str(root), "pg_host": "127.0.0.1", "pg_port": pg_port,
            "backend_port": backend_port, "frontend_port": frontend_port,
            "backend_url": f"http://127.0.0.1:{backend_port}", "frontend_url": f"http://127.0.0.1:{frontend_port}",
            "node": str(Path(node).resolve()), "postgres_bin": str(pg_bin.resolve()),
            "dedicated_cluster": dedicated_cluster, "status": "allocated", "processes": {},
            "provider_mode": args.provider_mode,
            "provider_evidence": "deterministic_test_only; live suppliers UNVERIFIED"}
        private = {key: secrets.token_urlsafe(40) for key in
            ("web_secret", "next_secret", "jwt_secret", "internal_key", "fixture_api_key")}
        private["field_key"] = base64.b64encode(secrets.token_bytes(32)).decode()
        private.update({"pg_user": "aoitalk_qa" if dedicated_cluster else settings["user"],
            "pg_password": secrets.token_urlsafe(32) if dedicated_cluster else settings["password"],
            "admin_user": "qa_cluster_admin" if dedicated_cluster else "postgres",
            "admin_password": secrets.token_urlsafe(32) if dedicated_cluster else settings["admin_password"]})
        write_json(root / "manifest.json", manifest)
        write_json(root / ".runtime-private.json", private if dedicated_cluster else
            {key: value for key, value in private.items() if key not in ("pg_password", "admin_password")})
        env = child_environment(manifest, private)
        if dedicated_cluster:
            pwfile = root / ".initdb-password"
            pwfile.write_text(private["admin_password"], encoding="utf-8")
            pwfile.chmod(0o600)
            try:
                run_logged([pg_bin / "initdb.exe", "-D", root / "postgres", "-U", private["admin_user"],
                    "--auth=scram-sha-256", "--encoding=UTF8", "--locale=C", f"--pwfile={pwfile}"],
                    cwd=root, env=env, log=root / "postgres-init.log")
            finally:
                pwfile.unlink(missing_ok=True)
            run_logged([pg_bin / "pg_ctl.exe", "-D", root / "postgres", "-l", root / "postgres.log",
                "-o", f"-h 127.0.0.1 -p {pg_port} -c max_connections=60", "-w", "start"],
                cwd=root, env=env, log=root / "postgres-init.log")
            manifest["postgres_pid"] = int((root / "postgres" / "postmaster.pid").read_text().splitlines()[0])
            write_json(root / "manifest.json", manifest)
        from psycopg2 import sql

        with contextlib.closing(pg_connect(manifest, private, admin=True, maintenance=True)) as connection:
            connection.autocommit = True
            with connection.cursor() as cursor:
                if dedicated_cluster:
                    cursor.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD %s NOSUPERUSER NOCREATEDB NOCREATEROLE").format(sql.Identifier(private["pg_user"])), (private["pg_password"],))
                cursor.execute(sql.SQL("CREATE DATABASE {} OWNER {} TEMPLATE template0 ENCODING 'UTF8'").format(sql.Identifier(name), sql.Identifier(private["pg_user"])))
                cursor.execute(sql.SQL("COMMENT ON DATABASE {} IS %s").format(sql.Identifier(name)), ("ai_agent_qa:" + str(run_id),))
        manifest["status"] = "database_created"
        manifest["migration_source_sha256"] = migration_hashes()
        manifest["source_before_prepare"] = source_provenance()
        write_json(root / "manifest.json", manifest)
        run_logged([sys.executable, SCRIPT, "_seed", "--manifest", root / "manifest.json"], cwd=root,
            env=env, log=root / "migration-seed.log", timeout=300)
        manifest = load_manifest(root / "manifest.json")
        if manifest["migration_source_sha256"] != migration_hashes():
            raise RuntimeError("Migration sources changed during preparation; rebuild after the owner finishes")
        snapshot_frontend(manifest)
        manifest["source_after_prepare"] = source_provenance()
        manifest["status"] = "prepared"
        write_json(root / "manifest.json", manifest)
        return root / "manifest.json"
    except BaseException:
        _cleanup_failed_prepare(root, manifest, private, created=created)
        raise


def snapshot_frontend(manifest: dict) -> None:
    root = Path(manifest["output_dir"])
    source = REPO / "frontend"
    destination = root / "frontend"
    if destination.exists():
        raise RuntimeError("Refusing to overwrite an existing frontend snapshot")
    shutil.copytree(source, destination, ignore=shutil.ignore_patterns(
        "node_modules", ".next*", ".env*", "playwright-report*", "test-results*", "*.tsbuildinfo", ".git"))
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(source / "node_modules"), str(destination / "node_modules"))
    else:
        (destination / "node_modules").symlink_to(source / "node_modules", target_is_directory=True)
    copy_frontend_shared_resources(root)


# Repository resources imported by frontend sources through relative paths
# outside ``frontend/`` (for example ``../../../../resources/chat-background``).
FRONTEND_SHARED_RESOURCES = ("resources/chat-background", "shared")


def copy_frontend_shared_resources(root: Path) -> None:
    for relative in FRONTEND_SHARED_RESOURCES:
        shutil.copytree(REPO / relative, root / relative, dirs_exist_ok=True)


def refresh_frontend(manifest: dict) -> None:
    if manifest["processes"]:
        raise RuntimeError("Stop owned QA helpers before refreshing the frontend source snapshot")
    root = Path(manifest["output_dir"])
    shutil.copytree(REPO / "frontend", root / "frontend", dirs_exist_ok=True,
        ignore=shutil.ignore_patterns("node_modules", ".next*", ".env*", "playwright-report*", "test-results*", "*.tsbuildinfo", ".git"))
    copy_frontend_shared_resources(root)
    manifest["source_after_frontend_refresh"] = source_provenance()
    write_json(root / "manifest.json", manifest)


async def upgrade_database(manifest: dict) -> None:
    from sqlalchemy import text
    manager = validate_runtime_db(manifest)
    before = migration_hashes()
    if not await manager.initialize(max_retries=1):
        raise RuntimeError("Disposable database additive migration failed")
    if before != migration_hashes():
        raise RuntimeError("Migration changed during upgrade; wait for its owner")
    with manager.sync_engine.connect() as connection:
        heads = connection.execute(text("SELECT version_num FROM alembic_version")).scalars().all()
    manifest.setdefault("migration_history", []).append({"previous_heads": manifest.get("migration_heads"),
        "heads": heads, "source_sha256": before})
    manifest["migration_heads"] = heads
    manifest["migration_source_sha256"] = before
    manifest["source_after_upgrade"] = source_provenance()
    write_json(Path(manifest["output_dir"]) / "manifest.json", manifest)
    await manager.engine.dispose()
    manager.sync_engine.dispose()


def upgrade(manifest: dict) -> None:
    if manifest["processes"]:
        raise RuntimeError("Stop owned QA helpers before upgrading the disposable database")
    root = Path(manifest["output_dir"])
    run_logged([sys.executable, SCRIPT, "_upgrade", "--manifest", root / "manifest.json"], cwd=root,
        env=child_environment(manifest, private_state(manifest)), log=root / "migration-upgrade.log", timeout=300)


def validate_runtime_db(manifest: dict):
    from src.memory.config import MemoryConfig
    from src.memory.database import get_database_manager

    config = MemoryConfig()
    if (config.postgres_db != check_identity(manifest["database"])
            or config.postgres_host != "127.0.0.1" or config.postgres_port != manifest["pg_port"]
            or config.postgres_schema is not None):
        raise RuntimeError("MemoryConfig escaped the disposable database boundary")
    manager = get_database_manager(config=config)
    manager.sync_engine.hide_parameters = True
    manager.engine.sync_engine.hide_parameters = True
    from sqlalchemy import text

    with manager.sync_engine.connect() as connection:
        actual = connection.execute(text("SELECT current_database(), current_schema()")).one()
        ownership = connection.execute(text("SELECT shobj_description(oid, 'pg_database') FROM pg_database WHERE datname=current_database()")).scalar_one()
    if actual != (manifest["database"], "public"):
        raise RuntimeError("Actual PostgreSQL connection escaped the QA database")
    if ownership != "ai_agent_qa:" + manifest["run_id"]:
        raise RuntimeError("Refusing database without the exact QA ownership marker")
    return manager


async def seed(manifest: dict) -> None:
    from src.memory.models import User, Space, Project, ProjectMember
    from src.memory.user_repository import UserRepository
    from src.services.agent_identity_service import OrganizationService

    manager = validate_runtime_db(manifest)
    if not await manager.initialize(max_retries=1):
        raise RuntimeError("Disposable database migration failed")
    username, password = read_qa_credentials()
    root = Path(manifest["output_dir"])
    user_id, space_id, project_id = uuid4(), uuid4(), uuid4()
    marker = {"schema_version": 1, "disposable": True, "run_id": manifest["run_id"],
        "source": "ai_agent_qa", "harness": "ai_agent_qa"}
    async with manager.SessionLocal() as session:
        session.add(User(id=user_id, username=username, password_hash=UserRepository.hash_password(password),
            role="admin", auth_source="local", is_active=True, is_password_reset_required=False,
            display_name="Agent QA administrator (test)", session_version=1,
            user_settings={"verification_provenance": marker}))
        await session.flush()
        session.add(Space(id=space_id, owner_id=user_id, name="Agent QA Space (test)", slug="agent-qa"))
        await session.flush()
        session.add(Project(id=project_id, owner_id=user_id, space_id=space_id,
            name="Agent QA Project (test)", slug="agent-qa", project_metadata={"verification_provenance": marker}))
        await session.flush()
        session.add(ProjectMember(project_id=project_id, user_id=user_id, role="owner"))
        await session.commit()
    organization = await OrganizationService(manager).bootstrap({"display_name": "Agent QA (test)",
        "autonomy_level": "bounded", "policy": {"allow_agent_runtime": True, "allow_external_actions": True,
        "require_human_approval": False, "max_concurrent_runs": 2}})
    from src.memory.conversation_repository import ConversationRepository
    conversation_repository = ConversationRepository()
    conversation = await conversation_repository.create_session(user_id=str(user_id),
        character_name="", title="Agent QA reports (test)", project_id=str(project_id))
    await conversation_repository.ensure_participant(str(conversation.id), "user", str(user_id),
        display_name="Agent QA administrator (test)", role="owner")
    from sqlalchemy import text
    with manager.sync_engine.connect() as connection:
        head = connection.execute(text("SELECT version_num FROM alembic_version")).scalars().all()
    manifest["migration_heads"] = head
    manifest["fixtures"] = {"user_id": str(user_id), "space_id": str(space_id), "project_id": str(project_id),
        "organization_id": organization["id"], "conversation_id": str(conversation.id)}
    write_json(root / "manifest.json", manifest)
    await manager.engine.dispose()
    manager.sync_engine.dispose()


def restrict_backend_network(manifest: dict) -> None:
    ports = {manifest["pg_port"], manifest["frontend_port"], manifest["backend_port"]}
    # Explicit loopback services owned by the QA operator (for example a
    # task-started llama.cpp server used by the local_llm executor).
    ports.update(int(port) for port in manifest.get("extra_loopback_ports", ()))

    def audit(event, args):
        if event != "socket.connect":
            return
        address = args[1]
        if not isinstance(address, tuple):
            raise PermissionError("QA outbound network denied")
        host, port = address[:2]
        try:
            local = host == "localhost" or ipaddress.ip_address(host).is_loopback
        except ValueError:
            local = False
        # Windows asyncio creates its private wakeup socket using the standard
        # library socketpair fallback (a self-connected ephemeral listener).
        # Permit only that exact stdlib frame, not general loopback egress.
        frame = sys._getframe(1)
        socketpair_code = getattr(socket.socketpair, "__code__", None)
        while local and frame is not None:
            if socketpair_code is not None and frame.f_code is socketpair_code:
                return
            frame = frame.f_back
        if not local or port not in ports:
            raise PermissionError("QA outbound network denied")
    sys.addaudithook(audit)


async def backend(manifest: dict) -> None:
    restrict_backend_network(manifest)
    manager = validate_runtime_db(manifest)
    if not await manager.initialize(max_retries=1):
        raise RuntimeError("QA backend migration failed")
    from src.config import Config
    from src.api.server import create_web_interface
    import uvicorn

    config = Config(config_path=str(Path(manifest["output_dir"]) / "absent-seed.yaml"))
    config.config.setdefault("heartbeat", {})["enabled"] = False
    from src.rag.config import get_rag_config
    get_rag_config().docs_enabled = False
    server = create_web_interface(config, character_name="")
    if not server.auth_enabled:
        raise RuntimeError("Authenticated QA route composition is unavailable")
    await uvicorn.Server(uvicorn.Config(server.app, host="127.0.0.1", port=manifest["backend_port"],
        log_level="warning", access_log=False)).serve()


def spawn_owned(manifest: dict, name: str, argv, cwd: Path) -> None:
    import psutil

    root = Path(manifest["output_dir"])
    with (root / f"{name}.log").open("ab") as log:
        process = subprocess.Popen([str(x) for x in argv], cwd=cwd,
            env=child_environment(manifest, private_state(manifest)), stdin=subprocess.DEVNULL,
            stdout=log, stderr=subprocess.STDOUT, creationflags=HIDDEN)
    manifest["processes"][name] = {"pid": process.pid, "created_at": psutil.Process(process.pid).create_time()}
    write_json(root / "manifest.json", manifest)


def wait_http(url: str, *, timeout=100, process_info=None) -> None:
    import httpx
    import psutil
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process_info and not psutil.pid_exists(process_info["pid"]):
            raise RuntimeError("QA helper exited before HTTP readiness; inspect task-owned log")
        try:
            response = httpx.get(url, timeout=3, trust_env=False, follow_redirects=False)
            if response.status_code < 500:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    raise RuntimeError("QA HTTP readiness timed out; inspect task-owned logs")


def start(manifest: dict) -> None:
    if (manifest.get("migration_source_sha256") is not None
            and manifest["migration_source_sha256"] != migration_hashes()):
        raise RuntimeError("Migration sources changed; prepare a fresh disposable database")
    if manifest["processes"]:
        raise RuntimeError("Stop the owned QA helpers before starting them again")
    assert_port_free(manifest["backend_port"])
    assert_port_free(manifest["frontend_port"])
    root = Path(manifest["output_dir"])
    manifest["source_at_start"] = source_provenance()
    manifest["status"] = "starting"
    spawn_owned(manifest, "backend", [sys.executable, SCRIPT, "_backend", "--manifest", root / "manifest.json"], root)
    wait_http(manifest["backend_url"] + "/api/health", process_info=manifest["processes"]["backend"])
    # Webpack resolves junctioned dependencies on Windows reliably; no shared
    # frontend artifact or tsconfig is touched by this isolated dev server.
    manifest = load_manifest(root / "manifest.json")
    spawn_owned(manifest, "frontend", [manifest["node"], root / "frontend/node_modules/next/dist/bin/next",
        "dev", "--webpack", "-H", "127.0.0.1", "-p", str(manifest["frontend_port"])], root / "frontend")
    wait_http(manifest["frontend_url"] + "/login", timeout=150, process_info=manifest["processes"]["frontend"])
    check(manifest)


def check(manifest: dict) -> None:
    import httpx
    root = Path(manifest["output_dir"])
    evidence = {"provider": "deterministic fixture only", "live_provider": "UNVERIFIED", "checks": []}
    username, password = read_qa_credentials()
    with httpx.Client(base_url=manifest["frontend_url"], timeout=60, trust_env=False) as client:
        response = client.get("/api/python-proxy/agents")
        if response.status_code not in (401, 403):
            raise RuntimeError(f"Unauthenticated agent API did not deny: {response.status_code}")
        evidence["checks"].append("anonymous_agent_api_denied")
        bad = client.post("/api/auth/login", headers={"Origin": manifest["frontend_url"]},
            json={"username": username, "password": "incorrect-" + secrets.token_urlsafe(20), "credential_source": "local"})
        if bad.status_code != 401 or client.cookies.get(QA_SESSION_COOKIE_NAME):
            raise RuntimeError("Incorrect password did not fail closed")
        evidence["checks"].append("wrong_password_denied_without_session")
        response = client.post("/api/auth/login", headers={"Origin": manifest["frontend_url"]},
            json={"username": username, "password": password, "credential_source": "local"})
        if response.status_code != 200 or not client.cookies.get(QA_SESSION_COOKIE_NAME):
            raise RuntimeError(f"Real Next -> FastAPI password login failed: {response.status_code}")
        if str(response.json().get("user", {}).get("id")) != manifest["fixtures"]["user_id"]:
            raise RuntimeError("Password login resolved a user outside the QA fixture")
        evidence["checks"].append("real_password_login_and_next_session_cookie")
        for route in ("/api/auth/status", "/api/python-proxy/agents", "/api/python-proxy/runtime/features"):
            response = client.get(route)
            if response.status_code != 200:
                raise RuntimeError(f"Authenticated QA route failed: {route} ({response.status_code})")
            if password in response.text:
                raise RuntimeError("QA password leaked in response")
            if route == "/api/python-proxy/runtime/features":
                flags = response.json()["application_features"]
                if flags.get("autonomous_agent_runtime") is not True:
                    raise RuntimeError("QA agent runtime flag unavailable")
            evidence["checks"].append("authenticated:" + route)
        # Compile the actual authenticated Next entry points before the
        # browser begins timed interactions with a freshly copied dev tree.
        for route in ("/chat", "/operations?tab=agents"):
            response = client.get(route)
            if response.status_code != 200:
                raise RuntimeError(f"Authenticated page readiness failed: {route} ({response.status_code})")
            evidence["checks"].append("authenticated-page:" + route)
    manifest = load_manifest(root / "manifest.json")
    with contextlib.closing(pg_connect(manifest, private_state(manifest))) as connection:
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_database(), current_schema()")
            if cursor.fetchone() != (manifest["database"], "public"):
                raise RuntimeError("QA storage identity mismatch")
    evidence["checks"].append("disposable_database_identity_verified")
    evidence["source_after_auth"] = source_provenance()
    write_json(root / "auth-evidence.json", evidence)
    manifest["status"] = "authenticated_ready"
    write_json(root / "manifest.json", manifest)


def stop(manifest: dict, *, drop_database=False) -> None:
    import psutil
    root = Path(manifest["output_dir"])
    manifest.setdefault("process_history", []).append({"event": "stop", "processes": dict(manifest["processes"]),
        "at_utc": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat()})
    for info in reversed(list(manifest["processes"].values())):
        try:
            process = psutil.Process(info["pid"])
            if abs(process.create_time() - info["created_at"]) > 0.01:
                raise RuntimeError("Refusing to stop a reused process ID")
            cmdline = process.cmdline()
            if str(root) not in " ".join(cmdline):
                raise RuntimeError("Refusing to stop a process outside the QA launch")
            descendants = process.children(recursive=True)
            for child in reversed(descendants):
                child.terminate()
            process.terminate()
            _, alive = psutil.wait_procs([*descendants, process], timeout=10)
            if alive:
                raise RuntimeError("Owned QA helper did not terminate")
        except psutil.NoSuchProcess:
            pass
    manifest["processes"] = {}
    manifest["status"] = "stopped"
    write_json(root / "manifest.json", manifest)
    if drop_database:
        from psycopg2 import sql
        private = private_state(manifest)
        with contextlib.closing(pg_connect(manifest, private, admin=True, maintenance=True)) as connection:
            connection.autocommit = True
            with connection.cursor() as cursor:
                cursor.execute("SELECT shobj_description(oid, 'pg_database') FROM pg_database WHERE datname=%s", (manifest["database"],))
                row = cursor.fetchone()
                if row is None or row[0] != "ai_agent_qa:" + manifest["run_id"]:
                    raise RuntimeError("Refusing to drop database without exact QA ownership marker")
                # Do not force-close connections owned by another process.
                # The explicit stop path must leave the run intact when the
                # exact database is still active.
                cursor.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(check_identity(manifest["database"]))))
        if manifest["dedicated_cluster"]:
            run_logged([Path(manifest["postgres_bin"]) / "pg_ctl.exe", "-D", root / "postgres", "-m", "fast", "-w", "stop"],
                cwd=root, env=child_environment(manifest, private), log=root / "postgres-init.log")
        manifest["status"] = "database_dropped"
        write_json(root / "manifest.json", manifest)


def cleanup(manifest: dict) -> Path | None:
    root = Path(manifest["output_dir"]).resolve()
    already_dropped = manifest["status"] == "database_dropped"
    if not already_dropped:
        stop(manifest, drop_database=True)
    manifest = load_manifest(root / "manifest.json")
    if manifest["processes"] or (manifest["dedicated_cluster"] and (root / "postgres/postmaster.pid").exists()):
        raise RuntimeError("Private files cannot be removed while owned helpers/PostgreSQL remain active")
    private_files = [root / ".runtime-private.json", root / ".initdb-password",
        *root.glob("frontend.env*"), *(root / "frontend").glob(".env*")]
    removed = []
    for path in private_files:
        if not path.exists():
            continue
        if not path.is_file() or not path.resolve().is_relative_to(root):
            raise RuntimeError("Refusing private-file cleanup outside the owned artifact directory")
        path.unlink()
        removed.append(str(path.relative_to(root)))
    manifest["cleanup"] = {"database": manifest["database"], "database_removed": True,
        "already_dropped": already_dropped, "private_files_removed": removed,
        "safe_artifacts_retained": True,
        "completed_at_utc": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat()}

    # Only the current canonical temp run and the exact legacy scratch root
    # have archive/delete authority. Other accepted manifests retain their path.
    legacy_root = (REPO / ".local" / "qa-runs" / check_identity(manifest["database"])).absolute()
    try:
        current_root = qa_run_path(manifest["database"])
    except (OSError, ValueError, RuntimeError):
        current_root = None
    if root == current_root or (root == legacy_root and not _has_link_or_reparse_component(legacy_root)):
        artifact_root = qa_artifact_path(root.name)
        if _is_link_or_reparse(artifact_root):
            raise RuntimeError("Refusing a linked QA artifact directory")
        resolved_artifact_root = artifact_root.resolve()
        if not resolved_artifact_root.is_relative_to(REPO.resolve()):
            raise RuntimeError("QA artifact directory escaped the repository")

        if artifact_root.exists():
            archived_manifest_path = artifact_root / "manifest.json"
            if archived_manifest_path.is_file() and not _is_link_or_reparse(archived_manifest_path):
                archived = load_manifest(archived_manifest_path)
                if (
                    archived["run_id"] != manifest["run_id"]
                    or archived["database"] != manifest["database"]
                    or Path(archived["output_dir"]).resolve() != artifact_root.resolve()
                ):
                    raise RuntimeError("Existing QA artifact belongs to another run")
                owner_marker = artifact_root / ".archive-owner.json"
                if owner_marker.exists():
                    if _is_link_or_reparse(owner_marker):
                        raise RuntimeError("QA archive owner marker cannot be a link")
                    owner_marker.unlink()
                shutil.rmtree(root)
                return archived_manifest_path

            owner_marker = artifact_root / ".archive-owner.json"
            marker_matches_run = False
            if owner_marker.is_file() and not _is_link_or_reparse(owner_marker):
                try:
                    marker = json.loads(owner_marker.read_text(encoding="utf-8"))
                    marker_matches_run = (
                        isinstance(marker, dict)
                        and marker.get("run_id") == manifest["run_id"]
                        and marker.get("database") == manifest["database"]
                    )
                except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                    marker_matches_run = False
            if marker_matches_run:
                shutil.rmtree(artifact_root)
            elif not any(artifact_root.iterdir()):
                artifact_root.rmdir()
            else:
                raise RuntimeError("Incomplete QA artifact has no matching run marker")

        artifact_root.mkdir(parents=True, exist_ok=False)
        try:
            write_json(
                artifact_root / ".archive-owner.json",
                {"run_id": manifest["run_id"], "database": manifest["database"]},
            )
            manifest["output_dir"] = str(artifact_root)
            for path in root.iterdir():
                if path.name == "manifest.json":
                    continue
                if path.is_file() and (
                    path.suffix.casefold() == ".log"
                    or path.name.endswith("-evidence.json")
                    or path.name in {"browser-journey.json", "journey-evidence.json"}
                ):
                    shutil.copy2(path, artifact_root / path.name)
                elif path.is_dir() and path.name == "screenshots":
                    shutil.copytree(path, artifact_root / path.name)
                elif path.is_dir() and path.name == "frontend":
                    shutil.copytree(
                        path,
                        artifact_root / path.name,
                        ignore=shutil.ignore_patterns(
                            "node_modules", ".next*", ".env*", "playwright-report*",
                            "test-results*", "*.tsbuildinfo", ".git",
                        ),
                    )
            write_json(artifact_root / "manifest.json", manifest)
            (artifact_root / ".archive-owner.json").unlink(missing_ok=True)
        except Exception:
            raise
        shutil.rmtree(root)
        return artifact_root / "manifest.json"

    write_json(root / "manifest.json", manifest)
    return root / "manifest.json"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "start", "upgrade", "refresh-frontend", "check", "cleanup", "stop", "_seed", "_backend", "_upgrade"))
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--node")
    parser.add_argument("--postgres-bin", default=r"C:\Program Files\PostgreSQL\16\bin")
    parser.add_argument("--drop-database", action="store_true")
    parser.add_argument("--provider-mode", choices=("succeeded", "timeout", "weak", "failed", "transient"), default="succeeded")
    args = parser.parse_args()
    if args.command == "prepare":
        print(prepare(args))
        return 0
    if not args.manifest:
        parser.error("--manifest required")
    manifest = load_manifest(args.manifest)
    if args.command.startswith("_"):
        if os.getenv("PYTHON_DOTENV_DISABLED") != "1" or os.getenv("POSTGRES_DB") != manifest["database"]:
            raise RuntimeError("Internal QA child must be launched by this harness")
        asyncio.run({"_seed": seed, "_backend": backend, "_upgrade": upgrade_database}[args.command](manifest))
    elif args.command == "stop":
        stop(manifest, drop_database=args.drop_database)
    else:
        manifest_path = {"start": start, "upgrade": upgrade, "refresh-frontend": refresh_frontend,
            "check": check, "cleanup": cleanup}[args.command](manifest)
        if isinstance(manifest_path, Path):
            args.manifest = manifest_path
    print(json.dumps({"manifest": str(args.manifest), "command": args.command, "result": "complete"}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
