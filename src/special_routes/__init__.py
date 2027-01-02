"""特別経路の登録口。

一部の仕事は、通常の経路選出ではなく専用の実行先に固定する。共通側が知るのは「印の付いた仕事があり得る」
ことと、ここに並ぶ呼び出し口だけ。印の名前・専用チーム・経路の選び方・画面の API・設定の移行は、この
package 直下の subpackage が ``ROUTE`` として登録する。subpackage の無い配布では全ての仕事が通常経路になる。

subpackage の読み込み失敗は握りつぶさない。握りつぶすと専用の仕事が通常の経路へ流れる。
登録内容は読み込み時の定数（台帳の用途・専門分野・依頼の分類）にも使うので、subpackage の
``__init__`` は軽く保ち、重い import はメソッドの中で行う。
"""
from __future__ import annotations

import importlib
import pkgutil
from collections.abc import Mapping
from functools import lru_cache
from types import MappingProxyType
from typing import Any

_EMPTY: Mapping[str, Any] = MappingProxyType({})


class SpecialRoute:
    """登録が無いときの振る舞い。subpackage はこれを継承して上書きする。"""

    #: 専用チームの id。台帳の用途・``agent_jobs.specialty_teams`` の鍵も同じ名前。
    team = ""
    team_label = ""
    use_label = ""
    #: Job の dossier・経路・attempt に付ける印。
    job_key = ""
    #: ``aoidots.control_plane`` の切り替えの項目名（API の項目名も同じ）。
    control_key = ""
    unavailable_message = "この仕事に使える専用の経路がありません。"
    mode_conflict_message = ""

    #: 依頼の用途の分類。
    purpose = ""

    @property
    def uses(self) -> tuple[str, ...]:
        return (self.team,) if self.team else ()

    @property
    def purposes(self) -> tuple[str, ...]:
        return (self.purpose,) if self.purpose else ()

    def flagged(self, data: Mapping[str, Any] | None) -> bool:
        return bool(self.job_key) and (data or {}).get(self.job_key) is True

    def marks(self, value: bool) -> dict[str, bool]:
        return {self.job_key: value} if self.job_key else {}

    def enabled(self, config: Any) -> bool:
        """持ち主が今の新しい仕事に専用経路を指定しているか。"""
        return False

    def routes(self, config: Any, **options: Any) -> list[dict]:
        return []

    @property
    def fallback_on(self) -> frozenset:
        """専用経路の中で次の候補へ移ってよい失敗の種類。"""
        return frozenset()

    def extend_control_patch(self, model: type) -> type:
        return model

    def extend_control_out(self, model: type) -> type:
        return model

    def control_values(self, config: Any) -> dict[str, Any]:
        return {}

    def register_api(self, app: Any, server: Any) -> None:
        return None

    def migrate_specialty_config(self, jobs: dict) -> None:
        return None

    def describe_benchmark(self, description: str) -> str:
        return description


class SpecialRouteUnavailable(RuntimeError):
    """専用の実行先を使えない。別の経路へ流してはならない。"""

    def __init__(self) -> None:
        super().__init__(current().unavailable_message)


class SpecialRoutePreflightUnavailable(SpecialRouteUnavailable):
    """The candidate failed before receiving the request."""


_excluded = False


def exclude_from_shared_contract() -> None:
    """共有の API 仕様書を作る道具専用。登録内容を読み込む前に呼ぶ。"""
    global _excluded
    _excluded = True
    current.cache_clear()


@lru_cache(maxsize=1)
def current() -> SpecialRoute:
    if _excluded:
        return SpecialRoute()
    found = [importlib.import_module(f"{__name__}.{item.name}").ROUTE
             for item in pkgutil.iter_modules(__path__) if item.ispkg]
    if len(found) > 1:
        raise RuntimeError("特別経路の登録は1つだけです")
    return found[0] if found else SpecialRoute()
