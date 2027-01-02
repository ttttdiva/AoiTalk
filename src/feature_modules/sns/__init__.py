"""SNS・投稿・メディア運用の登録(個人版だけ)。"""
from __future__ import annotations

from .. import FeatureModule

MEDIA_OPERATIONS_READ_TOOL_NAMES = frozenset(
    {
        "media_operations_get_adapter_status",
        "media_operations_list_personas",
        "media_operations_get_persona",
        "media_operations_list_characters",
        "media_operations_get_character",
        "media_operations_list_persona_resources",
        "media_operations_list_platform_accounts",
        "media_operations_get_platform_account",
        "media_operations_list_research_routines",
        "media_operations_get_research_routine",
        "media_operations_list_research_runs",
        "media_operations_list_research_candidates",
        "media_operations_list_character_candidates",
        "media_operations_get_research_candidate",
        "media_operations_list_research_candidate_decisions",
        "media_operations_list_character_candidate_decisions",
        "media_operations_list_editorial_programs",
        "media_operations_list_content_items",
        "media_operations_get_content_item",
        "media_operations_list_content_variants",
        "media_operations_get_content_variant",
        "media_operations_get_variant_readiness",
        "media_operations_list_creative_recipes",
        "media_operations_get_creative_recipe",
        "media_operations_list_generation_workspaces",
        "media_operations_list_generation_plans",
        "media_operations_get_generation_plan",
        "media_operations_list_generation_runs",
        "media_operations_get_generation_run",
        "media_operations_list_actions",
        "media_operations_get_calendar",
    }
)
MEDIA_OPERATIONS_MUTATION_TOOL_NAMES = frozenset(
    {
        "media_operations_propose_persona",
        "media_operations_create_editorial_program",
        "media_operations_start_research_run",
        "media_operations_create_research_routine",
        "media_operations_triage_research_candidate",
        "media_operations_propose_candidate_triage",
        "media_operations_create_content_item",
        "media_operations_propose_content_promotion",
        "media_operations_create_content_variant",
        "media_operations_create_generation_plan",
        "media_operations_propose_generation",
        "media_operations_propose_qa",
        "media_operations_propose_rights",
        "media_operations_propose_action",
        "media_operations_propose_publication",
    }
)


class SnsFeature(FeatureModule):
    tool_names = {
        "operations_read": MEDIA_OPERATIONS_READ_TOOL_NAMES,
        "operations_mutation": MEDIA_OPERATIONS_MUTATION_TOOL_NAMES,
        "search_tools": frozenset({"x_search", "grok_x_search"}),
        # 道具の定義元。相談チャットの許可はここに挙げた module の道具だけを通す。
        "search_modules": frozenset({"src.tools.basic.grok_x_search", "src.feature_modules.sns.search_tools"}),
        "search_capabilities": frozenset({"x_search"}),
        "hosted_search_engines": frozenset({"grok_x_search"}),
        "public_search_engines": frozenset({"x_api", "x_cookie"}),
        "grok_key_engines": frozenset({"grok_x_search"}),
    }

    def url_ingest_mixins(self) -> tuple:
        from .post_ingest import PostIngestMixin

        return (PostIngestMixin,)

    async def link_preview(self, url: str, fetch):
        from .link_preview import preview

        return await preview(url, fetch)

    def card_meta_keys(self, kind: str) -> tuple:
        value = {"image": "twitter:image", "author": "twitter:creator"}.get(kind)
        return (("name", value),) if value else ()

    def tool_definitions(self, group: str) -> tuple:
        if group != "operations":
            return ()
        from .operations_tools import MEDIA_OPERATIONS_TOOL_DEFINITIONS

        return MEDIA_OPERATIONS_TOOL_DEFINITIONS

    def register_search_tools(self, registry, *, config, client, options: dict) -> bool:
        from .search_tools import register_x_search

        return register_x_search(registry, config=config, client=client, options=options)

    def register_search_aliases(self, registry, *, config, client, options: dict) -> bool:
        from .search_tools import register_grok_alias

        return register_grok_alias(registry, config=config, client=client, options=options)

    def tool_block_reason(self, name: str, config) -> str | None:
        if name != "grok_x_search":
            return None
        from ...llm.tool_policy import _policy_config_bool, _policy_config_get

        enabled = _policy_config_bool(
            _policy_config_get(config, "search.x_enabled", _policy_config_get(config, "search.grok_x_enabled", False)),
            default=False,
        )
        return None if enabled else "Grok X search is disabled in configuration"

    def web_search_preroute(self, query, config, usage_context, options: dict):
        from .web_route import preroute

        return preroute(query, config, usage_context, options)

    def web_search_route(self, query, *, config, options: dict):
        from ...tools.basic.x_search import x_search_async
        from .web_route import is_x_search_route

        if not is_x_search_route(query):
            return None
        return x_search_async(query, config=config, **options)

    def web_query_block_reason(self, query: str) -> str | None:
        from ...services.quick_search_service import normalize_local_search_query
        from .post_search import is_post_query
        from .web_route import is_x_search_route

        if (is_x_search_route(query) or is_post_query(query)
                or is_post_query(normalize_local_search_query(query))):
            return "この Web 検索では X の投稿を取得できません。X 検索を指定してください。"
        return None

    def search_tool_guidance(self, available) -> str:
        if available("x_search"):
            from ...tools.basic.x_search import X_SEARCH_INSTRUCTIONS

            return X_SEARCH_INSTRUCTIONS
        if available("grok_x_search"):
            return "ユーザーがGrok APIを明示したX検索には `grok_x_search` を使ってください。"
        return ""

    def direct_search_hint_lines(self) -> tuple[str, ...]:
        from ...tools.basic.x_search import X_SEARCH_INSTRUCTIONS

        return (X_SEARCH_INSTRUCTIONS,)

    def is_post_search_query(self, query: str) -> bool:
        from .post_search import is_post_query

        return is_post_query(query)

    def post_search(self):
        from . import post_search

        return post_search

    def search_source_kinds(self) -> dict:
        from .search_source import GenerationOutputSource

        return {GenerationOutputSource.kind: GenerationOutputSource()}

    def operations_kernels(self) -> tuple:
        from .operations_kernel import MediaKernel

        return (MediaKernel,)

    def external_action_provider_adapter(self):
        from ...services.media_provider_execution import MediaProviderExecutionRouter

        return MediaProviderExecutionRouter()

    def register_api(self, server) -> None:
        from .api import register

        register(server)

    def register_operations_routes(self, router, **context) -> None:
        from .operations_api import register_operations_routes

        register_operations_routes(router, **context)

    async def browser_profile_catalog(self, session, user_id: str) -> list:
        from .bridge_profiles import browser_profile_catalog

        return await browser_profile_catalog(session, user_id)


FEATURE = SnsFeature()
