"""Free-only cloud LLM gateways reached through the existing OpenAI-compatible API client.

No separate harness exists for these services.  Each one is an ordinary ``api_llm`` provider; this
module is the single place that defines what is free, how a service is reached, whether it is usable
now, and the capabilities of each transport.

Free-route rules (enforced by :class:`FreeCloudTransport`; the provider account determines actual charges):
* only the listed model ids are sent, only to the provider's own ``/chat/completions`` URL;
* a provider whose account or key could be billed (Groq Developer plan, Cloudflare Workers AI paid
  plan, Vercel purchased credits, Cohere Production key) uses the configured free-route credentials
  only after free-plan confirmation or, for Vercel, live price and account checks;
* a provider that needs a key is unavailable until the key was verified by a real request
  (see :func:`verify_provider`); a changed key must be verified again.

"""
from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import httpx

LIST_SOURCE = "https://github.com/RitOnchain/awesome-free-ai-apis (data/providers.json, data/models.json)"
USER_AGENT = "AoiTalk/1.0"
ANONYMOUS_KEY = "anonymous"
_ACCOUNT_ID_RE = re.compile(r"^[0-9a-fA-F]{32}$")
_PAYMENT_HEADER_RE = re.compile(r"payment|x402|wallet|402", re.I)


@dataclass(frozen=True)
class FreeModel:
    id: str
    label: str
    context: int
    output: int
    tools: bool = True
    vision: bool = False
    reasoning: bool = False
    #: What was actually exercised against the live service, with the date.
    checked: str = ""
    #: Inference configuration note (reasoning mode / host-managed quantization).
    inference: str = ""
    #: Some providers require their own opaque reasoning on subsequent tool turns.
    native_reasoning_replay: bool = False
    #: This model's default silence limit of one Job model call (overrides the provider default).
    response_timeout_seconds: float | None = None
    #: How many cards may use it at once, for a model that takes only a few requests a minute.
    cards: int | None = None


@dataclass(frozen=True)
class FreeProvider:
    id: str
    label: str
    base_url: str  # may contain ``{account_id}``
    models: tuple[FreeModel, ...]
    cost_tier: str  # model ledger cost tier
    reset_period: str
    concurrency: int
    limits: str
    signup_url: str
    key_required: bool = True
    key_env: tuple[str, ...] = ()
    #: Owner confirmation that the account is on the free plan (it could otherwise be billed).
    confirm_env: str = ""
    confirm_text: str = ""
    account_env: str = ""
    #: The gateway may answer with a different model when the requested one is saturated.
    substitutes: bool = False
    #: Free hosts may use prompts to improve their service.
    prompt_may_be_used: bool = False
    steps: str = ""
    #: Default silence limit of one Job model call (the owner's ``agent_jobs.response_timeouts`` wins).
    #: A queued model then fails as unavailable and only that model is held.
    response_timeout_seconds: float | None = None

    @property
    def config_prefix(self) -> str:
        return self.id.replace("-", "_")

    @property
    def key_config(self) -> str:
        return f"{self.config_prefix}_api_key"

    @property
    def model_config(self) -> str:
        return f"{self.id}.model"

    @property
    def confirm_config(self) -> str:
        return f"{self.id}.free_plan_confirmed"

    @property
    def account_config(self) -> str:
        return f"{self.id}.account_id"

    @property
    def verified_config(self) -> str:
        return f"{self.id}.verified_key"

    def model(self, model_id: str) -> FreeModel | None:
        return next((m for m in self.models if m.id == model_id), None)


_OVH_CHECKED = ("2026-12-19 公式Catalogでexact ID・利用可・匿名2 req/minを確認。今回は推論未送信")
_NIM_CHECKED = ("2026-12-30 18:05〜18:20 所有キーで実測。約1.4〜2.8万トークンと道具1つで5モデル同時に各25回、"
                "約80秒で全125回成功。モデル別の中央値は0.7〜2.4秒")

PROVIDERS: dict[str, FreeProvider] = {p.id: p for p in (
    FreeProvider(
        id="kilo", label="Kilo AI Gateway（無料モデル）",
        base_url="https://ai-gateway.kilo.ai/api/v1", cost_tier="free_first", reset_period="none", concurrency=1,
        limits="匿名で IP あたり 200 リクエスト/時（無料モデルのみ。全無料モデル共通枠のため最高スコアの 1 モデルだけ登録する）", signup_url="https://kilo.ai/gateway",
        key_required=False, prompt_may_be_used=True,
        models=(
            FreeModel("reflection/beam-contributor", "Beam Contributor（Kilo 無料）", 1_048_576, 32768, reasoning=True,
                      checked="2026-12-29 匿名: HTTP 200・同一モデル応答・tool_calls 取得・道具の結果を渡した続きも完答"),
        ),
    ),
    FreeProvider(
        id="blockrun", label="BlockRun（無料モデル）",
        base_url="https://blockrun.ai/api/v1", cost_tier="free_first", reset_period="none", concurrency=1,
        limits="キー・ウォレット不要。無料枠が混雑すると 429（Retry-After 30 秒）か別の無料モデルでの応答になる",
        signup_url="https://blockrun.ai/free", key_required=False, substitutes=True, prompt_may_be_used=True,
        models=(
            FreeModel("nvidia/nemotron-3-super-120b", "Nemotron 3 Super 120B（BlockRun 無料）", 131072, 16384,
                      inference="reasoning切替可（既定設定）・提供元ホスト（量子化は未公開）",
                      checked="2026-12-12 匿名: HTTP 200・同一モデル応答・tool_calls 取得（tool_choice=auto）。"
                              "混雑時は 429（Retry-After 30 秒）や Lightning 要求の差し替え先として応答"),
            FreeModel("nvidia/nemotron-3.5-lightning", "Nemotron 3.5 Lightning（BlockRun 無料）", 1_000_000, 16384,
                      inference="reasoning切替可（既定設定）・提供元ホスト（量子化は未公開）",
                      checked="2026-12-12 匿名: HTTP 200・同一モデル応答・tool_calls 取得（tool_choice 指定時; "
                              "tool_choice=auto の短トークン要求では length で 0 件）。"
                              "混雑時は 429 や Nemotron 3 Super 120B 等への差し替えあり"),
        ),
    ),
    FreeProvider(
        id="ovh", label="OVH AI Endpoints（匿名・無料）",
        base_url="https://oai.endpoints.kepler.ai.cloud.ovh.net/v1", cost_tier="free_first", reset_period="none",
        concurrency=1,
        limits="公式匿名チャットは IP・モデル別2リクエスト/分。短時間の再送と429の再試行をモデル別に抑止。"
               "認証付き従量課金経路は使用しない。",
        signup_url="https://endpoints.ai.cloud.ovh.net/", key_required=False,
        models=(
            FreeModel("gpt-oss-120b", "GPT-OSS 120B（OVH）", 128000, 16384, reasoning=True, checked=_OVH_CHECKED),
            FreeModel("gpt-oss-20b", "GPT-OSS 20B（OVH）", 128000, 16384, reasoning=True, checked=_OVH_CHECKED),
        ),
    ),
    FreeProvider(
        id="groq", label="GroqCloud（無料プラン）",
        base_url="https://api.groq.com/openai/v1", cost_tier="free_daily", reset_period="daily", concurrency=2,
        limits="モデルごとに 10 リクエスト/分・100 リクエスト/日・8,000 TPM・200,000 TPD（公式レート制限表のモデル別枠。Free プランのみ）",
        signup_url="https://console.groq.com/keys", key_env=("GROQ_API_KEY",),
        confirm_env="GROQ_FREE_PLAN_CONFIRMED",
        confirm_text="無料枠用アカウントとして使用する（従量課金プランの場合はOFF）",
        steps="アカウント作成（カード不要・Free プラン）→ API Keys で作成",
        models=(
            FreeModel("openai/gpt-oss-120b", "GPT-OSS 120B（Groq）", 131000, 16384, reasoning=True),
            FreeModel("qwen/qwen3.8-27b", "Qwen3.8 27B（Groq）", 131000, 16384),
            FreeModel("openai/gpt-oss-20b", "GPT-OSS 20B（Groq）", 131000, 16384, reasoning=True),
        ),
    ),
    FreeProvider(
        id="zai", label="Z.AI（GLM Flash・無料契約限定）",
        base_url="https://api.z.ai/api/paas/v4", cost_tier="free_daily", reset_period="daily", concurrency=1,
        limits="直通の無料提供と超過課金なしを確認した契約のみ。NVIDIA NIM の GLM 枠とは別契約。",
        confirm_env="ZAI_FREE_PLAN_CONFIRMED", confirm_text="直通の GLM-4.7 Flash が無料で、超過課金がない契約を確認した",
        signup_url="https://z.ai/manage-apikey/apikey-list", key_env=("ZAI_API_KEY", "ZHIPUAI_API_KEY"),
        steps="アカウント作成（メール）→ API Keys で作成",
        models=(
            FreeModel("glm-4.7-flash", "GLM-4.7 Flash（Z.AI 無料）", 128000, 16384, reasoning=True),
        ),
    ),
    FreeProvider(
        id="cloudflare", label="Cloudflare Workers AI（無料 10,000 neurons/日）",
        base_url="https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/v1", cost_tier="free_daily",
        reset_period="daily", concurrency=1, limits="全モデル合計 10,000 neurons/日（Workers Free プランのみ。共通枠のため 1 モデルだけ登録する。neuron 単価が安く実利用量の多い GLM-4.7 Flash（5,500/36,400 neurons per M 入出力）を選択）",
        signup_url="https://dash.cloudflare.com/profile/api-tokens", key_env=("CLOUDFLARE_API_TOKEN",),
        account_env="CLOUDFLARE_ACCOUNT_ID", confirm_env="CLOUDFLARE_FREE_PLAN_CONFIRMED",
        confirm_text="Workers Free 枠として使用する（有料プランの場合はOFF）",
        steps="アカウント作成（カード不要）→ API トークン（Workers AI 権限）と Account ID を取得",
        models=(
            FreeModel("@cf/zai-org/glm-4.7-flash", "GLM-4.7 Flash（Cloudflare）", 131000, 16384,
                      reasoning=True),
        ),
    ),
    FreeProvider(
        id="nvidia-nim", label="NVIDIA NIM（無料トライアル）",
        base_url="https://integrate.api.nvidia.com/v1", cost_tier="free_first", reset_period="none", concurrency=1,
        limits="回数の上限はモデルごとに混雑状況で変動。トークン課金なし。電話番号認証が必要",
        signup_url="https://build.nvidia.com/settings/api-keys", key_env=("NVIDIA_API_KEY",),
        confirm_env="NVIDIA_NIM_FREE_PLAN_CONFIRMED", confirm_text="無料試用専用で従量課金に移行しない",
        steps="build.nvidia.com でアカウント作成（電話番号認証あり）→ API キー作成",
        response_timeout_seconds=300.0,
        models=(
            FreeModel("nvidia/nemotron-3-ultra-550b-a55b", "Nemotron 3 Ultra 550B（NVIDIA 無料）", 1_000_000, 32768,
                      reasoning=True, checked=_NIM_CHECKED),
            FreeModel("z-ai/glm-5.3-flash", "GLM-5.3 Flash（NVIDIA 無料）", 1_000_000, 32768,
                      reasoning=True, checked=_NIM_CHECKED),
            FreeModel("nvidia/nemotron-3.5-super-vl-120b-a12b", "Nemotron 3.5 Super VL（NVIDIA 無料）", 262_144, 16384,
                      checked=_NIM_CHECKED),
            FreeModel("qwen/qwen4-35b-a3b", "Qwen4 35B A3B（NVIDIA 無料）", 1_048_576, 32768,
                      reasoning=True, checked=_NIM_CHECKED),
            FreeModel("nvidia/nemotron-3.5-lightning-30b-a3b", "Nemotron 3.5 Lightning（NVIDIA 無料）", 1_000_000,
                      16384, checked=_NIM_CHECKED),
        ),
    ),
    FreeProvider(
        id="vercel-gateway", label="Vercel AI Gateway（単価 $0 モデル）",
        base_url="https://ai-gateway.vercel.sh/v1", cost_tier="free_first", reset_period="none", concurrency=2,
        limits="単価 $0 のモデルのみ。月 $5 枠とは独立。送信時に提供元の価格を検証",
        signup_url="https://vercel.com/ai-gateway", key_env=("VERCEL_AI_GATEWAY_API_KEY", "AI_GATEWAY_API_KEY"),
        confirm_env="VERCEL_AI_GATEWAY_FREE_TIER_CONFIRMED",
        confirm_text="単価 $0 のモデルを使用する",
        prompt_may_be_used=True,
        steps="AI Gateway API キーを設定（クレジット経路と共有）",
        models=(
            FreeModel("nvidia/nemotron-3.5-lightning-free", "Nemotron 3.5 Lightning（Vercel $0）", 1_000_000, 16384, reasoning=True),
            # Measured 2026-12-29: 5 requests a minute, which one card uses up.
            FreeModel("reflection/beam-contributor", "Beam Contributor（Vercel $0）", 1_048_576, 32768, reasoning=True, native_reasoning_replay=True,
                      cards=1),
            FreeModel("recursive/flint-v1.1", "Flint v1.1（Vercel $0）", 262144, 16384, reasoning=True),
        ),
    ),
    FreeProvider(
        id="vercel-credits", label="Vercel AI Gateway（月 $5 クレジット）",
        base_url="https://ai-gateway.vercel.sh/v1", cost_tier="promo_credit", reset_period="none", concurrency=1,
        limits="最大 $5 / 連続30日。実残高・料金上限を毎回確認し、未確定費用も永続予約。$0 モデルと独立。クレジット共通枠のため最高スコアの 1 モデルだけ登録する",
        signup_url="https://vercel.com/ai-gateway", key_env=("VERCEL_AI_GATEWAY_API_KEY", "AI_GATEWAY_API_KEY"),
        steps="単価 $0 経路と同じキーを使用。購入・自動補充・有料への切替は行わない",
        models=(
            FreeModel("alibaba/qwen3.7-flash", "Qwen3.7 Flash（Vercel 月額枠）", 991000, 16384, reasoning=True),
        ),
    ),
    FreeProvider(
        id="cohere", label="Cohere（トライアルキー）",
        base_url="https://api.cohere.ai/compatibility/v1", cost_tier="free_first", reset_period="none",
        concurrency=1, limits="20 リクエスト/分（モデルごと）・月 1,000 回（トライアルキー共通枠のため最高スコアの 1 モデルだけ登録する）",
        signup_url="https://dashboard.cohere.com/api-keys", key_env=("COHERE_API_KEY",),
        confirm_env="COHERE_FREE_PLAN_CONFIRMED",
        confirm_text="Trial キーとして使用する（Production キーの場合はOFF）",
        steps="アカウント作成（カード不要）→ Trial キーを作成（Production キーは有料のため使わない）",
        models=(
            FreeModel("command-a-03-2025", "Command A 111B（Cohere トライアル）", 256000, 8192),
        ),
    ),
    FreeProvider(
        id="requesty", label="Requesty（無料モデル）",
        base_url="https://router.requesty.ai/v1", cost_tier="free_daily", reset_period="daily", concurrency=1,
        limits="新規組織は無料モデル合計 200 リクエスト/日・20 リクエスト/分（全無料モデル共通枠）"
               "。超過時は 429 で止まり課金なし。共通枠のため最高スコアの 1 モデルだけ登録する"
               "（公式無料一覧 2026-12-17 確認。無料対象は変わるため、許可リスト外は送らない）",
        signup_url="https://app.requesty.ai/api-keys", key_env=("REQUESTY_API_KEY",),
        confirm_env="REQUESTY_FREE_PLAN_CONFIRMED",
        confirm_text="支払い方法・残高なしで無料モデルだけを使う（有料モデル経路にしない）",
        prompt_may_be_used=True,
        steps="アカウント作成（カード不要）→ API Keys で作成。支払い方法は登録しない",
        models=(
            FreeModel("nvidia/nemotron-3-ultra-550b-a55b", "Nemotron 3 Ultra 550B（Requesty 無料）",
                      1_048_576, 65536, reasoning=True),
        ),
    ),
    # SambaNova Cloud は無料プロバイダとして登録しない。公式のレート制限ページには
    # 支払い方法未登録の Free Tier とあるが、2026-12-18 に新規のカード未登録キーで
    # 実測したところ HTTP 402（支払い方法が必要）だった。再登録は、カードなしの
    # 実リクエストが成功したことを確認してからにする。
)}

PROVIDER_IDS: tuple[str, ...] = tuple(PROVIDERS)
KEYLESS_PROVIDER_IDS: tuple[str, ...] = tuple(p.id for p in PROVIDERS.values() if not p.key_required)
#: Setting-key prefixes (web-saved keys must survive an empty environment variable).
CONFIG_KEY_PREFIXES: tuple[str, ...] = tuple(p.config_prefix + "_" for p in PROVIDERS.values())
#: ``config key -> environment variable`` pairs for keys that can come from the environment.
ENV_MAPPINGS: dict[str, str] = {
    p.key_config: p.key_env[0] for p in PROVIDERS.values() if p.key_required and p.key_env
}


def is_free_cloud(provider: Any) -> bool:
    return str(provider or "").strip().casefold() in PROVIDERS


def provider_spec(provider: Any) -> FreeProvider | None:
    return PROVIDERS.get(str(provider or "").strip().casefold())


def allowed_model_ids(provider: str) -> frozenset[str]:
    spec = PROVIDERS[provider]
    return frozenset(m.id for m in spec.models)


def default_model(provider: str) -> str:
    return PROVIDERS[provider].models[0].id


# ── configuration access ──────────────────────────────────────────────────────────────────────


def _cfg(config: Any, key: str, default: Any = None) -> Any:
    if isinstance(config, Mapping):
        if key in config:
            return config[key]
        node: Any = config
        for part in key.split("."):
            if not isinstance(node, Mapping) or part not in node:
                return default
            node = node[part]
        return node
    getter = getattr(config, "get", None)
    if callable(getter):
        value = getter(key, None)
        return default if value is None else value
    return default


def configured_key(config: Any, provider: str) -> str:
    spec = PROVIDERS[provider]
    if not spec.key_required:
        return ""
    shared = _cfg(config, PROVIDERS["vercel-gateway"].key_config, "") if provider == "vercel-credits" else ""
    values = (str(_cfg(config, spec.key_config, "") or ""), str(shared or ""), *(os.getenv(name, "") for name in spec.key_env))
    return next((value.strip() for value in values if value and value.strip()), "")


def account_id(config: Any, provider: str) -> str:
    spec = PROVIDERS[provider]
    if not spec.account_env:
        return ""
    value = str(_cfg(config, spec.account_config, "") or os.getenv(spec.account_env, "")).strip()
    return value if _ACCOUNT_ID_RE.fullmatch(value) else ""


def plan_confirmed(config: Any, provider: str) -> bool:
    """A configured or working key alone says nothing about paid overage."""
    spec = PROVIDERS[provider]
    if not spec.confirm_env:
        return True
    configured = _cfg(config, spec.confirm_config, None)
    if isinstance(configured, bool):
        return configured
    env = os.getenv(spec.confirm_env, "").strip().lower()
    if env:
        return env in {"1", "true", "yes", "on"}
    # Gateway additionally checks every upstream price at send time.
    return provider == "vercel-gateway"


def key_fingerprint(key: str) -> str:
    return hashlib.sha256(("aoitalk-free-cloud\0" + key).encode()).hexdigest()[:16]


def key_verified(config: Any, provider: str) -> bool:
    """The configured key was exercised by a real request (not merely stored)."""
    key = configured_key(config, provider)
    return bool(key) and str(_cfg(config, PROVIDERS[provider].verified_config, "") or "") == key_fingerprint(key)


def unavailable_reason(config: Any, provider: str) -> str | None:
    from src.jobs.team_composition import harness_paused

    spec = PROVIDERS[provider]
    if harness_paused(config, "api_llm", provider):
        return "disabled_by_owner"
    if not spec.key_required:
        return None
    if not configured_key(config, provider):
        return "key_not_configured"
    if spec.account_env and not account_id(config, provider):
        return "account_id_not_configured"
    if not plan_confirmed(config, provider):
        return "free_plan_disabled"
    if not key_verified(config, provider):
        return "connection_not_verified"
    return None


def available(config: Any, provider: str) -> bool:
    return unavailable_reason(config, provider) is None


def default_response_timeout(provider: Any, model: Any = None) -> float | None:
    """The built-in silence limit (seconds) for one Job model call: the model's, else the provider's."""
    spec = provider_spec(provider)
    if spec is None:
        return None
    row = spec.model(str(model or ""))
    if row is not None and row.response_timeout_seconds is not None:
        return row.response_timeout_seconds
    return spec.response_timeout_seconds


def native_reasoning_replay_required(provider: str, model: str) -> bool:
    """Exact provider/model contract; never replay into another provider."""
    spec = provider_spec(provider)
    row = spec.model(model) if spec is not None else None
    return bool(row and row.native_reasoning_replay)


def native_job_tools_allowed(config: Any, provider: str, model: str) -> bool:
    """Opt in only exact models with a verified native Job tool round trip.

    Connection checks alone do not establish this capability. Bind evidence
    to the current credential, including the anonymous-provider identity.
    """
    spec = provider_spec(provider)
    if spec is None or unavailable_reason(config, provider) is not None:
        return False
    row = next((item for item in spec.models if item.id == model), None)
    if row is None or not row.tools:
        return False
    evidence = _cfg(config, f"free_cloud.native_job_models.{provider}", {}) or {}
    if not isinstance(evidence, Mapping):
        return False
    models = evidence.get("models")
    return (evidence.get("credential") == native_evidence_identity(config, provider)
            and isinstance(models, list) and model in models)


def resolved_base_url(config: Any, provider: str) -> str:
    spec = PROVIDERS[provider]
    if "{account_id}" in spec.base_url:
        return spec.base_url.format(account_id=account_id(config, provider) or "ACCOUNT_ID")
    return spec.base_url


def _vercel_budget_status() -> dict[str, Any]:
    from .vercel_budget import budget_status
    return budget_status()


def setup_state(config: Any, provider: str) -> dict[str, Any]:
    """A safe summary for settings and reports; never contains the key."""
    spec = PROVIDERS[provider]
    reason = unavailable_reason(config, provider)
    return {
        "provider": provider, "label": spec.label, "key_required": spec.key_required,
        "key_configured": bool(configured_key(config, provider)) if spec.key_required else None,
        "available": reason is None, "reason": reason, "limits": spec.limits,
        "signup_url": spec.signup_url, "steps": spec.steps, "models": [m.id for m in spec.models],
        "needs_account_id": bool(spec.account_env),
        "account_configured": bool(account_id(config, provider)) if spec.account_env else None,
        "confirm_text": spec.confirm_text,
        "free_plan_confirmed": plan_confirmed(config, provider) if spec.confirm_env else None,
        "connection_verified": key_verified(config, provider) if spec.key_required else None,
        "prompt_may_be_used": spec.prompt_may_be_used, "substitutes": spec.substitutes,
        **({"credit_budget": _vercel_budget_status()} if provider == "vercel-credits" else {}),
    }


# ── catalog / ledger data ─────────────────────────────────────────────────────────────────────


def catalog_models(provider: str) -> list[dict[str, Any]]:
    spec = PROVIDERS[provider]
    return [{"id": m.id, "label": m.label, "context_window": m.context, "context_length": m.context,
             "max_output_tokens": m.output, "supports_tools": m.tools, "supports_reasoning": m.reasoning,
             **({"media": {"image": True, "audio": False}} if m.vision else {}),
             "description": f"{spec.limits}（無料枠のみ）"} for m in spec.models]


#: Exact model-card / official specification URLs per model version (verified HTTP 200; ordered more specific first).
MODEL_CARD_URLS: tuple[tuple[str, str], ...] = (
    ("reflection/beam-contributor", "https://vercel.com/ai-gateway/models/reflection/beam-contributor"),
    ("recursive/flint-v1.1", "https://vercel.com/ai-gateway/models/recursive/flint-v1.1"),
    ("stealth/glyph-cluster", "https://vercel.com/ai-gateway/models/stealth/glyph-cluster"),
    ("subquadratic/subq-savant-1.4", "https://vercel.com/ai-gateway/models/subquadratic/subq-savant-1.4"),
    ("qwen3.7-flash", "https://vercel.com/ai-gateway/models/alibaba/qwen3.7-flash"),
    ("qwen3-coder-next", "https://huggingface.co/Qwen/Qwen3-Coder-Next"),
    ("gpt-oss-120b", "https://huggingface.co/openai/gpt-oss-120b"),
    ("gpt-oss-20b", "https://huggingface.co/openai/gpt-oss-20b"),
    ("nemotron-3.5-lightning", "https://huggingface.co/nvidia/NVIDIA-Nemotron-3.5-Lightning-30B-A3B-BF16"),
    ("nemotron-3.5-super-vl", "https://huggingface.co/nvidia/NVIDIA-Nemotron-3.5-Super-VL-120B-A12B-BF16"),
    ("nemotron-3-ultra-550b", "https://huggingface.co/nvidia/NVIDIA-Nemotron-3-Ultra-550B-A55B-BF16"),
    ("nemotron-3-super-120b", "https://huggingface.co/nvidia/NVIDIA-Nemotron-3-Super-120B-A12B-BF16"),
    ("qwen4-35b-a3b", "https://huggingface.co/Qwen/Qwen4-35B-A3B"),
    ("qwen3.8-27b", "https://huggingface.co/Qwen/Qwen3.8-27B"),
    ("qwen3.5-397b-a17b", "https://huggingface.co/Qwen/Qwen3.5-397B-A17B"),
    ("deepseek-v4.1-flash-1017", "https://huggingface.co/deepseek-ai/DeepSeek-V4.1-Flash-1017"),
    ("mistral-small-3.2-24b", "https://huggingface.co/mistralai/Mistral-Small-3.2-24B-Instruct-2506"),
    ("mistral-large-4-1t", "https://huggingface.co/mistralai/Mistral-Large-4-1T-A52B"),
    ("glm-5.3-flash", "https://huggingface.co/zai-org/GLM-5.3-Flash"),
    ("glm-4.7-flash", "https://huggingface.co/zai-org/GLM-4.7-Flash"),
    ("glm-4.5-flash", "https://docs.z.ai/guides/llm/glm-4.5"),
    ("gemma-4-31b", "https://huggingface.co/google/gemma-4-31B-it"),
    ("nemotron-3-nano-omni", "https://huggingface.co/nvidia/Nemotron-3-Nano-Omni-30B-A3B-Reasoning-BF16"),
    ("gemma-4-26b-a4b", "https://huggingface.co/google/gemma-4-26b-a4b-it"),
    ("command-a-reasoning-08-2025", "https://huggingface.co/CohereLabs/command-a-reasoning-08-2025"),
    ("command-a-03-2025", "https://huggingface.co/CohereLabs/c4ai-command-a-03-2025"),
)

#: Public benchmark / official specification comparison URLs referenced for provisional relative placement.
MODEL_BENCHMARK_URLS: tuple[tuple[str, str], ...] = (
    ("gpt-oss-120b", "https://artificialanalysis.ai/models/comparisons/gpt-oss-120b-vs-gpt-oss-20b"),
    ("gpt-oss-20b", "https://artificialanalysis.ai/models/comparisons/gpt-oss-120b-vs-gpt-oss-20b"),
    ("glm-4.7-flash", "https://docs.z.ai/guides/llm/glm-4.7"),
    ("command-a-reasoning-08-2025", "https://docs.cohere.com/docs/command-a-reasoning"),
    ("command-a-03-2025", "https://docs.cohere.com/docs/command-a"),
)


def model_card_url(model_id: str) -> str:
    text = model_id.casefold()
    return next((url for key, url in MODEL_CARD_URLS if key in text), "")


def model_benchmark_url(model_id: str) -> str:
    text = model_id.casefold()
    return next((url for key, url in MODEL_BENCHMARK_URLS if key in text), "")


def model_inference_note(model: FreeModel) -> str:
    if model.inference:
        return model.inference
    mode = "reasoning対応（既定設定）" if model.reasoning else "通常推論（既定設定）"
    return f"{mode}・提供元ホスト（量子化は未公開）"


def ledger_note(spec: FreeProvider, model: FreeModel) -> str:
    bench = model_benchmark_url(model.id)
    bench_part = f" / 公開ベンチマーク・仕様 {bench}" if bench else ""
    parts = [f"無料枠向け（{spec.limits}）",
             f"推論設定: {model_inference_note(model)}",
             f"根拠: モデルカード {model_card_url(model.id)}{bench_part}。一覧 {LIST_SOURCE}"]
    if model.checked:
        parts.append(model.checked)
    elif spec.key_required:
        parts.append("キー設定・接続確認後に利用可（未確認）")
    if spec.substitutes:
        parts.append("混雑時は別モデルが応答するため、実応答が異なる結果は評価に混ぜない")
    return "。".join(parts)


# ── requested vs actual model ─────────────────────────────────────────────────────────────────


def _model_key(value: Any) -> str:
    text = str(value or "").strip().casefold()
    for prefix in ("@cf/",):
        if text.startswith(prefix):
            text = text[len(prefix):]
    text = re.sub(r"(:free|-free)$", "", text)
    return text


def response_matches_request(requested: Any, observed: Any) -> bool:
    """False only when the service demonstrably answered with a different model."""
    if not str(observed or "").strip() or not str(requested or "").strip():
        return True
    a, b = _model_key(requested), _model_key(observed)
    return a == b or a.rsplit("/", 1)[-1] == b.rsplit("/", 1)[-1]


def substituted_run(provider: Any, requested: Any, observed: Any) -> bool:
    return is_free_cloud(provider) and not response_matches_request(requested, observed)


def substituted_any(provider: Any, requested: Any, observed: Any) -> bool:
    """True when any observed model of a free gateway differs from the requested one."""
    names = [observed] if isinstance(observed, str) else list(observed or [])
    return any(substituted_run(provider, requested, name) for name in names)


# ── transport ─────────────────────────────────────────────────────────────────────────────────


class FreeCloudTransport(httpx.AsyncBaseTransport):
    """Send only free, allow-listed requests to the provider's own chat endpoint."""

    def __init__(self, config: Any, provider: str, *, api_key: str, transport: httpx.AsyncBaseTransport | None = None):
        self.config = config
        self.provider = provider
        self.api_key = api_key
        self.transport = transport or httpx.AsyncHTTPTransport(
            retries=0, limits=httpx.Limits(max_keepalive_connections=0))

    def _error(self, request: httpx.Request, status: int, message: str) -> httpx.Response:
        return httpx.Response(status, request=request, json={"error": {"message": message}})

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        spec = PROVIDERS[self.provider]
        expected_url = resolved_base_url(self.config, self.provider) + "/chat/completions"
        if request.method != "POST" or str(request.url) != expected_url:
            return self._error(request, 403, "Free cloud route allows only its own chat endpoint")
        if unavailable_reason(self.config, self.provider) is not None:
            return self._error(request, 403, "Free cloud provider is not available")
        if spec.key_required:
            if (not self.api_key or self.api_key != configured_key(self.config, self.provider)
                    or request.headers.get("authorization") != f"Bearer {self.api_key}"):
                return self._error(request, 403, "Free cloud credential mismatch")
        else:
            # Never forward any credential to an anonymous gateway.
            request.headers.pop("authorization", None)
        try:
            body = json.loads(await request.aread())
        except (TypeError, ValueError):
            return self._error(request, 400, "Invalid request body")
        if not isinstance(body, dict) or body.get("model") not in allowed_model_ids(self.provider):
            return self._error(request, 400, "Model is not on the free allow-list")
        # Pay-per-request gateways (x402 / wallet) accept payment headers: never forward one.
        for name in [name for name in request.headers if _PAYMENT_HEADER_RE.search(name)]:
            del request.headers[name]
        request.headers["User-Agent"] = USER_AGENT
        if self.provider in {"vercel-gateway", "vercel-credits"}:
            from .vercel_budget import guarded_send
            return await guarded_send(self.provider, spec.model(body["model"]), body, request, self.transport.handle_async_request)
        if self.provider == "ovh":
            from .ovh_anonymous_limits import send
            return await send(body["model"], request, self.transport.handle_async_request)
        return await self.transport.handle_async_request(request)

    async def aclose(self) -> None:
        await self.transport.aclose()


def build_http_client(config: Any, provider: str, *, api_key: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=FreeCloudTransport(config, provider, api_key=api_key),
                             follow_redirects=False, timeout=httpx.Timeout(600.0, connect=5.0))


# ── connection verification (a real request, no benchmark) ────────────────────────────────────

_PROBE_TOOL = {"type": "function", "function": {
    "name": "get_status", "description": "Return the status of a named item.",
    "parameters": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}}}


async def probe_provider(config: Any, provider: str, *, model: str | None = None,
                         client: httpx.AsyncClient | None = None) -> dict[str, Any]:
    """One minimal tool-call request; returns a secret-free result (never raises for HTTP errors)."""
    spec = PROVIDERS[provider]
    model = model or default_model(provider)
    key = configured_key(config, provider)
    if model not in allowed_model_ids(provider):
        # The connection check is bound by the same free allow-list as every other request.
        return {"provider": provider, "model": model, "ok": False, "error": "model_not_allowed"}
    if spec.key_required and not key:
        return {"provider": provider, "model": model, "ok": False, "error": "key_not_configured"}
    if spec.account_env and not account_id(config, provider):
        return {"provider": provider, "model": model, "ok": False, "error": "account_id_not_configured"}
    if not plan_confirmed(config, provider):
        # The verification request itself can be billable.
        return {"provider": provider, "model": model, "ok": False, "error": "free_plan_disabled"}
    headers = {"Content-Type": "application/json", "User-Agent": USER_AGENT}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    body = {"model": model, "max_tokens": 200, "temperature": 0, "tools": [_PROBE_TOOL], "tool_choice": "auto",
            "messages": [{"role": "user", "content": "Call get_status with name 'alpha'."}]}
    own = client is None
    http = client or httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=8.0), follow_redirects=False)
    try:
        url = resolved_base_url(config, provider) + "/chat/completions"
        if provider in {"vercel-gateway", "vercel-credits"}:
            from .vercel_budget import guarded_send
            request = http.build_request("POST", url, headers=headers, json=body)
            response = await guarded_send(provider, spec.model(model), body, request,
                                          lambda req: http.send(req, stream=True))
            await response.aread()
            await response.aclose()
        elif provider == "ovh":
            from .ovh_anonymous_limits import send
            request = http.build_request("POST", url, headers=headers, json=body)
            response = await send(model, request, lambda req: http.send(req, follow_redirects=False))
        else:
            response = await http.post(url, headers=headers, content=json.dumps(body))
    except httpx.HTTPError as exc:
        return {"provider": provider, "model": model, "ok": False, "error": type(exc).__name__}
    finally:
        if own:
            await http.aclose()
    result: dict[str, Any] = {"provider": provider, "model": model, "http": response.status_code,
                              "ok": response.status_code == 200}
    if response.status_code != 200:
        result["error"] = "auth_failed" if response.status_code in {401, 403} else (
            "rate_limited" if response.status_code == 429 else f"http_{response.status_code}")
        return result
    try:
        payload = response.json()
        message = (payload.get("choices") or [{}])[0].get("message") or {}
    except ValueError:
        return {**result, "ok": False, "error": "invalid_json"}
    observed = payload.get("model")
    result.update(resp_model=observed, tool_calls=len(message.get("tool_calls") or []),
                  substituted=not response_matches_request(model, observed))
    return result


#: A retired model must not block a valid key: later models are tried, but only a few (it is a connection check).
_VERIFY_MODEL_ATTEMPTS = 3
#: Outcomes that say nothing about another model of the same provider.
_VERIFY_STOP_ERRORS = frozenset({"auth_failed", "key_not_configured", "account_id_not_configured", "free_plan_disabled",
                                 "rate_limited", "ConnectError", "ConnectTimeout"})


async def verify_provider(config: Any, provider: str, *, save: bool = True,
                          client: httpx.AsyncClient | None = None) -> dict[str, Any]:
    """Probe a keyed provider and, on success with the requested model, store the key fingerprint."""
    spec = PROVIDERS[provider]
    result: dict[str, Any] = {}
    for model in spec.models[:_VERIFY_MODEL_ATTEMPTS]:
        result = await probe_provider(config, provider, model=model.id, client=client)
        if (result.get("ok") and not result.get("substituted")) or result.get("error") in _VERIFY_STOP_ERRORS:
            break
    verified = bool(result.get("ok") and not result.get("substituted"))
    result["verified"] = verified
    result["tools_verified"] = bool(verified and (result.get("tool_calls") or 0) > 0)
    if verified and save and spec.key_required:
        import asyncio
        from ..app_config_store import update_app_config_keys_sync
        stored = await asyncio.to_thread(
            update_app_config_keys_sync,
            {spec.verified_config: key_fingerprint(configured_key(config, provider))})
        result["stored"] = bool(stored)
    return result


# ── native Job tool round trip (evidence for ``native_job_tools_allowed``) ─────────────────────

_ROUNDTRIP_VALUE = "green-4127"


def _probe_message(payload: Any) -> dict[str, Any]:
    choices = payload.get("choices") if isinstance(payload, Mapping) else None
    message = (choices or [{}])[0].get("message") if isinstance(choices, list) and choices else None
    return message if isinstance(message, dict) else {}


async def probe_native_roundtrip(config: Any, provider: str, model: str, *,
                                 client: httpx.AsyncClient | None = None, timeout: float = 120.0) -> dict[str, Any]:
    """Tool call, tool result, final answer: what a native Job turn needs (secret-free, never raises).

    A connection check only shows that a tool call can be emitted. This also
    sends the tool result back and requires an answer that uses it, from the
    same model, without another tool call.
    """
    result: dict[str, Any] = {"provider": provider, "model": model, "ok": False}
    if model not in allowed_model_ids(provider):
        return {**result, "error": "model_not_allowed"}
    reason = unavailable_reason(config, provider)
    if reason is not None:
        # Probing is itself a request that the free-plan and key rules govern.
        return {**result, "error": reason}
    key = configured_key(config, provider)
    headers = {"Content-Type": "application/json", "User-Agent": USER_AGENT,
               **({"Authorization": f"Bearer {key}"} if key else {})}
    url = resolved_base_url(config, provider) + "/chat/completions"
    messages: list[dict[str, Any]] = [{"role": "user", "content": (
        "Call get_status with name 'alpha'. After the tool answers, reply with the exact status value only.")}]
    own = client is None
    http = client or httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=8.0), follow_redirects=False)
    try:
        for turn in (1, 2):
            body = {"model": model, "max_tokens": 1024, "temperature": 0, "tools": [_PROBE_TOOL],
                    "tool_choice": "auto", "messages": messages}
            try:
                response = await http.post(url, headers=headers, content=json.dumps(body))
            except httpx.HTTPError as exc:
                return {**result, "turn": turn, "error": type(exc).__name__}
            if response.status_code != 200:
                return {**result, "turn": turn, "http": response.status_code, "error": f"http_{response.status_code}"}
            try:
                payload = response.json()
            except ValueError:
                return {**result, "turn": turn, "error": "invalid_json"}
            if not response_matches_request(model, payload.get("model")):
                return {**result, "turn": turn, "error": "substituted", "resp_model": payload.get("model")}
            message = _probe_message(payload)
            calls = message.get("tool_calls") or []
            if turn == 1:
                call = calls[0] if calls and isinstance(calls[0], dict) else {}
                function = call.get("function") or {}
                try:
                    arguments = json.loads(function.get("arguments") or "")
                except (TypeError, ValueError):
                    arguments = None
                if function.get("name") != "get_status" or not isinstance(arguments, dict) or not call.get("id"):
                    return {**result, "turn": 1, "error": "no_tool_call"}
                assistant = {"role": "assistant", "content": message.get("content") or "", "tool_calls": [call]}
                if native_reasoning_replay_required(provider, model) and message.get("reasoning_content"):
                    assistant["reasoning_content"] = message["reasoning_content"]
                messages += [assistant, {"role": "tool", "tool_call_id": call["id"],
                                         "content": json.dumps({"name": arguments.get("name"), "status": _ROUNDTRIP_VALUE})}]
                continue
            if calls:
                return {**result, "turn": 2, "error": "tool_loop"}
            if _ROUNDTRIP_VALUE not in str(message.get("content") or ""):
                return {**result, "turn": 2, "error": "tool_result_unused"}
    finally:
        if own:
            await http.aclose()
    return {**result, "ok": True}


def native_evidence_identity(config: Any, provider: str) -> str:
    spec = PROVIDERS[provider]
    return key_fingerprint(configured_key(config, provider)) if spec.key_required else "anonymous"


def native_evidence_update(config: Any, provider: str, passed: list[str]) -> dict[str, Any]:
    """The evidence after ``passed`` round trips: kept for the same credential, limited to listed models.

    A later outage of a model (DEGRADED, queueing) is not a capability change,
    so earlier evidence of the same credential is kept.
    """
    identity = native_evidence_identity(config, provider)
    current = _cfg(config, f"free_cloud.native_job_models.{provider}", {}) or {}
    previous = current.get("models") if isinstance(current, Mapping) and current.get("credential") == identity else []
    allowed = allowed_model_ids(provider)
    models = sorted({m for m in [*(previous if isinstance(previous, list) else []), *passed] if m in allowed})
    return {"credential": identity, "models": models}
