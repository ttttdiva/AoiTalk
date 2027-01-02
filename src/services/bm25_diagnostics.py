"""Fixed, content-free reasons emitted by the BM25 authorization boundary."""

BM25_DENIAL_FRAMES = {
    "bm25_runtime_user_mismatch": "llm/runtime_tool_registry.py:_context_for_turn",
    "bm25_runtime_project_mismatch": "llm/runtime_tool_registry.py:_context_for_turn",
    "bm25_user_missing": "services/bm25_scope.py:_authorize",
    "bm25_scope_checker_denied": "services/bm25_scope.py:_authorize",
    "bm25_project_hint_denied": "services/bm25_scope.py:_authorize",
    "bm25_project_acl_denied": "services/bm25_scope.py:_authorize",
    "bm25_app_identity_mismatch": "services/bm25_scope.py:_authorize",
    "bm25_app_context_mismatch": "services/bm25_scope.py:_authorize",
    "bm25_app_acl_denied": "services/bm25_scope.py:_authorize",
    "bm25_app_role_denied": "services/bm25_scope.py:_authorize",
    "bm25_app_binding_disabled": "services/bm25_scope.py:_authorize",
    "bm25_scope_unbound": "services/bm25_scope.py:_resolve_scope",
    "bm25_project_unbound": "services/bm25_scope.py:_resolve_scope",
    "bm25_user_unbound": "services/bm25_scope.py:_resolve_scope",
}


def bm25_safe_failure(code):
    frame = BM25_DENIAL_FRAMES.get(code) if type(code) is str else None
    return {"error_code": code, "source_frame": frame} if frame else {}
