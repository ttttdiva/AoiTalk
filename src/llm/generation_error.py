"""LLM応答生成の失敗理由を分類し、ユーザー向け日本語文言に変換するモジュール。

目的:
    例外を文字列へ潰す前に分類し、「なぜ失敗したのか」「次に何をすればよいのか」が
    分かる日本語をユーザー可視経路（チャット返信・生成ステータス）へ届ける。
    技術詳細は agent_runs.error などの可観測性経路向けに別途保持する。

重要:
    OpenAI は insufficient_quota（残高切れ・課金の問題）と rate_limit_exceeded
    （一時的なレート超過・待てば回復）の両方を HTTP 429 で返す。意味もユーザーが
    取るべき行動も全く違うため、ステータスコードだけで一括りにせず必ず
    error.code / error.type を見て分岐する。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import re
from typing import Any, Callable, Dict, Mapping, Optional
from urllib.parse import urlparse


class GenerationErrorKind:
    """分類結果の種別。"""

    INSUFFICIENT_QUOTA = "insufficient_quota"
    RATE_LIMIT = "rate_limit"
    AUTHENTICATION = "authentication"
    PERMISSION_DENIED = "permission_denied"
    MODEL_NOT_FOUND = "model_not_found"
    PRICE_LIMIT = "price_limit"
    INVALID_REQUEST = "invalid_request"
    CONTEXT_LENGTH = "context_length"
    CONNECTION = "connection"
    TIMEOUT = "timeout"
    SERVER_ERROR = "server_error"
    EMPTY_RESPONSE = "empty_response"
    OUTPUT_INCOMPLETE = "output_incomplete"
    LLM_NOT_CONFIGURED = "llm_not_configured"
    TOOL_FAILURE_CIRCUIT_OPEN = "tool_failure_circuit_open"
    TOOL_EXECUTION_BLOCKED = "tool_execution_blocked"
    READ_STAGNATION = "read_stagnation"
    UNKNOWN = "unknown"


# ユーザー向け文言（原因と次の行動が分かることを最優先にする）。
# 残高・レート制限・認証・権限は接続先名を含むため、下の
# ``_PROVIDER_SCOPED_MESSAGES`` が実際の接続先名で組み立てる。
# ここにはプロバイダーに依存しない文言だけを置く。
_USER_MESSAGES: Dict[str, str] = {
    GenerationErrorKind.PRICE_LIMIT: (
        "OpenRouterは無料モデルだけを使う設定です。選択中のモデルには無料のエンドポイントがありません。"
        "無料モデル（:free など）を選んでください。"
    ),
    GenerationErrorKind.MODEL_NOT_FOUND: (
        "指定されたモデルが利用できません。モデル設定を確認してください。"
    ),
    GenerationErrorKind.CONTEXT_LENGTH: (
        "入力がモデルのコンテキスト上限を超えました。"
        "会話を新しく始めるか、添付・参照する内容を減らしてください。"
    ),
    GenerationErrorKind.INVALID_REQUEST: (
        "LLMへのリクエストが受け付けられませんでした。"
        "モデル設定または送信内容を確認してください。"
    ),
    GenerationErrorKind.CONNECTION: (
        "LLMサーバーへ接続できません。"
        "ネットワークまたはサーバー設定を確認してください。"
    ),
    GenerationErrorKind.TIMEOUT: (
        "LLMサーバーからの応答がタイムアウトしました。"
        "しばらく待ってから再試行してください。"
    ),
    GenerationErrorKind.SERVER_ERROR: (
        "LLMサーバー側でエラーが発生しました。"
        "しばらく待ってから再試行してください。"
    ),
    GenerationErrorKind.EMPTY_RESPONSE: (
        "モデルから応答が返りませんでした。しばらく待ってから再試行してください。"
    ),
    GenerationErrorKind.OUTPUT_INCOMPLETE: (
        "モデルの出力が上限で打ち切られたか本文が空だったため、結果を保存しませんでした。"
        "出力上限・推論強度の設定を確認してから再試行してください。"
    ),
    GenerationErrorKind.LLM_NOT_CONFIGURED: (
        "クリップ取り込み用LLMが設定されていません。"
        "管理者にLLM設定を確認してください。"
    ),
    GenerationErrorKind.TOOL_FAILURE_CIRCUIT_OPEN: (
        "同じツールの失敗が繰り返されたため、自動処理を停止しました。"
        "途中の結果と保存状態を確認してください。"
    ),
    GenerationErrorKind.READ_STAGNATION: (
        "新しい情報が得られない読取が繰り返され、変更や検証に進めなかったため、自動処理を停止しました。"
        "ここまでの調査結果と未達の内容を確認してください。"
    ),
    GenerationErrorKind.TOOL_EXECUTION_BLOCKED: (
        "ツール実行が許可されていないため、自動処理を停止しました。"
        "権限・承認状態を確認してください。"
    ),
}

# 接続先ごとに文言が変わる種別。接続先が特定できないときは特定の会社名を
# 出さず、OpenAI と分かったときだけ従来の OpenAI 向け文言をそのまま使う。
_GENERIC_PROVIDER_LABEL = "LLM"


def _quota_message(label: str) -> str:
    if label == "OpenAI":
        return (
            "OpenAI APIプロジェクトの利用上限またはクレジットに問題があります。"
            "OpenAIのProject Limits / Billingを確認してください。"
        )
    if label == _GENERIC_PROVIDER_LABEL:
        return (
            "LLM APIの残高または利用上限に問題があります。"
            "利用中のプロバイダーのクレジット残高・請求設定を確認してください。"
        )
    return (
        f"{label} APIの残高または利用上限に問題があります。"
        f"{label}のクレジット残高・請求設定を確認してください。"
    )


def _rate_limit_message(label: str) -> str:
    return (
        f"{label} APIのレート制限に達しました。"
        "しばらく待ってから再試行してください。"
    )


def _authentication_message(label: str) -> str:
    return f"{label} APIキーが無効です。APIキーの設定を確認してください。"


def _permission_message(label: str) -> str:
    owner = (
        "利用中のプロバイダー" if label == _GENERIC_PROVIDER_LABEL else label
    )
    if label == "OpenAI":
        return (
            "このAPIキーでは指定されたモデルまたは機能を利用する権限がありません。"
            "OpenAIのプロジェクト権限とモデル設定を確認してください。"
        )
    return (
        "このAPIキーでは指定されたモデルまたは機能を利用する権限がありません。"
        f"{owner}のアカウント権限とモデル設定を確認してください。"
    )


_PROVIDER_SCOPED_MESSAGES: Dict[str, Callable[[str], str]] = {
    GenerationErrorKind.INSUFFICIENT_QUOTA: _quota_message,
    GenerationErrorKind.RATE_LIMIT: _rate_limit_message,
    GenerationErrorKind.AUTHENTICATION: _authentication_message,
    GenerationErrorKind.PERMISSION_DENIED: _permission_message,
}

# 設定・クライアントの provider_label（接続先 ID）から表示名への対応。
_PROVIDER_LABELS_BY_ID: Dict[str, str] = {
    "openai": "OpenAI",
    "openrouter": "OpenRouter",
    "deepseek": "DeepSeek",
    "deepinfra": "DeepInfra",
    "opencode-go": "OpenCode Go",
    # edition:personal begin free-team
    "hiapi": "HiAPI",
    # edition:personal end free-team
    "kimi": "Kimi",
    "moonshot": "Kimi",
    "gemini": "Gemini",
    "google": "Gemini",
    "anthropic": "Anthropic",
    "xai": "xAI",
    "antigravity-cli": "Antigravity CLI",
    "codex-cli": "Codex CLI",
    "claude-cli": "Claude Code",
    "grok-cli": "Grok Build CLI",
    # edition:personal begin personal-ai
    "grok-bot": "Grok Bot",
    "muse-remote": "Muse",
    # edition:personal end personal-ai
    "ollama": "Ollama",
    "sglang": "SGLang",
    "openai_compatible_local": "ローカルLLM",
}

# 例外が保持するリクエスト先ホスト（末尾一致）から表示名への対応。応答した
# 相手そのものなので、呼び出し側が渡すヒントより優先する。
_PROVIDER_LABELS_BY_HOST: tuple[tuple[str, str], ...] = (
    ("openai.azure.com", "Azure OpenAI"),
    ("openai.com", "OpenAI"),
    ("openrouter.ai", "OpenRouter"),
    ("deepseek.com", "DeepSeek"),
    ("deepinfra.com", "DeepInfra"),
    ("moonshot.ai", "Kimi"),
    ("moonshot.cn", "Kimi"),
    ("googleapis.com", "Gemini"),
    ("anthropic.com", "Anthropic"),
    ("x.ai", "xAI"),
)


def _known_provider_labels() -> tuple[str, ...]:
    labels = {_GENERIC_PROVIDER_LABEL}
    labels.update(_PROVIDER_LABELS_BY_ID.values())
    labels.update(label for _, label in _PROVIDER_LABELS_BY_HOST)
    return tuple(sorted(labels))


def provider_label_for_id(provider: Any) -> str | None:
    """接続先 ID を表示名へ変換する（未知なら None）。"""

    return _PROVIDER_LABELS_BY_ID.get(str(provider or "").strip().lower())


def _host_of(value: Any) -> str:
    if value is None:
        return ""
    host = getattr(value, "host", None)
    if not isinstance(host, str) or not host:
        try:
            host = urlparse(str(value)).hostname
        except ValueError:
            host = None
    return host.strip().lower() if isinstance(host, str) else ""


def _request_hosts(exc: BaseException) -> list[str]:
    """例外（と原因の連鎖）が保持するリクエスト先ホストを集める。"""

    hosts: list[str] = []
    seen: set[int] = set()
    current: BaseException | None = exc
    for _ in range(5):
        if current is None or id(current) in seen:
            break
        seen.add(id(current))
        request = getattr(current, "request", None)
        response = getattr(current, "response", None)
        for url in (
            getattr(request, "url", None),
            getattr(getattr(response, "request", None), "url", None),
            getattr(response, "url", None),
        ):
            host = _host_of(url)
            if host:
                hosts.append(host)
        current = current.__cause__ or current.__context__
    return hosts


def provider_label_for_exception(exc: BaseException) -> str | None:
    """例外が示すリクエスト先から接続先名を判別する（判別不能なら None）。"""

    for host in _request_hosts(exc):
        for suffix, label in _PROVIDER_LABELS_BY_HOST:
            if host == suffix or host.endswith(f".{suffix}"):
                return label
    return None


def _user_message_for_kind(kind: str, label: str) -> str | None:
    builder = _PROVIDER_SCOPED_MESSAGES.get(kind)
    if builder is not None:
        return builder(label)
    return _USER_MESSAGES.get(kind)


def user_message_for_generation_kind(
    kind: str, provider: Any = None
) -> str | None:
    """Return the canonical user message for an allowlisted failure kind.

    ``provider`` は接続先 ID または表示名。未指定・未知のときは特定の会社名を
    含まない文言を返す。
    """

    text = str(provider or "").strip()
    label = (
        provider_label_for_id(text)
        or (text if text in _known_provider_labels() else None)
        or _GENERIC_PROVIDER_LABEL
    )
    return _user_message_for_kind(str(kind or "").strip().lower(), label)


_DAILY_BUDGET_INSUFFICIENT_CODES = frozenset({
    "budget_insufficient",
    "request_budget_insufficient",
})

_DAILY_BUDGET_INSUFFICIENT_MESSAGE = (
    "本日の利用枠が不足しているため応答を完了できませんでした。"
    "別のモデルに切り替えるか、利用枠のリセット後に再試行してください。"
)


def is_canonical_generation_message(kind: str, message: Any) -> bool:
    """``message`` が ``kind`` の既知の接続先別文言のいずれかと完全一致するか。

    HTTP 境界は信頼できない任意の文言を通さない。接続先名を含む文言も、
    既知の接続先名と種別の閉じた組み合わせとの完全一致でだけ許可する。
    """

    if not isinstance(message, str) or not message:
        return False
    normalized = str(kind or "").strip().lower()
    if (
        normalized == GenerationErrorKind.INSUFFICIENT_QUOTA
        and message == _DAILY_BUDGET_INSUFFICIENT_MESSAGE
    ):
        return True
    return any(
        _user_message_for_kind(normalized, label) == message
        for label in _known_provider_labels()
    )


# 分類できない場合に使う既定文言（詳細は握り潰さず末尾へ付ける）
DEFAULT_GENERATION_FAILURE_MESSAGE = "応答生成に失敗しました。"


@dataclass(frozen=True)
class GenerationFailure:
    """応答生成失敗の分類結果。

    Attributes:
        kind: GenerationErrorKind のいずれか。
        user_message: ユーザーへそのまま見せる日本語文言。
        technical_detail: agent_runs.error などへ記録する技術詳細。
    """

    kind: str
    user_message: str
    technical_detail: str
    interruption_reason: str | None = None
    explicit_session_route: bool = False

    @property
    def is_empty_response(self) -> bool:
        return self.kind == GenerationErrorKind.EMPTY_RESPONSE


class ProviderResponseError(RuntimeError):
    """A provider returned an error envelope with a successful transport status."""

    def __init__(self, status_code: int):
        self.status_code = status_code
        super().__init__(f"Provider returned error code {status_code}")


class ModelOutputIncompleteError(RuntimeError):
    """A helper model call returned a truncated or empty body.

    Callers must not substitute a fixed fallback for this error: the request
    was accepted and billed, but the requested artifact was never produced.
    """

    def __init__(
        self,
        reason: str,
        *,
        transport: str,
        request_type: str = "",
        response_char_count: int = 0,
    ) -> None:
        self.reason = str(reason or "unknown")
        self.transport = str(transport or "")
        self.request_type = str(request_type or "")
        self.response_char_count = max(0, min(int(response_char_count), 1_000_000))
        super().__init__(
            f"model output incomplete: reason={self.reason} "
            f"transport={self.transport} request_type={self.request_type}"
        )


def _response_field(value: Any, key: str) -> Any:
    if isinstance(value, dict):
        return value.get(key)
    return getattr(value, key, None)


def require_complete_model_output(
    response: Any,
    text: str,
    *,
    transport: str,
    request_type: str = "",
) -> str:
    """Return ``text`` only when the provider reports a complete, non-empty body.

    Responses API: ``status == "incomplete"`` (e.g. ``incomplete_details.reason
    == "max_output_tokens"`` when reasoning consumed the output budget).
    Chat Completions: ``finish_reason == "length"``.
    """

    if transport == "openai.responses":
        if str(_response_field(response, "status") or "") == "incomplete":
            details = _response_field(response, "incomplete_details")
            reason = str(_response_field(details, "reason") or "incomplete")
            raise ModelOutputIncompleteError(
                reason,
                transport=transport,
                request_type=request_type,
                response_char_count=len(str(text or "")),
            )
    else:
        choices = _response_field(response, "choices") or []
        if not choices:
            # Some OpenAI-compatible gateways return HTTP 200 even for a 504.
            # Keep the numeric status for ordinary failure handling, never the
            # provider's diagnostic text, request, or credential fields.
            error = _response_field(response, "error")
            code = _response_field(error, "code")
            if isinstance(code, (str, int)) and re.fullmatch(r"[45][0-9]{2}", str(code)):
                raise ProviderResponseError(int(code))
        first = choices[0] if choices else None
        if first is not None and str(_response_field(first, "finish_reason") or "") == "length":
            raise ModelOutputIncompleteError(
                "length",
                transport=transport,
                request_type=request_type,
                response_char_count=len(str(text or "")),
            )
    if not str(text or "").strip():
        raise ModelOutputIncompleteError(
            "empty_output",
            transport=transport,
            request_type=request_type,
            response_char_count=len(str(text or "")),
        )
    return text


def empty_response_failure() -> GenerationFailure:
    """例外ではなく純粋に空応答だった場合の分類結果。"""
    return GenerationFailure(
        kind=GenerationErrorKind.EMPTY_RESPONSE,
        user_message=_USER_MESSAGES[GenerationErrorKind.EMPTY_RESPONSE],
        technical_detail="Assistant generation returned no response (empty response)",
    )


TOOL_FAILURE_REASON_MESSAGES: dict[str, str] = {
    "command_nonzero_exit": "同じコマンドが同じ終了結果を返しました。直前の出力と変更内容を確認してください。",
    "browser_timeout": "ブラウザ操作の期限を超えました。操作結果と終了を確認するまで再送しないでください。",
    "browser_queue_timeout": "ブラウザの利用枠の待機中に期限を超えました。今回は起動していません。",
    "browser_managed_exit_unknown": "専用ブラウザの終了が未確認です。操作結果と終了を照合するまで再送しないでください。",
    "browser_lease_confirming": "前の専用ブラウザの終了確認中です。後続の操作は開始していません。",
    "browser_managed_worker_failed": "専用ブラウザの処理に失敗しました。実行結果と動作環境を確認してください。",
    "browser_managed_busy": "専用ブラウザが使用中です。",
    "permission": "許可を確認できませんでした。",
    "input": "入力の形が合いませんでした。",
    "storage": "保存に失敗しました。",
    "conflict": "内容が読み取り後に変わっていたため、読み直しが必要です。",
}


def tool_failure_reason(result: Any) -> str:
    """Classify a failed tool result without exposing its contents to users."""
    if getattr(result, "authority_denial", None) or getattr(result, "policy_denial", None):
        return "permission"
    if getattr(result, "argument_rejection", None):
        return "input"
    import json
    raw = result if isinstance(result, dict) else getattr(result, "output", "")
    try:
        payload = raw if isinstance(raw, dict) else json.loads(raw)
    except (TypeError, ValueError):
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    code = str(payload.get("error_code") or payload.get("code") or getattr(result, "error_code", "") or "").casefold()
    for candidate in (code, payload.get("reason")):
        if isinstance(candidate, str) and candidate.startswith("browser_") and candidate in TOOL_FAILURE_REASON_MESSAGES:
            if candidate == "browser_timeout" and payload.get("failure_phase") == "queue":
                return "browser_queue_timeout"
            return candidate
    if any(part in code for part in ("permission", "denied", "forbidden", "unauthorized", "authority", "scope")):
        return "permission"
    if any(part in code for part in ("conflict", "stale", "revision", "version_mismatch", "precondition")):
        return "conflict"
    if any(part in code for part in ("invalid", "validation", "argument", "schema")):
        return "input"
    if any(part in code for part in ("save", "persist", "storage", "database", "write_failed")):
        return "storage"
    return "unknown"


def tool_failure_circuit_open_failure(
    *,
    family: str,
    signature: str = "",
    reason: str = "unknown",
) -> GenerationFailure:
    """Return the terminal failure for a framework-owned tool circuit.

    ``family`` and ``signature`` are already normalized by the breaker.  Keep
    the technical detail limited to those bounded identifiers so provider or
    tool output can never be copied into a persisted generation failure.
    """

    safe_family = str(family or "unknown").strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_.:-]{0,127}", safe_family):
        safe_family = "unknown"
    safe_signature = str(signature or "").strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_.:-]{0,255}", safe_signature):
        safe_signature = ""
    detail = f"tool_failure_circuit_open family={safe_family}"
    if safe_signature:
        detail += f" signature={safe_signature}"
    return GenerationFailure(
        kind=GenerationErrorKind.TOOL_FAILURE_CIRCUIT_OPEN,
        user_message=_USER_MESSAGES[GenerationErrorKind.TOOL_FAILURE_CIRCUIT_OPEN]
        + TOOL_FAILURE_REASON_MESSAGES.get(reason, "失敗の原因を確認できませんでした。"),
        technical_detail=detail,
    )


def read_stagnation_failure(*, signature: str = "") -> GenerationFailure:
    """Return the terminal checkpoint failure for repeated no-new-information reads."""

    safe_signature = str(signature or "").strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_.:-]{0,255}", safe_signature):
        safe_signature = ""
    detail = "read_stagnation"
    if safe_signature:
        detail += f" signature={safe_signature}"
    return GenerationFailure(
        kind=GenerationErrorKind.READ_STAGNATION,
        user_message=_USER_MESSAGES[GenerationErrorKind.READ_STAGNATION],
        technical_detail=detail,
    )


def tool_execution_blocked_failure(*, source: str) -> GenerationFailure:
    """Return a safe terminal failure for a framework-owned execution block."""

    safe_source = str(source or "framework").strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_.:-]{0,63}", safe_source):
        safe_source = "framework"
    return GenerationFailure(
        kind=GenerationErrorKind.TOOL_EXECUTION_BLOCKED,
        user_message=_USER_MESSAGES[GenerationErrorKind.TOOL_EXECUTION_BLOCKED],
        technical_detail=f"tool_execution_blocked source={safe_source}",
    )


def _openai_module() -> Optional[Any]:
    """OpenAI SDK を安全に import する（未インストールでも壊れない）。"""
    try:
        import openai  # type: ignore

        return openai
    except Exception:
        return None


def _error_payload(exc: BaseException) -> Dict[str, Any]:
    """例外から OpenAI エラーボディ（error オブジェクト）を可能な範囲で取り出す。"""
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict):
            return error
        return body

    response = getattr(exc, "response", None)
    if response is not None:
        try:
            parsed = response.json()
        except Exception:
            parsed = None
        if isinstance(parsed, dict):
            error = parsed.get("error")
            if isinstance(error, dict):
                return error
            return parsed
    return {}


def _error_code(exc: BaseException) -> str:
    """error.code / error.type / 例外の code 属性を正規化して返す。"""
    payload = _error_payload(exc)
    for key in ("code", "type"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip().lower()

    value = getattr(exc, "code", None)
    if isinstance(value, str) and value.strip():
        return value.strip().lower()
    # Some gateways flatten the JSON body into the exception message.  Keep a
    # narrow allowlist so the billing exhaustion marker is still classified
    # correctly without treating arbitrary provider prose as an error code.
    lowered_message = str(exc or "").strip().lower()
    for candidate in (
        "credit_balance_exhausted",
        "insufficient_quota",
        "rate_limit_exceeded",
        # 枠予約が枯渇したときの内部コード。未知扱いにすると
        # 利用者へ内部例外名が出るうえ、枠枯渇フォールバックも発火しない。
        "request_budget_insufficient",
        "budget_insufficient",
    ):
        if candidate in lowered_message:
            return candidate
    return ""


def _status_code(exc: BaseException) -> Optional[int]:
    value = getattr(exc, "status_code", None)
    if isinstance(value, int):
        return value
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    if isinstance(status, int):
        return status
    return None


def _classify_by_code(code: str) -> Optional[str]:
    """error.code / error.type から種別を決める。429 の分岐はここが要。"""
    if not code:
        return None
    if code in {
        "insufficient_quota",
        "billing_hard_limit_reached",
        "project_spend_limit_exceeded",
        "organization_spend_limit_exceeded",
        "quota_exceeded",
        # AoiTalk/OpenAI gateway responses may expose the billing exhaustion
        # reason under this code instead of OpenAI's ``insufficient_quota``.
        "credit_balance_exhausted",
        "quota_exhausted",
        "budget_insufficient",
        "request_budget_insufficient",
    }:
        return GenerationErrorKind.INSUFFICIENT_QUOTA
    if code in {"rate_limit_exceeded", "requests", "tokens"}:
        return GenerationErrorKind.RATE_LIMIT
    if code in {
        "invalid_api_key",
        "invalid_authentication",
        "authentication_error",
        "account_deactivated",
    }:
        return GenerationErrorKind.AUTHENTICATION
    if code in {"model_not_found", "unknown_model"}:
        return GenerationErrorKind.MODEL_NOT_FOUND
    if code in {"context_length_exceeded", "string_above_max_length"}:
        return GenerationErrorKind.CONTEXT_LENGTH
    if code in {"insufficient_permissions", "permission_denied", "unsupported_country_region_territory"}:
        return GenerationErrorKind.PERMISSION_DENIED
    return None



def _is_price_routing_failure(exc: BaseException) -> bool:
    """A routing 404 is not proof that the requested model does not exist."""
    if _status_code(exc) != 404:
        return False
    payload = _error_payload(exc)
    metadata = payload.get("metadata")
    if isinstance(metadata, dict):
        step = metadata.get("failed_routing_step")
        if isinstance(step, str) and step.strip().lower() == "filter by max price":
            return True
    # Narrow phrase only, including gateways that flatten their JSON body.
    markers = (
        "no endpoints found that satisfy the max price for this request",
        "no endpoints found matching your data policy",
    )
    message = payload.get("message")
    for text in (str(message or "").casefold(), str(exc).casefold()):
        if any(marker in text for marker in markers):
            return True
        # An offer to use the paid variant must not select it or leak the
        # provider response into per-project retries and exception logs.
        if "this model is unavailable for free" in text and "the paid version is available" in text:
            return True
    return False


def _is_budget_exceeded(exc: BaseException) -> bool:
    if _status_code(exc) != 403:
        return False
    payload = _error_payload(exc)
    metadata = payload.get("metadata")
    source = metadata.get("limit_source", "") if isinstance(metadata, dict) else ""
    if isinstance(source, str) and source.lower().startswith("openrouter_"):
        if "budget" in source.lower() or "key_limit" in source.lower():
            return True
    message = str(payload.get("message") or str(exc)).lower()
    return bool(re.search(r"budget\b.{0,100}\bexceeded\b|\bkey[ _-]+limit\b", message))


# What a provider's 429 must SAY for it to count as a daily limit.  A per-minute 429 ("free-models-per-min") and a bare 429 carry none of these.
_DAILY_LIMIT_MARKERS = ("free-models-per-day", "free_tier_daily", "wait for the daily reset")


@dataclass(frozen=True)
class DailyRateLimit:
    """A 429 whose response explicitly names a daily limit, with the moment the response says it lifts (when it says)."""

    reset_at_epoch: float | None = None
    retry_after_seconds: float | None = None


def _epoch_seconds(value: Any) -> float | None:
    """An epoch moment from a header-style value: milliseconds (>= 1e11) or seconds (>= 1e9); anything smaller is ambiguous and is not read."""

    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        value = value.strip()
        if not (value.isascii() and value.isdigit()):
            return None
    elif not isinstance(value, (int, float)):
        return None
    number = float(value)
    if number >= 1e11:
        number /= 1000.0
    return number if number >= 1e9 else None


def _header_value(headers: Any, name: str) -> Any:
    try:
        items = list(headers.items()) if hasattr(headers, "items") else []
    except Exception:
        return None
    for key, value in items:
        if isinstance(key, str) and key.strip().lower() == name:
            return value
    return None


def daily_rate_limit(exc: BaseException) -> DailyRateLimit | None:
    """The daily-limit evidence of ``exc``, or ``None``: only an HTTP 429 whose response explicitly names a daily limit qualifies.

    A 429 is otherwise a transient rate limit (retried / cooled down by the caller).  The response body's ``metadata.headers`` and the
    response headers are read for the reset moment; a value that is absent or not a plain number is ``None`` (the caller decides what that means).
    This runs in a failure path: an exception object that cannot be read is "no evidence", never a new exception.
    """

    try:
        return _daily_rate_limit(exc)
    except Exception:
        return None


def _daily_rate_limit(exc: BaseException) -> DailyRateLimit | None:
    if _status_code(exc) != 429:
        return None
    payload = _error_payload(exc)
    metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
    parts = [payload.get("message"), metadata.get("limit_source"), metadata.get("remedy_hint"), str(exc)]
    evidence = " ".join(part for part in parts if isinstance(part, str)).lower()
    if not any(marker in evidence for marker in _DAILY_LIMIT_MARKERS):
        return None
    response_headers = getattr(getattr(exc, "response", None), "headers", None)
    reset_at = _epoch_seconds(_header_value(metadata.get("headers"), "x-ratelimit-reset"))
    if reset_at is None:
        reset_at = _epoch_seconds(_header_value(response_headers, "x-ratelimit-reset"))
    retry_after = _header_value(response_headers, "retry-after")
    retry_seconds = float(retry_after) if isinstance(retry_after, str) and retry_after.strip().isascii() and retry_after.strip().isdigit() else None
    return DailyRateLimit(reset_at_epoch=reset_at, retry_after_seconds=retry_seconds)


def _classify_by_status(status: Optional[int]) -> Optional[str]:
    if status is None:
        return None
    if status == 401:
        return GenerationErrorKind.AUTHENTICATION
    if status == 402:
        return GenerationErrorKind.INSUFFICIENT_QUOTA
    if status == 403:
        return GenerationErrorKind.PERMISSION_DENIED
    if status == 404:
        return GenerationErrorKind.MODEL_NOT_FOUND
    if status == 408:
        return GenerationErrorKind.TIMEOUT
    if status == 429:
        # code で判別できなかった 429 は一時的なレート超過として扱う。
        return GenerationErrorKind.RATE_LIMIT
    if status in {400, 422}:
        return GenerationErrorKind.INVALID_REQUEST
    if status >= 500:
        return GenerationErrorKind.SERVER_ERROR
    return None


def _classify_by_exception_type(exc: BaseException) -> Optional[str]:
    openai = _openai_module()
    if openai is None:
        return None

    def _is(name: str) -> bool:
        error_type = getattr(openai, name, None)
        return isinstance(error_type, type) and isinstance(exc, error_type)

    if _is("APITimeoutError"):
        return GenerationErrorKind.TIMEOUT
    if _is("APIConnectionError"):
        return GenerationErrorKind.CONNECTION
    if _is("AuthenticationError"):
        return GenerationErrorKind.AUTHENTICATION
    if _is("PermissionDeniedError"):
        return GenerationErrorKind.PERMISSION_DENIED
    if _is("NotFoundError"):
        return GenerationErrorKind.MODEL_NOT_FOUND
    if _is("RateLimitError"):
        # 429 は insufficient_quota と rate_limit_exceeded の両方が来る。
        # ここへ到達するのは code で判別できなかった場合のみ。
        return GenerationErrorKind.RATE_LIMIT
    if _is("InternalServerError"):
        return GenerationErrorKind.SERVER_ERROR
    if _is("BadRequestError") or _is("UnprocessableEntityError"):
        return GenerationErrorKind.INVALID_REQUEST
    if _is("APIError"):
        # OpenRouter reports an upstream stall inside the SSE stream as a
        # plain APIError ("A Timeout Occurred") with no status code.
        message = str(exc).casefold()
        if "timeout occurred" in message or "timed out" in message:
            return GenerationErrorKind.TIMEOUT
    return None


def _classify_by_builtin_type(exc: BaseException) -> Optional[str]:
    if isinstance(exc, TimeoutError):
        return GenerationErrorKind.TIMEOUT
    if isinstance(exc, (ConnectionError, OSError)):
        return GenerationErrorKind.CONNECTION
    return None


def _chat_reset_at(exc: BaseException, now: datetime) -> datetime | None:
    """Read a provider deadline without exposing its raw error or response body."""
    from ..jobs.quota_status import parse_quota_reset_at
    from ..services.provider_failure_metadata import extract_provider_failure

    payload = _error_payload(exc)
    metadata = payload.get("metadata")
    headers = metadata.get("headers") if isinstance(metadata, Mapping) else None
    response = getattr(exc, "response", None)
    for value in (
        getattr(exc, "reset_at", None), getattr(exc, "quota_reset_at", None),
        getattr(exc, "returns_at", None), payload.get("reset_at"), payload.get("resets_at"),
        _header_value(headers, "x-ratelimit-reset"),
        _header_value(getattr(response, "headers", None), "x-ratelimit-reset"),
    ):
        if value is None:
            continue
        try:
            epoch = _epoch_seconds(value)
            when = (datetime.fromtimestamp(epoch, timezone.utc) if epoch else
                    value if isinstance(value, datetime) else datetime.fromisoformat(str(value)))
            if not when.tzinfo:
                when = when.replace(tzinfo=timezone.utc)
            if when > now:
                return when
        except (TypeError, ValueError, OverflowError, OSError):
            continue
    info = extract_provider_failure(exc) or {}
    seconds = info.get("retry_after_seconds") or getattr(exc, "retry_after_seconds", None)
    if isinstance(seconds, (int, float)) and seconds > 0:
        return now + timedelta(seconds=seconds)
    # edition:personal begin free-team
    if _error_code(exc) in _DAILY_BUDGET_INSUFFICIENT_CODES:
        return now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    # edition:personal end free-team
    return parse_quota_reset_at(str(exc)[:4096], now)


def chat_recovery_message(exc: BaseException, *, provider: str, model: str, billing: str | None = None) -> str:
    """Report only observed recovery times, including causes wrapped by the transport."""
    from ..jobs import quota_status
    from ..jobs.harness_routes import executor_id_for_provider, team_route_id

    now = datetime.now(timezone.utc)
    when = None
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        try:
            when = _chat_reset_at(exc, now)
        except Exception:
            when = None
        if when and when > now:
            break
        exc = exc.__cause__ or exc.__context__
    if not when or when <= now:
        ident = team_route_id(executor_id_for_provider(provider), provider)
        when = quota_status.back_at(quota_status.cached(), ident, model, billing=billing, now=now)
    if not when or when <= now:
        return "利用再開の時刻は未定です。"
    local = when.astimezone(timezone(timedelta(hours=9)))
    return f"利用再開の目安は{local:%m月%d日 %H:%M:%S}（日本時間）です。"


def route_setup_failure_message(code: str, selected: Mapping[str, Any] | None) -> str:
    """準備失敗を、選択中の経路に応じた利用者向け文にする。"""
    if code == "agent_route_session_selection_required":
        return "応答するモデルが選ばれていません。このチャットでモデルを選んで送ってください。"
    if not selected or not selected.get("provider") or not selected.get("model"):
        return "応答を始める前の準備に失敗しました。少し待ってもう一度送るか、モデルの選択で別のモデルを選んでください。"
    provider = selected["provider"]
    label = provider_label_for_id(provider) or provider
    model = selected["model"]
    prefix = f"選んだモデル（{label} · {model}）"
    if code in ("agent_route_session_selection_disabled", "agent_route_session_selection_model_disabled"):
        from ..jobs.model_ledger import disabled_message

        reason = disabled_message("model" if code == "agent_route_session_selection_model_disabled" else "provider")
        return prefix + f"は、いまの設定では使えません（{reason}）。設定で有効にするか、モデルの選択で別のモデルを選んでください。"
    if code == "agent_route_session_selection_paid_not_allowed":
        return prefix + "は、いまの設定では使えません（この提供元は従量課金が許可されていません）。AoiDots の 設定 › プロバイダー で従量課金を有効にするか、モデルの選択で別のモデルを選んでください。"
    return prefix + "が、いま応答できませんでした（実行の準備に失敗しました）。少し待ってもう一度送るか、モデルの選択で別のモデルを選んでください。"


class CLIExecutionFailed(RuntimeError):
    def __init__(self, detail: str, *, provider: str | None, model: str | None, code: str):
        super().__init__(detail)
        self.code = code
        self.route = {"provider": provider or "", "model": model or ""}


def cli_failure_code(text: str) -> str:
    from ..jobs.executors.failure import AUTHENTICATION_MARKERS, QUOTA_MARKERS

    text = text.casefold()
    if any(marker in text for marker in (*AUTHENTICATION_MARKERS,
            "oauth access token is expired", "oauth access token is unavailable",
            "oauth profile is unavailable", "oauth inference scope is unavailable")):
        return "authentication"
    if any(marker in text for marker in QUOTA_MARKERS):
        return "quota_exhausted"
    if "rate limit" in text or "429" in text:
        return "rate_limited"
    if any(marker in text for marker in ("exit code 127", "command not found", "cli not found",
            "executable not found", "is not recognized as an internal or external command",
            "no such file or directory")):
        return "cli_not_found"
    return "cli_failed"


def _selected_route_reason(code: str, authentication: bool, kind: str | None = None) -> str:
    # edition:personal begin personal-ai
    if code == "muse_vm_unavailable":
        return "Muse の VM が起動しませんでした"
    # edition:personal end personal-ai
    if code == "quota_exhausted":
        return "利用上限に達しています"
    if code == "rate_limited" or kind == GenerationErrorKind.RATE_LIMIT:
        return "利用が集中しています"
    if authentication or code in {"authentication", "authentication_failed", "auth_failed"}:
        return "認証を確認できません"
    if code == "cli_not_found":
        return "起動できません"
    if kind == GenerationErrorKind.PERMISSION_DENIED:
        return "利用権限がありません"
    if kind == GenerationErrorKind.CONTEXT_LENGTH:
        return "入力がモデルの長さの上限を超えています"
    if kind == GenerationErrorKind.CONNECTION:
        return "接続できませんでした"
    if kind == GenerationErrorKind.SERVER_ERROR:
        return "提供元でエラーが発生しました"
    if code == "connect_timeout" or kind == GenerationErrorKind.TIMEOUT:
        return "応答が時間切れになりました"
    if code == "model_unavailable" or kind == GenerationErrorKind.MODEL_NOT_FOUND:
        return "モデルが見つかりません"
    if kind == GenerationErrorKind.INSUFFICIENT_QUOTA:
        return "利用上限に達しています"
    return "一時的に利用できません"


def classify_generation_error(
    exc: BaseException, *, provider: Any = None
) -> GenerationFailure:
    """例外オブジェクトを分類し、ユーザー向け文言と技術詳細を返す。

    Args:
        exc: 応答生成中に発生した例外。
        provider: 呼び出し側が知る接続先 ID（任意）。例外が示すリクエスト先
            ホストから接続先を判別できた場合はそちらを優先する。

    Returns:
        GenerationFailure: 種別・ユーザー向け日本語文言・技術詳細。
    """
    technical_detail = f"{type(exc).__name__}: {exc}"
    selected = getattr(exc, "explicit_session_route", None)
    if isinstance(selected, dict):
        code = getattr(exc, "code", "")
        cause = exc.__cause__ or exc.__context__
        cause_kind = classify_generation_error(cause).kind if cause else None
        if cause_kind in (None, GenerationErrorKind.UNKNOWN):
            # The failure itself may carry the classification (for example a
            # stream idle timeout raised without a chained cause).
            own = (_classify_by_code(_error_code(exc)) or _classify_by_exception_type(exc)
                   or _classify_by_status(_status_code(exc)) or _classify_by_builtin_type(exc))
            cause_kind = own or cause_kind
        attempts = getattr(exc, "candidate_attempts", None)
        if attempts and attempts[-1].get("failure_code") == "quota_exhausted":
            code = "quota_exhausted"
        authentication = cause_kind == GenerationErrorKind.AUTHENTICATION
        reason = _selected_route_reason(code, authentication, cause_kind)
        label = provider_label_for_id(selected.get("provider")) or str(selected.get("provider") or "")
        model = str(selected.get("model") or "")
        if getattr(exc, "account_unsupported_model", False):
            message = f"選んだモデル（{label} · {model}）は、いまのアカウントでは使えません。モデルの選択で別のモデルを選んでください。"
        else:
            recovery = chat_recovery_message(exc, provider=selected.get("provider"), model=model, billing=selected.get("billing"))
            message = f"選んだモデル（{label} · {model}）が、いま応答できませんでした（{reason}）。{recovery}このチャットで別のモデルを選んで続きを送れます。"
        # edition:personal begin personal-ai
        if selected.get("provider") == "muse-remote" and any(
            value in ("agent_selection_denied", "agent_revision_stale", "agent_route_mismatch", "remote_target_agent_denied")
            for value in (code, getattr(cause, "code", None))
        ):
            message = "Muse用のAgentを選択できません。管理者がMuse設定のAgent、リビジョン、Chat経路と利用権限を確認してください。"
        # edition:personal end personal-ai
        return GenerationFailure(kind=cause_kind or GenerationErrorKind.UNKNOWN, user_message=message, technical_detail=technical_detail, explicit_session_route=True)
    if isinstance(exc, CLIExecutionFailed):
        label = provider_label_for_id(exc.route["provider"]) or exc.route["provider"] or _GENERIC_PROVIDER_LABEL
        model = exc.route["model"]
        selected_label = f"{label} · {model}" if model else label
        reason = _selected_route_reason(exc.code, False)
        recovery = chat_recovery_message(exc, provider=exc.route["provider"], model=model)
        message = f"選んだモデル（{selected_label}）が、いま応答できませんでした（{reason}）。{recovery}このチャットで別のモデルを選んで続きを送れます。"
        return GenerationFailure(kind=GenerationErrorKind.UNKNOWN, user_message=message, technical_detail=technical_detail, explicit_session_route=False)
    if isinstance(exc, ModelOutputIncompleteError):
        return GenerationFailure(
            kind=GenerationErrorKind.OUTPUT_INCOMPLETE,
            user_message=_USER_MESSAGES[GenerationErrorKind.OUTPUT_INCOMPLETE],
            technical_detail=technical_detail,
        )

    # code / type による判別を最優先する（429 の意味分岐がここに依存する）。
    error_code = _error_code(exc)
    kind = (GenerationErrorKind.INSUFFICIENT_QUOTA if _is_budget_exceeded(exc)
            else _classify_by_code(error_code))
    if kind in (None, GenerationErrorKind.MODEL_NOT_FOUND) and _is_price_routing_failure(exc):
        kind = GenerationErrorKind.PRICE_LIMIT
    if kind is None:
        kind = _classify_by_exception_type(exc)
    if kind is None:
        kind = _classify_by_status(_status_code(exc))
    if kind is None:
        kind = _classify_by_builtin_type(exc)

    if kind is None and getattr(exc, "user_facing", False):
        # アプリ自身が利用者向けに書いた文は、内部の例外名を付けずにそのまま伝える。
        return GenerationFailure(kind=GenerationErrorKind.UNKNOWN, user_message=str(exc),
                                 technical_detail=technical_detail)

    if kind is None:
        # 未知の例外は詳細を握り潰さず、そのまま添えて返す。
        return GenerationFailure(
            kind=GenerationErrorKind.UNKNOWN,
            user_message=(
                f"{DEFAULT_GENERATION_FAILURE_MESSAGE}"
                f"詳細: {technical_detail}"
            ),
            technical_detail=technical_detail,
        )

    label = (
        provider_label_for_exception(exc)
        or provider_label_for_id(provider)
        or _GENERIC_PROVIDER_LABEL
    )
    if (
        kind == GenerationErrorKind.INSUFFICIENT_QUOTA
        and error_code in _DAILY_BUDGET_INSUFFICIENT_CODES
    ):
        user_message = _DAILY_BUDGET_INSUFFICIENT_MESSAGE
    else:
        user_message = _user_message_for_kind(kind, label) or ""
    return GenerationFailure(
        kind=kind,
        user_message=user_message,
        technical_detail=technical_detail,
    )
