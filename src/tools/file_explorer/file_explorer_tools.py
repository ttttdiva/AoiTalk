"""
File Explorer Tools - LLM function tools for workspace file management.

Provides CRUD operations for managing files through LLM function calling.
"""

import base64
import os
from pathlib import Path
from typing import Any, Dict

from ..core import tool

from .file_explorer_service import (
    copy_item,
    create_directory,
    upload_file,
    delete_item,
    move_item,
    get_file_info,
    _sanitize_name,
    _sanitize_relative_file_path,
    walk_workspace_tree,
)

try:
    from ...security.agent_run_scope import RunScopeViolation, get_current_run_scope
except ImportError:  # pragma: no cover - defensive for stripped builds
    RunScopeViolation = PermissionError  # type: ignore[assignment]

    def get_current_run_scope():  # type: ignore[no-redef]
        return None


def _run_scope_error(exc: Exception) -> Dict[str, Any]:
    """Return a machine-readable denial without leaking into the service layer."""

    return {
        "success": False,
        "error": str(exc),
        "error_code": "run_scope_violation",
        "retryable": False,
    }


def _scope_path(
    path: str,
    *,
    access: str,
    operation: str,
) -> tuple[str | None, Dict[str, Any] | None]:
    """Resolve one path through the active run contract, if one is bound.

    An unbound call deliberately returns ``(None, None)`` so the existing
    user/project ACL resolver remains authoritative for ordinary application
    callers.  A bound coding run must never fall back to that process-global
    workspace resolver.
    """

    scope = get_current_run_scope()
    if scope is None:
        return None, None
    try:
        if access == "read":
            resolved = scope.assert_read_allowed(path)
        elif access == "delete":
            resolved = scope.assert_delete_allowed(path)
        else:
            resolved = scope.assert_mutation_allowed(path, operation)
        return str(resolved), None
    except (RunScopeViolation, OSError, ValueError, TypeError) as exc:
        return None, _run_scope_error(exc)


def _scope_child_path(
    parent: str,
    name: str,
    *,
    operation: str,
) -> Dict[str, Any] | None:
    """Validate a service-created child before sanitisation can hide escape.

    The service intentionally strips separators from browser/LLM names.  That
    is useful for normal workspace calls but cannot be the run-scope boundary:
    validating the raw child first rejects ``../outside`` and absolute names
    rather than silently turning them into a different filename.
    """

    scope = get_current_run_scope()
    if scope is None:
        return None
    # The service treats both separators as path separators on all supported
    # platforms, so mirror that wire-format behaviour during preflight.
    candidate = Path(parent) / str(name or "").replace("\\", "/")
    try:
        scope.assert_mutation_allowed(candidate, operation)
    except (RunScopeViolation, OSError, ValueError, TypeError) as exc:
        return _run_scope_error(exc)
    return None


def _scope_move_paths(
    src: str,
    dest: str,
    *,
    operation: str,
) -> tuple[str | None, str | None, Dict[str, Any] | None]:
    """Validate both sides of a move/copy and the eventual child path."""

    scope = get_current_run_scope()
    if scope is None:
        return None, None, None
    try:
        if operation == "copy":
            source_path, destination_path = scope.assert_copy_allowed(src, dest)
        else:
            source_path, destination_path = scope.assert_move_allowed(src, dest)
        # move_item/copy_item place the source basename below ``dest``.  Check
        # that final path too; validating only the destination directory would
        # leave a name/reparse race at the service boundary.
        scope.assert_mutation_allowed(
            destination_path / source_path.name,
            operation,
        )
        return str(source_path), str(destination_path), None
    except (RunScopeViolation, OSError, ValueError, TypeError) as exc:
        return None, None, _run_scope_error(exc)


def _scope_trash_destination() -> Dict[str, Any] | None:
    """Ensure scoped deletes cannot fall back to a workspace-level trash."""

    scope = get_current_run_scope()
    if scope is None:
        return None
    try:
        from . import file_explorer_service

        trash_root = getattr(file_explorer_service, "_trash_root", None)
        if callable(trash_root):
            scope.assert_mutation_allowed(str(trash_root()), "delete-trash")
    except (RunScopeViolation, OSError, ValueError, TypeError) as exc:
        return _run_scope_error(exc)
    return None


def _check_permission_sync(tool_name: str, args: Dict[str, Any]) -> bool:
    from ..external_llm_permission import check_permission_sync

    return check_permission_sync(tool_name, args)


def _authorized_workspace_path(path: str, operation: str) -> tuple[str | None, Dict[str, Any] | None]:
    """LLM向けlegacy操作を、現在ユーザーが所有する保存領域へ解決する。"""

    # A coding run has an immutable repository boundary which must take
    # precedence over the interactive user-files resolver.  Without this
    # branch, a relative path could silently resolve into another user's
    # workspace before AgentRunScope sees it.
    scope_access = "read"
    if operation in {"削除", "移動"}:
        scope_access = "delete"
    elif operation not in {"読み取り"}:
        scope_access = "mutation"
    scoped_path, scope_error = _scope_path(
        path,
        access=scope_access,
        operation=operation,
    )
    if get_current_run_scope() is not None:
        return scoped_path, scope_error

    from ..os_operations.tools import (
        _check_user_permission,
        _get_user_files_root,
    )

    raw = str(path or "").strip()
    root = _get_user_files_root()
    if os.path.isabs(raw):
        target = Path(raw).resolve()
    else:
        target = (root / raw).resolve()

    try:
        target.relative_to(root)
    except ValueError:
        return None, {"success": False, "error": "ワークスペース外のパスは指定できません。"}

    permission_error = _check_user_permission(str(target), operation)
    if permission_error:
        return None, permission_error
    return str(target), None


def _is_storage_scope_root(path: str) -> bool:
    """`_users/user_*` / `_projects/project_*` 自体への破壊操作を識別する。"""
    from ..os_operations.tools import _get_user_files_root

    try:
        parts = Path(path).resolve().relative_to(_get_user_files_root()).parts
    except ValueError:
        return False
    return (
        len(parts) == 2
        and parts[0] in {"_users", "_projects"}
        and parts[1].startswith(("user_", "project_"))
    )


def _enterprise_project_write_error(
    *paths: str,
    operation: str = "作成",
) -> Dict[str, Any] | None:
    """Delegate managed-storage protection to the canonical OS-tools guard.

    The file-explorer tools are a legacy mutation surface, so they must use
    exactly the same Enterprise managed-namespace policy as ``os_operations``.
    Keep this adapter lazy to avoid the file-explorer/service import cycle and
    check every path supplied by a multi-path operation (for example both the
    source and destination of move/copy).
    """
    try:
        from ..os_operations.tools import (
            _enterprise_project_write_error as canonical_guard,
        )
    except Exception:
        # A failed import must not silently turn the compatibility surface into
        # an unmanaged writer.  Match the canonical helper's fail-closed
        # contract when this module is loaded in a stripped build.
        return {
            "success": False,
            "error": (
                "Enterprise状態を安全に確認できないため、汎用agent書き込みを"
                "拒否しました。"
            ),
        }

    for path in paths:
        try:
            error = canonical_guard(str(path or ""), operation)
        except Exception:
            # Keep legacy callers fail-closed if a future canonical guard
            # cannot evaluate a path safely.
            return {
                "success": False,
                "error": (
                    "Enterprise状態を安全に確認できないため、汎用agent書き込みを"
                    "拒否しました。"
                ),
            }
        if error:
            return error
    return None


def _create_directory_target(parent: str, name: str) -> str | None:
    """Return the child path that ``create_directory`` will actually write."""

    try:
        return str(Path(parent) / _sanitize_name(name))
    except (TypeError, ValueError):
        # Keep malformed input on the service's existing validation/error path;
        # the parent is still checked by the caller before invoking it.
        return None


def _upload_file_target(parent: str, filename: str) -> str | None:
    """Return the final upload path after service-level name sanitisation."""

    try:
        safe_dirs, safe_name = _sanitize_relative_file_path(filename)
    except (AttributeError, TypeError, ValueError):
        # Invalid names are rejected by ``upload_file`` itself.  Do not change
        # that legacy response merely because this preflight cannot derive a
        # child path to inspect.
        return None
    return str(Path(parent).joinpath(*safe_dirs, safe_name))


def _transfer_target(source: str, destination: str) -> str:
    """Return the child destination used by ``move_item``/``copy_item``."""

    return str(Path(destination) / Path(source).name)


@tool
def create_workspace_directory(path: str, name: str) -> Dict[str, Any]:
    """ワークスペースに新しいフォルダを作成する
    
    Args:
        path: 親ディレクトリのパス（空文字でルート）
        name: 作成するフォルダ名
        
    Returns:
        Dict[str, Any]: 作成結果
    """
    print(f"[Tool] create_workspace_directory が呼び出されました: path={path}, name={name}")
    if not _check_permission_sync(
        "create_workspace_directory",
        {"path": path, "name": name},
    ):
        return {"success": False, "error": "ユーザーによってフォルダ作成がキャンセルされました。"}
    if get_current_run_scope() is not None:
        resolved, error = _scope_path(
            path,
            access="mutation",
            operation="create_directory",
        )
        if not error and resolved:
            error = _scope_child_path(
                resolved,
                name,
                operation="create_directory",
            )
    else:
        resolved, error = _authorized_workspace_path(path, "作成")
    if error or not resolved:
        return error or {"success": False, "error": "パスを解決できませんでした。"}
    target = _create_directory_target(resolved, name)
    guard_paths = [resolved]
    if target is not None:
        guard_paths.append(target)
    project_write_error = _enterprise_project_write_error(
        *guard_paths,
        operation="作成",
    )
    if project_write_error:
        return project_write_error
    return create_directory(resolved, name, is_admin=True)


@tool
def upload_workspace_file(
    path: str,
    filename: str,
    content_base64: str,
    overwrite: bool = False,
) -> Dict[str, Any]:
    """ワークスペースにファイルをアップロードする
    
    Base64エンコードされたファイル内容をアップロードします。
    
    Args:
        path: アップロード先ディレクトリのパス（空文字でルート）
        filename: ファイル名
        content_base64: Base64エンコードされたファイル内容
        overwrite: 同名ファイルが存在する場合に上書きするか（既定値: False）
        
    Returns:
        Dict[str, Any]: アップロード結果
    """
    print(
        f"[Tool] upload_workspace_file が呼び出されました: "
        f"path={path}, filename={filename}, overwrite={overwrite}"
    )
    if type(overwrite) is not bool:
        return {
            "success": False,
            "error": "overwrite は boolean で指定してください。",
            "error_code": "invalid_argument",
        }
    applied_work_rule: Dict[str, Any] | None = None
    try:
        from src.services.work_rule_service import resolve_work_rule_storage_path_for_turn_sync

        resolved_rule = resolve_work_rule_storage_path_for_turn_sync(
            filename=filename,
            path=path,
        )
        if resolved_rule and resolved_rule.get("resolved_path"):
            path = str(resolved_rule["resolved_path"])
            applied_work_rule = resolved_rule.get("applied_rule")
    except Exception:
        pass

    if not _check_permission_sync(
        "upload_workspace_file",
        {"path": path, "filename": filename, "overwrite": overwrite},
    ):
        return {"success": False, "error": "ユーザーによってファイル保存がキャンセルされました。"}
    try:
        content = base64.b64decode(content_base64)
    except Exception:
        return {"success": False, "error": "Base64デコードに失敗しました"}

    if get_current_run_scope() is not None:
        resolved, error = _scope_path(
            path,
            access="mutation",
            operation="upload",
        )
        if not error and resolved:
            error = _scope_child_path(resolved, filename, operation="upload")
    else:
        resolved, error = _authorized_workspace_path(path, "作成")
    if error or not resolved:
        return error or {"success": False, "error": "パスを解決できませんでした。"}
    if applied_work_rule is not None:
        os.makedirs(resolved, exist_ok=True)
    target = _upload_file_target(resolved, filename)
    guard_paths = [resolved]
    if target is not None:
        guard_paths.append(target)
    project_write_error = _enterprise_project_write_error(
        *guard_paths,
        operation="作成",
    )
    if project_write_error:
        return project_write_error
    result = upload_file(
        resolved,
        filename,
        content,
        is_admin=True,
        allow_overwrite=overwrite,
    )
    if isinstance(result, dict) and applied_work_rule is not None:
        result["applied_work_rule"] = {
            "rule_id": applied_work_rule.get("rule_id"),
            "rule_text": applied_work_rule.get("rule_text"),
            "scope_kind": applied_work_rule.get("scope_kind"),
            "scope_label": applied_work_rule.get("scope_label"),
            "storage_path": applied_work_rule.get("storage_path"),
        }
    return result


@tool
def delete_workspace_item(path: str) -> Dict[str, Any]:
    """ワークスペースのファイルまたはフォルダを削除する
    
    Args:
        path: 削除対象のパス
        
    Returns:
        Dict[str, Any]: 削除結果
    """
    print(f"[Tool] delete_workspace_item が呼び出されました: path={path}")
    if not _check_permission_sync("delete_workspace_item", {"path": path}):
        return {"success": False, "error": "ユーザーによって削除がキャンセルされました。"}
    if get_current_run_scope() is not None:
        resolved, error = _scope_path(
            path,
            access="delete",
            operation="delete",
        )
        if not error:
            error = _scope_trash_destination()
    else:
        resolved, error = _authorized_workspace_path(path, "削除")
    if error or not resolved:
        return error or {"success": False, "error": "パスを解決できませんでした。"}
    project_write_error = _enterprise_project_write_error(
        resolved,
        operation="削除",
    )
    if project_write_error:
        return project_write_error
    if not str(path or "").strip() or _is_storage_scope_root(resolved):
        return {
            "success": False,
            "error": "ユーザーまたはプロジェクトの保存領域ルートは削除できません。",
        }
    # Workspace files are user-owned content: a failed trash move must never
    # silently turn into an irreversible physical delete.  The service keeps
    # its default fail-soft mode for explicit external/admin absolute paths.
    return delete_item(resolved, is_admin=True, require_trash=True)


@tool
def move_workspace_item(src: str, dest: str) -> Dict[str, Any]:
    """ワークスペース内でファイルまたはフォルダを移動する
    
    Args:
        src: 移動元のパス
        dest: 移動先ディレクトリのパス
        
    Returns:
        Dict[str, Any]: 移動結果
    """
    print(f"[Tool] move_workspace_item が呼び出されました: src={src}, dest={dest}")
    if not _check_permission_sync("move_workspace_item", {"src": src, "dest": dest}):
        return {"success": False, "error": "ユーザーによって移動がキャンセルされました。"}
    if get_current_run_scope() is not None:
        resolved_src, resolved_dest, scope_error = _scope_move_paths(
            src,
            dest,
            operation="move",
        )
        if scope_error:
            return scope_error
        if not resolved_src or not resolved_dest:
            return {"success": False, "error": "移動元または移動先を解決できませんでした。"}
    else:
        resolved_src, src_error = _authorized_workspace_path(src, "移動")
        if src_error or not resolved_src:
            return src_error or {"success": False, "error": "移動元を解決できませんでした。"}
        resolved_dest, dest_error = _authorized_workspace_path(dest, "移動")
        if dest_error or not resolved_dest:
            return dest_error or {"success": False, "error": "移動先を解決できませんでした。"}
    if not str(src or "").strip() or _is_storage_scope_root(resolved_src):
        return {
            "success": False,
            "error": "ユーザーまたはプロジェクトの保存領域ルートは移動できません。",
        }
    project_write_error = _enterprise_project_write_error(
        resolved_src,
        resolved_dest,
        _transfer_target(resolved_src, resolved_dest),
        operation="移動",
    )
    if project_write_error:
        return project_write_error
    return move_item(resolved_src, resolved_dest, is_admin=True)


def _copy_workspace_item_impl(src: str, dest: str) -> Dict[str, Any]:
    """Copy after the outer tool permission has already been decided."""
    if get_current_run_scope() is not None:
        resolved_src, resolved_dest, scope_error = _scope_move_paths(
            src,
            dest,
            operation="copy",
        )
        if scope_error:
            return scope_error
        if not resolved_src or not resolved_dest:
            return {"success": False, "error": "コピー元またはコピー先を解決できませんでした。"}
    else:
        resolved_src, src_error = _authorized_workspace_path(src, "読み取り")
        if src_error or not resolved_src:
            return src_error or {"success": False, "error": "コピー元を解決できませんでした。"}
        resolved_dest, dest_error = _authorized_workspace_path(dest, "作成")
        if dest_error or not resolved_dest:
            return dest_error or {"success": False, "error": "コピー先を解決できませんでした。"}
    if not str(src or "").strip() or _is_storage_scope_root(resolved_src):
        return {"success": False, "error": "保存領域ルートはコピーできません。"}
    project_write_error = _enterprise_project_write_error(
        resolved_src,
        resolved_dest,
        _transfer_target(resolved_src, resolved_dest),
        operation="コピー",
    )
    if project_write_error:
        return project_write_error
    return copy_item(
        resolved_src,
        resolved_dest,
        is_admin=True,
        conflict_strategy="reuse_identical",
    )


@tool
def copy_workspace_item(src: str, dest: str) -> Dict[str, Any]:
    """ワークスペース内のファイルを冪等にコピーする

    同名・同内容のファイルが既にあれば成功として再利用し、内容が異なる
    同名ファイルは上書きも自動改名もしません。

    Args:
        src: コピー元ファイルのパス
        dest: コピー先ディレクトリのパス
    """
    if not _check_permission_sync("copy_workspace_item", {"src": src, "dest": dest}):
        return {"success": False, "error": "ユーザーによってコピーがキャンセルされました。"}
    return _copy_workspace_item_impl(src, dest)


@tool
def list_workspace_tree(
    path: str = "",
    max_depth: int = 3,
    include_files: bool = True,
    max_entries: int = 300,
) -> Dict[str, Any]:
    """ワークスペースのフォルダ構成を1回で上限付き再帰取得する

    Args:
        path: 調査するワークスペース内ディレクトリ
        max_depth: 再帰する深さ（1〜8）
        include_files: ファイルも含めるか
        max_entries: 最大返却件数（1〜1000）
    """
    resolved, error = _authorized_workspace_path(path, "読み取り")
    if error or not resolved:
        return error or {"success": False, "error": "パスを解決できませんでした。"}
    return walk_workspace_tree(
        resolved,
        max_depth=max_depth,
        include_files=include_files,
        max_entries=max_entries,
        is_admin=True,
    )


@tool
def get_workspace_file_info(path: str) -> Dict[str, Any]:
    """ワークスペースのファイル情報を取得する
    
    ファイルサイズ、作成日時、更新日時などの詳細情報を取得します。
    
    Args:
        path: ファイルまたはフォルダのパス
        
    Returns:
        Dict[str, Any]: ファイル/フォルダの詳細情報
    """
    print(f"[Tool] get_workspace_file_info が呼び出されました: path={path}")
    resolved, error = _authorized_workspace_path(path, "読み取り")
    if error or not resolved:
        return error or {"success": False, "error": "パスを解決できませんでした。"}
    return get_file_info(resolved, is_admin=True)
