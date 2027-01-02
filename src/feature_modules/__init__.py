"""個人版だけの機能の登録口。

共通側が知るのは「機能が道具・API・振る舞いを足すことがある」ことと、ここに並ぶ呼び出し口だけ。
機能の名前・道具名・画面の API・判定の中身は、この package 直下の subpackage が ``FEATURE`` として
登録する。subpackage の無い配布では、どの呼び出し口も何も足さない。

subpackage の読み込み失敗は握りつぶさない。握りつぶすと個人版の機能が黙って消える。
登録内容は読み込み時の定数(道具名の集合、API の型)にも使うので、subpackage の ``__init__`` は軽く
保ち、重い import はメソッドの中で行う。
"""
from __future__ import annotations

import importlib
import pkgutil
from functools import lru_cache
from typing import Any


class FeatureModule:
    """登録が無いときの振る舞い。subpackage はこれを継承して上書きする。"""

    #: 道具の権限・公開の判定で使う名前の集合。鍵は共通側が決める。
    tool_names: dict[str, frozenset[str]] = {}

    def register_api(self, server) -> None:
        """認証つきの API ルーターをサーバーへ足す。"""

    def schedules(self, db_manager, *, config, runtime) -> dict:
        """定期に動かす処理。名前ごとに ``tick`` と ``interval_seconds`` を持つ object。"""
        return {}

    def register_operations_routes(self, router, **context) -> None:
        """業務の操作 API(``/api/operations``)へルートを足す。"""

    def operations_kernels(self) -> tuple:
        """``OperationsService`` に足す mixin。差し込み口は ``_KernelDefaults`` を参照。"""
        return ()

    def external_action_provider_adapter(self):
        """承認済みの外部操作を実行する provider。無ければ ``None``。"""
        return None

    # -- 通知

    def notification_suppressed(self, notification) -> bool:
        """配信せずに取り消す古い通知か。"""
        return False

    # -- URL の読み取り

    def url_ingest_mixins(self) -> tuple:
        """``UrlIngestService`` に足す mixin。差し込み口は ``_SpecialSources`` を参照。"""
        return ()

    async def link_preview(self, url: str, fetch):
        """専用の作り方がある URL のリンクプレビュー。扱わない URL は ``None``。"""
        return None

    def card_meta_keys(self, kind: str) -> tuple:
        """``og:`` に無いときに見る、外部サービス独自の meta の ``(属性, 値)``。"""
        return ()

    # -- 道具

    def register_tools(self, registry) -> None:
        """通常の会話で常に使える道具を足す。"""

    def tool_definitions(self, group: str) -> tuple:
        """共通の道具の束(``group``)へ足す定義。"""
        return ()

    def register_search_tools(self, registry, *, config, client, options: dict) -> bool:
        """検索の道具を足す(汎用の web_search より前)。"""
        return False

    def register_search_aliases(self, registry, *, config, client, options: dict) -> bool:
        """検索の道具を足す(汎用の取得の道具より後)。"""
        return False

    # -- 道具の扱い

    def revision_tool_groups(self) -> dict:
        """AgentRevision の ``tool_ids`` で指定できるグループ。"""
        return {}

    def external_action_subjects(self) -> dict:
        """利用者が外部の業務操作を禁じたときに、対象にする道具と語。"""
        return {}

    def request_gate(self, **context):
        """依頼文の解釈の特則。何も足さない場合は ``None``。"""
        return None

    def tool_block_reason(self, name: str, config) -> str | None:
        """設定で無効な道具の理由。"""
        return None

    # -- 検索

    def web_search_preroute(self, query, config, usage_context, options: dict):
        """汎用の Web 検索より先に処理する問い合わせ。``("result", 値)`` か ``None``。"""
        return None

    def web_search_route(self, query, *, config, options: dict):
        """非同期の検索経路へ回すときの awaitable。回さないときは ``None``。"""
        return None

    def web_query_block_reason(self, query: str) -> str | None:
        """汎用の Web 検索では扱えない問い合わせの理由。"""
        return None

    def search_tool_guidance(self, available) -> str:
        """指示文へ足す検索の道具の説明。``available(name)`` は道具が使えるか。"""
        return ""

    def direct_search_hint_lines(self) -> tuple[str, ...]:
        """検索を促すときに足す行。"""
        return ()

    def is_post_search_query(self, query: str) -> bool:
        """投稿検索を先に使う問い合わせか。"""
        return False

    def post_search(self):
        """投稿検索の実装(``await search(client, query, ...)``)。無ければ ``None``。"""
        return None

    def search_source_kinds(self) -> dict:
        """横断検索の出典の種類と、その権限確認・読み出しの実装。"""
        return {}

    # -- 担当

    def card_runners(self) -> dict:
        """カンバンのカードの出どころごとの、複数の段階を持つ仕事の進め方。"""
        return {}

    def off_roster_agent_slugs(self) -> frozenset[str]:
        """相談先の一覧に出さない担当。"""
        return frozenset()

    # -- Agent と自動実行

    def agent_capabilities(self) -> dict:
        """Agent の権限一覧へ足す項目。"""
        return {}

    def external_login_sites(self) -> tuple[str, ...]:
        """専用ブラウザの案内に例として挙げる、本人がログインする外部サイトの名前。"""
        return ()

    def restrict_generation_route(self, config, route):
        """module の実行中だけ掛ける、生成経路の制限。"""
        return route

    async def system_automations(self, server, manager, owner) -> list:
        """module が持つ自動実行の一覧(``AutomationView``)。"""
        return []

    def procedure_limits(self, procedure):
        """module の定期手順の ``(timeout, lease)`` 秒。"""
        return None

    async def browser_profile_catalog(self, session, user_id: str) -> list:
        """PC Bridge の手動接続で選べる profile の候補。"""
        return []


_excluded = False


def exclude_from_shared_contract() -> None:
    """共有の API 仕様書を作る道具専用。登録内容を読み込む前に呼ぶ。"""
    global _excluded
    _excluded = True
    modules.cache_clear()


@lru_cache(maxsize=1)
def modules() -> tuple[FeatureModule, ...]:
    if _excluded:
        return ()
    return tuple(
        importlib.import_module(f"{__name__}.{item.name}").FEATURE
        for item in sorted(pkgutil.iter_modules(__path__), key=lambda item: item.name)
        if item.ispkg
    )


def names(key: str) -> frozenset[str]:
    """``tool_names`` の同じ鍵を全機能からまとめる。"""
    return frozenset().union(*(module.tool_names.get(key, frozenset()) for module in modules()))


def schedules(db_manager, *, config, runtime) -> dict:
    result: dict = {}
    for module in modules():
        result.update(module.schedules(db_manager, config=config, runtime=runtime))
    return result


def register_api(server) -> None:
    for module in modules():
        module.register_api(server)


def register_operations_routes(router, **context) -> None:
    for module in modules():
        module.register_operations_routes(router, **context)


def operations_kernels() -> tuple:
    return tuple(kernel for module in modules() for kernel in module.operations_kernels())


def external_action_provider_adapter():
    return next((found for module in modules()
                 if (found := module.external_action_provider_adapter()) is not None), None)


def notification_suppressed(notification) -> bool:
    return any(module.notification_suppressed(notification) for module in modules())


def url_ingest_mixins() -> tuple:
    return tuple(mixin for module in modules() for mixin in module.url_ingest_mixins())


async def link_preview(url: str, fetch):
    for module in modules():
        found = await module.link_preview(url, fetch)
        if found is not None:
            return found
    return None


def card_meta_keys(kind: str) -> tuple:
    return tuple(key for module in modules() for key in module.card_meta_keys(kind))


def revision_tool_groups() -> dict:
    result: dict = {}
    for module in modules():
        result.update(module.revision_tool_groups())
    return result


def external_action_subjects() -> dict:
    result: dict = {}
    for module in modules():
        result.update(module.external_action_subjects())
    return result


def tool_definitions(group: str) -> tuple:
    return tuple(item for module in modules() for item in module.tool_definitions(group))


def register_tools(registry) -> None:
    for module in modules():
        module.register_tools(registry)


def register_search_tools(registry, **context: Any) -> bool:
    return any([module.register_search_tools(registry, **context) for module in modules()])


def register_search_aliases(registry, **context: Any) -> bool:
    return any([module.register_search_aliases(registry, **context) for module in modules()])


def request_gate(*, text: str, **context: Any):
    """``src.llm.tool_policy.RequestGate``。登録が無ければ依頼文をそのまま使う。"""
    from ..llm.tool_policy import RequestGate

    reason, ban_text, waived = None, text, False
    for module in modules():
        gate = module.request_gate(text=text, **context)
        if gate is None:
            continue
        reason = reason or gate.reason
        ban_text = gate.ban_text
        waived = waived or gate.ban_waived
    return RequestGate(reason=reason, ban_text=ban_text, ban_waived=waived)


def tool_block_reason(name: str, config) -> str | None:
    return next((reason for module in modules()
                 if (reason := module.tool_block_reason(name, config))), None)


def web_search_preroute(query, config, usage_context, options: dict):
    for module in modules():
        routed = module.web_search_preroute(query, config, usage_context, options)
        if routed is not None:
            return routed
    return None


def web_query_block_reason(query: str) -> str | None:
    return next((reason for module in modules()
                 if (reason := module.web_query_block_reason(query))), None)


def search_tool_guidance(available) -> str:
    return "".join(module.search_tool_guidance(available) for module in modules())


def direct_search_hint_lines() -> tuple[str, ...]:
    return tuple(line for module in modules() for line in module.direct_search_hint_lines())


def is_post_search_query(query: str) -> bool:
    return any(module.is_post_search_query(query) for module in modules())


def post_search():
    return next((found for module in modules()
                 if (found := module.post_search()) is not None), None)


def search_source_kinds() -> dict:
    result: dict = {}
    for module in modules():
        result.update(module.search_source_kinds())
    return result


def web_search_route(query, *, config, options: dict):
    for module in modules():
        routed = module.web_search_route(query, config=config, options=options)
        if routed is not None:
            return routed
    return None


def card_runners() -> dict:
    return {source: run for module in modules() for source, run in module.card_runners().items()}


def off_roster_agent_slugs() -> frozenset[str]:
    return frozenset().union(*(module.off_roster_agent_slugs() for module in modules()))


def agent_capabilities() -> dict:
    result: dict = {}
    for module in modules():
        result.update(module.agent_capabilities())
    return result


def external_login_sites() -> tuple[str, ...]:
    return tuple(site for module in modules() for site in module.external_login_sites())


def restrict_generation_route(config, route):
    for module in modules():
        route = module.restrict_generation_route(config, route)
    return route


async def system_automations(server, manager, owner) -> list:
    result: list = []
    for module in modules():
        result.extend(await module.system_automations(server, manager, owner))
    return result


def procedure_limits(procedure):
    return next((found for module in modules()
                 if (found := module.procedure_limits(procedure)) is not None), None)


async def browser_profile_catalog(session, user_id: str) -> list:
    result: list = []
    for module in modules():
        result.extend(await module.browser_profile_catalog(session, user_id))
    return result
