"""Focused launcher guard tests, independent of repository-wide conftest."""
import json
import os
from pathlib import Path
import shutil
import tempfile
import subprocess
import sys
import unittest
from unittest.mock import MagicMock, patch
from uuid import uuid4

from scripts.verification import ai_agent_qa as qa
from scripts.verification.ai_agent_qa import (
    QA_SESSION_COOKIE_NAME, REPO, check_identity, child_environment, load_manifest,
    _cleanup_failed_prepare, _drop_owned_prepare_database, qa_artifact_path,
    qa_run_path, write_json,
)


def _temporary_directory():
    return tempfile.TemporaryDirectory()


class LauncherBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(self.sandbox.cleanup)
        self.base = Path(self.sandbox.name)
        self.checkout = self.base / "checkout"
        self.checkout.mkdir()
        self.temp_root = self.base / "temp"
        self.temp_root.mkdir()
        self.repo_patch = patch.object(qa, "REPO", self.checkout)
        self.temp_patch = patch.object(qa.tempfile, "gettempdir", return_value=str(self.temp_root))
        self.repo_patch.start()
        self.temp_patch.start()
        self.addCleanup(self.repo_patch.stop)
        self.addCleanup(self.temp_patch.stop)
        self.run_id = uuid4()
        self.name = "aoitalk_test_agent_" + self.run_id.hex

    def _owned_prepare_manifest(self, root, *, status="allocated", dedicated=False):
        return {
            "harness": "ai_agent_qa", "database": self.name,
            "run_id": str(self.run_id), "schema": "public", "repo": str(qa.REPO),
            "output_dir": str(root), "pg_host": "127.0.0.1", "pg_port": 55432,
            "backend_port": 3100, "frontend_port": 3102, "processes": {},
            "dedicated_cluster": dedicated, "status": status,
        }

    def test_rejects_live_or_ambiguous_database_names(self):
        self.assertEqual(check_identity(self.name), self.name)
        for value in ("aoitalk_memory", "public", "aoitalk_test_agent_", self.name + ";DROP", self.name.upper(), "../" + self.name):
            with self.subTest(value=value), self.assertRaises(ValueError):
                check_identity(value)

    def test_run_output_path_is_confined_to_os_temp(self):
        with _temporary_directory() as temp:
            repository = Path(temp) / "checkout"
            repository.mkdir()
            path = qa_run_path(self.name, repository=repository)

            self.assertEqual(
                path,
                self.temp_root / "aoitalk-qa-runs" / __import__("hashlib").sha256(os.path.normcase(str(repository.resolve())).encode("utf-8")).hexdigest() / self.name,
            )
            with self.assertRaises(ValueError):
                qa_run_path("../" + self.name, repository=repository)

    def test_temp_inside_checkout_is_rejected_before_creation(self):
        with patch.object(qa.tempfile, "gettempdir", return_value=str(self.checkout)):
            with self.assertRaises(ValueError):
                qa_run_path(self.name)
        self.assertEqual(list(self.checkout.iterdir()), [])

    def test_temp_parent_link_is_rejected(self):
        with patch.object(qa, "_has_link_or_reparse_component", return_value=True):
            with self.assertRaises(ValueError):
                qa_run_path(self.name)
        self.assertEqual(list(self.temp_root.iterdir()), [])

    def test_existing_empty_collision_is_preserved(self):
        root = qa_run_path(self.name)
        root.mkdir(parents=True)
        created = False
        with self.assertRaises(FileExistsError):
            root.mkdir(mode=0o700)
            created = True
        self.assertFalse(_cleanup_failed_prepare(root, None, None, created=created))
        self.assertTrue(root.is_dir())

    def test_legacy_run_archives_and_arbitrary_root_does_not(self):
        from scripts.verification.ai_agent_qa import cleanup
        for root, archives in ((self.checkout / ".local" / "qa-runs" / self.name, True),
                               (self.base / "historical" / self.name, False)):
            root.mkdir(parents=True)
            manifest = self._owned_prepare_manifest(root, status="database_dropped")
            write_json(root / "manifest.json", manifest)
            (root / "test-evidence.json").write_text("{}", encoding="utf-8")
            if archives:
                result = cleanup(manifest)
            else:
                with patch.object(qa.shutil, "rmtree", side_effect=AssertionError("arbitrary root deletion")):
                    result = cleanup(manifest)
            self.assertEqual(result, (qa_artifact_path(self.name) if archives else root) / "manifest.json")
            self.assertEqual(load_manifest(result)["database"], self.name)
            self.assertEqual(root.exists(), not archives)

    def test_real_linked_temp_parent_is_rejected_before_creation(self):
        alias = self.base / "temp-alias"
        try:
            alias.symlink_to(self.temp_root, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"directory symlink unavailable: {exc}")
        with patch.object(qa.tempfile, "gettempdir", return_value=str(alias)):
            with self.assertRaises(ValueError):
                qa_run_path(self.name)
        self.assertEqual(list(self.temp_root.iterdir()), [])

    def test_real_alias_inside_fixture_checkout_is_rejected(self):
        target = self.checkout / "target"
        target.mkdir()
        alias = self.base / "checkout-alias"
        try:
            alias.symlink_to(target, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"directory symlink unavailable: {exc}")
        with patch.object(qa.tempfile, "gettempdir", return_value=str(alias)):
            with self.assertRaises(ValueError):
                qa_run_path(self.name, repository=self.checkout)
        self.assertEqual(list(target.iterdir()), [])

    def test_actual_checkout_resolution_is_checked_without_creation(self):
        actual = REPO.resolve()
        original_resolve = Path.resolve
        synthetic_temp = self.base / "simulated-alias"
        def resolve(path, *args, **kwargs):
            if path == synthetic_temp:
                return actual / "synthetic-temp"
            return original_resolve(path, *args, **kwargs)
        with patch.object(qa.tempfile, "gettempdir", return_value=str(synthetic_temp)), \
             patch.object(qa, "_has_link_or_reparse_component", return_value=False), \
             patch.object(Path, "resolve", resolve):
            with self.assertRaises(ValueError):
                qa_run_path(self.name, repository=actual)
            with patch.object(qa, "REPO", actual), self.assertRaises(ValueError):
                qa_run_path(self.name)
        self.assertFalse(synthetic_temp.exists())

    def test_distinct_checkouts_have_distinct_stable_parents(self):
        other = self.base / "other-checkout"
        other.mkdir()
        first = qa_run_path(self.name, repository=self.checkout)
        second = qa_run_path(self.name, repository=other)
        self.assertNotEqual(first.parent, second.parent)
        self.assertEqual(first, qa_run_path(self.name, repository=self.checkout))
        self.assertFalse(first.parent.exists())

    def test_changed_temp_retains_unknown_run_and_evidence(self):
        from scripts.verification.ai_agent_qa import cleanup
        root = qa_run_path(self.name)
        root.mkdir(parents=True)
        manifest = self._owned_prepare_manifest(root, status="database_dropped")
        write_json(root / "manifest.json", manifest)
        write_json(root / "test-evidence.json", {"fixture": True})
        write_json(root / ".runtime-private.json", {"fixture": True})
        newer = self.base / "new-temp"
        newer.mkdir()
        with patch.object(qa.tempfile, "gettempdir", return_value=str(newer)):
            result = cleanup(manifest)
        self.assertEqual(result, root / "manifest.json")
        self.assertTrue((root / "test-evidence.json").is_file())
        self.assertFalse((root / ".runtime-private.json").exists())
        self.assertFalse(qa_artifact_path(self.name).exists())

    def test_child_environment_cannot_inherit_live_db_or_provider_secrets(self):
        manifest = {"output_dir": "task-output", "database": self.name, "pg_host": "127.0.0.1", "pg_port": 55432,
                    "backend_port": 3100, "frontend_port": 3102}
        private = {key: "qa-only" for key in ("pg_user", "pg_password", "field_key", "web_secret", "next_secret", "jwt_secret", "internal_key")}
        with patch.dict(os.environ, {"POSTGRES_SCHEMA": "live", "POSTGRES_DB": "aoitalk_memory", "OPENAI_API_KEY": "live-provider",
                "POSTGRES_PASSWORD_FILE": "live-secret-file", "PYTHON_DOTENV_DISABLED": "0"}):
            env = child_environment(manifest, private)
        self.assertEqual(env["POSTGRES_DB"], self.name)
        self.assertEqual(env["PYTHON_DOTENV_DISABLED"], "1")
        self.assertEqual(env["AOITALK_ALLOW_UNAUTHENTICATED_DEV"], "false")
        for key in ("POSTGRES_SCHEMA", "OPENAI_API_KEY", "POSTGRES_PASSWORD_FILE"):
            self.assertNotIn(key, env)
        self.assertEqual(env["PYTHON_API_URL"], "http://127.0.0.1:3100")
        self.assertEqual(env["NEXT_PUBLIC_AOITALK_WS_PORT"], "3100")
        self.assertEqual(env["AOITALK_SESSION_COOKIE_NAME"], QA_SESSION_COOKIE_NAME)
        self.assertNotIn("live-provider", json.dumps(env))

    def test_manifest_rejects_unowned_paths_and_existing_app_ports(self):
        from scripts.verification.ai_agent_qa import REPO
        with _temporary_directory() as temp:
            root = Path(temp) / self.name
            root.mkdir()
            manifest = {"harness": "ai_agent_qa", "database": self.name, "run_id": str(self.run_id), "schema": "public",
                "repo": str(qa.REPO), "output_dir": str(root), "pg_host": "127.0.0.1", "pg_port": 55432, "backend_port": 3100, "frontend_port": 3102}
            path = root / "manifest.json"
            write_json(path, manifest)
            self.assertEqual(load_manifest(path)["database"], self.name)
            for key, value in (("database", "aoitalk_memory"), ("backend_port", 3000), ("frontend_port", 3002),
                    ("schema", "other"), ("output_dir", str(root.parent)), ("pg_host", "remote.example"), ("run_id", str(uuid4()))):
                with self.subTest(key=key):
                    write_json(path, {**manifest, key: value})
                    with self.assertRaises(ValueError):
                        load_manifest(path)

    def test_network_guard_rejects_provider_and_existing_app_before_connect(self):
        code = """
import socket
from scripts.verification.ai_agent_qa import restrict_backend_network
restrict_backend_network({'pg_port':55432,'backend_port':3100,'frontend_port':3102})
pair = socket.socketpair()
pair[0].send(b'x')
assert pair[1].recv(1) == b'x'
for sock in pair: sock.close()
for address in [('203.0.113.1',443),('127.0.0.1',3000),('127.0.0.1',3002),('127.0.0.1',5432)]:
    try:
        with socket.socket() as sock:
            sock.connect(address)
    except PermissionError as exc:
        assert str(exc) == 'QA outbound network denied'
    else:
        raise AssertionError('outbound connection allowed')
"""
        result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
            cwd=Path(__file__).resolve().parents[2],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_artifact_replace_leaves_valid_json_without_temporary_files(self):
        with _temporary_directory() as temp:
            path = Path(temp) / "manifest.json"
            write_json(path, {"stage": "prepared"})
            write_json(path, {"stage": "ready"})
            self.assertEqual(json.loads(path.read_text()), {"stage": "ready"})
            self.assertEqual(list(Path(temp).iterdir()), [path])

    def test_phone_features_are_explicitly_local_fixture_only(self):
        manifest = {"output_dir": "task-output", "database": self.name, "pg_host": "127.0.0.1", "pg_port": 55432,
                    "backend_port": 3100, "frontend_port": 3102}
        private = {key: "qa-only" for key in ("pg_user", "pg_password", "field_key", "web_secret", "next_secret", "jwt_secret", "internal_key")}
        base = child_environment(manifest, private)
        phone = child_environment({**manifest, "phone_fixture": True}, private)
        self.assertEqual(base["FEATURE_VOICE_INPUT"], "false")
        self.assertEqual(base["FEATURE_TTS_OUTPUT"], "false")
        self.assertEqual(phone["FEATURE_VOICE_INPUT"], "true")
        self.assertEqual(phone["FEATURE_TTS_OUTPUT"], "true")
        self.assertNotIn("OPENAI_API_KEY", phone)

    def test_private_cleanup_requires_stopped_cluster_and_keeps_evidence(self):
        from scripts.verification.ai_agent_qa import REPO, cleanup
        with _temporary_directory() as temp:
            root = Path(temp) / self.name
            (root / "postgres").mkdir(parents=True)
            manifest = {"harness": "ai_agent_qa", "database": self.name, "run_id": str(self.run_id), "schema": "public",
                "repo": str(qa.REPO), "output_dir": str(root), "pg_host": "127.0.0.1", "pg_port": 55432,
                "backend_port": 3100, "frontend_port": 3102, "processes": {}, "dedicated_cluster": True, "status": "database_dropped"}
            write_json(root / "manifest.json", manifest)
            write_json(root / ".runtime-private.json", {"dummy": "private-fixture"})
            write_json(root / "provider-evidence.json", {"submission_count": 1})
            write_json(Path(temp) / ".env.qa-login", {"dummy": "canonical-source-sentinel"})
            (root / "postgres/postmaster.pid").write_text("123")
            with self.assertRaises(RuntimeError):
                cleanup(manifest)
            self.assertTrue((root / ".runtime-private.json").exists())
            (root / "postgres/postmaster.pid").unlink()
            cleanup(manifest)
            self.assertFalse((root / ".runtime-private.json").exists())
            self.assertTrue((root / "provider-evidence.json").exists())
            self.assertTrue((Path(temp) / ".env.qa-login").exists())
            self.assertEqual(load_manifest(root / "manifest.json")["cleanup"]["private_files_removed"], [".runtime-private.json"])

    def test_cleanup_archives_evidence_and_removes_new_qa_scratch(self):
        from scripts.verification.ai_agent_qa import cleanup

        root = qa_run_path(self.name)
        artifact_root = qa_artifact_path(self.name)
        root.mkdir(parents=True)
        (root / "screenshots").mkdir()
        (root / "screenshots" / "review.png").write_bytes(b"fixture")
        manifest = {
            "harness": "ai_agent_qa",
            "database": self.name,
            "run_id": str(self.run_id),
            "schema": "public",
            "repo": str(qa.REPO),
            "output_dir": str(root),
            "pg_host": "127.0.0.1",
            "pg_port": 55432,
            "backend_port": 3100,
            "frontend_port": 3102,
            "processes": {},
            "dedicated_cluster": False,
            "status": "database_dropped",
        }
        write_json(root / "manifest.json", manifest)
        write_json(root / "provider-evidence.json", {"submission_count": 1})
        write_json(root / ".runtime-private.json", {"fixture": "private"})
        (root / "browser.log").write_text("safe test log\n", encoding="utf-8")

        try:
            archived_manifest = cleanup(manifest)

            self.assertEqual(archived_manifest, artifact_root / "manifest.json")
            self.assertFalse(root.exists())
            archived = load_manifest(archived_manifest)
            self.assertEqual(archived["output_dir"], str(artifact_root))
            self.assertTrue((artifact_root / "provider-evidence.json").is_file())
            self.assertTrue((artifact_root / "browser.log").is_file())
            self.assertTrue((artifact_root / "screenshots" / "review.png").is_file())
            self.assertFalse((artifact_root / ".runtime-private.json").exists())
        finally:
            shutil.rmtree(root, ignore_errors=True)
            shutil.rmtree(artifact_root, ignore_errors=True)

    def test_cleanup_resumes_from_partial_owned_archive(self):
        from scripts.verification.ai_agent_qa import cleanup

        root = qa_run_path(self.name)
        artifact_root = qa_artifact_path(self.name)
        root.mkdir(parents=True)
        write_json(root / "manifest.json", {
            "harness": "ai_agent_qa",
            "database": self.name,
            "run_id": str(self.run_id),
            "schema": "public",
            "repo": str(qa.REPO),
            "output_dir": str(root),
            "pg_host": "127.0.0.1",
            "pg_port": 55432,
            "backend_port": 3100,
            "frontend_port": 3102,
            "processes": {},
            "dedicated_cluster": False,
            "status": "database_dropped",
        })
        (root / "provider-evidence.json").write_text(
            '{"submission_count":1}\n', encoding="utf-8"
        )
        artifact_root.mkdir(parents=True)
        write_json(artifact_root / ".archive-owner.json", {
            "run_id": str(self.run_id),
            "database": self.name,
        })
        (artifact_root / "partial-copy.bin").write_bytes(b"partial")
        manifest = load_manifest(root / "manifest.json")

        try:
            archived_manifest = cleanup(manifest)

            self.assertEqual(archived_manifest, artifact_root / "manifest.json")
            self.assertFalse(root.exists())
            self.assertTrue((artifact_root / "provider-evidence.json").is_file())
            self.assertFalse((artifact_root / "partial-copy.bin").exists())
            self.assertFalse((artifact_root / ".archive-owner.json").exists())
            self.assertEqual(load_manifest(archived_manifest)["run_id"], str(self.run_id))
        finally:
            shutil.rmtree(root, ignore_errors=True)
            shutil.rmtree(artifact_root, ignore_errors=True)

    def test_cleanup_does_not_overwrite_another_runs_archive(self):
        from scripts.verification.ai_agent_qa import cleanup

        root = qa_run_path(self.name)
        artifact_root = qa_artifact_path(self.name)
        root.mkdir(parents=True)
        artifact_root.mkdir(parents=True)
        (artifact_root / "foreign.txt").write_text("keep\n", encoding="utf-8")
        manifest = {
            "harness": "ai_agent_qa",
            "database": self.name,
            "run_id": str(self.run_id),
            "schema": "public",
            "repo": str(qa.REPO),
            "output_dir": str(root),
            "pg_host": "127.0.0.1",
            "pg_port": 55432,
            "backend_port": 3100,
            "frontend_port": 3102,
            "processes": {},
            "dedicated_cluster": False,
            "status": "database_dropped",
        }
        write_json(root / "manifest.json", manifest)

        try:
            with self.assertRaises(RuntimeError):
                cleanup(manifest)
            self.assertTrue(root.exists())
            self.assertEqual(
                (artifact_root / "foreign.txt").read_text(encoding="utf-8"),
                "keep\n",
            )
        finally:
            shutil.rmtree(root, ignore_errors=True)
            shutil.rmtree(artifact_root, ignore_errors=True)

    def test_interrupted_prepare_removes_only_empty_owned_scratch(self):
        root = qa_run_path(self.name)
        root.mkdir(parents=True)
        try:
            self.assertTrue(_cleanup_failed_prepare(root, None, None, created=True))
            self.assertFalse(root.exists())
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_interrupted_prepare_keeps_active_owned_run(self):
        from scripts.verification import ai_agent_qa as qa

        root = qa_run_path(self.name)
        root.mkdir(parents=True)
        manifest = {
            "harness": "ai_agent_qa", "database": self.name, "run_id": str(self.run_id),
            "schema": "public", "repo": str(qa.REPO), "output_dir": str(root),
            "pg_host": "127.0.0.1", "pg_port": 55432, "backend_port": 3100,
            "frontend_port": 3102, "processes": {}, "dedicated_cluster": False,
            "status": "allocated",
        }
        write_json(root / "manifest.json", manifest)
        try:
            with patch.object(qa, "_prepare_has_active_process", return_value=True):
                self.assertFalse(_cleanup_failed_prepare(root, manifest, {}, created=True))
            self.assertTrue(root.exists())
            self.assertTrue((root / "manifest.json").exists())
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_interrupted_prepare_checks_shared_db_even_when_status_is_allocated(self):
        from scripts.verification import ai_agent_qa as qa

        root = qa_run_path(self.name)
        root.mkdir(parents=True)
        manifest = self._owned_prepare_manifest(root, status="allocated", dedicated=False)
        write_json(root / "manifest.json", manifest)
        try:
            with patch.object(qa, "_prepare_has_active_process", return_value=False), patch.object(
                qa, "_drop_owned_prepare_database", return_value=True
            ) as drop:
                self.assertTrue(_cleanup_failed_prepare(root, manifest, {}, created=True))
            drop.assert_called_once()
            self.assertFalse(root.exists())
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_shared_db_marker_mismatch_preserves_interrupted_scratch(self):
        from scripts.verification import ai_agent_qa as qa

        root = qa_run_path(self.name)
        root.mkdir(parents=True)
        manifest = self._owned_prepare_manifest(root, status="allocated", dedicated=False)
        write_json(root / "manifest.json", manifest)
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = ("ai_agent_qa:" + uuid4().hex,)
        try:
            with patch.object(qa, "pg_connect", return_value=connection), patch.object(
                qa, "_prepare_has_active_process", return_value=False
            ):
                self.assertFalse(_cleanup_failed_prepare(root, manifest, {}, created=True))
            self.assertTrue(root.exists())
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_shared_db_absence_is_already_removed(self):
        from scripts.verification import ai_agent_qa as qa

        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = None
        manifest = self._owned_prepare_manifest(Path("owned"), status="allocated", dedicated=False)
        with patch.object(qa, "pg_connect", return_value=connection):
            self.assertTrue(_drop_owned_prepare_database(manifest, {}))

    def test_shared_db_active_connection_preserves_interrupted_scratch(self):
        from scripts.verification import ai_agent_qa as qa

        root = qa_run_path(self.name)
        root.mkdir(parents=True)
        manifest = self._owned_prepare_manifest(root, status="allocated", dedicated=False)
        write_json(root / "manifest.json", manifest)
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = ("ai_agent_qa:" + str(self.run_id),)
        cursor.execute.side_effect = [None, RuntimeError("database is in use")]
        try:
            with patch.object(qa, "pg_connect", return_value=connection), patch.object(
                qa, "_prepare_has_active_process", return_value=False
            ):
                self.assertFalse(_cleanup_failed_prepare(root, manifest, {}, created=True))
            self.assertTrue(root.exists())
        finally:
            shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
