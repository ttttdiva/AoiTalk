"""成人向け（NSFW）の専用経路。個人版だけに含める。

DB に保存済みの鍵の名前はここで持つ。共通側の呼び出し口は ``src.special_routes``。
読み込み時の定数にも使われるので、重い import はメソッドの中で行う。
"""
from __future__ import annotations

from typing import Any

from src.special_routes import SpecialRoute


class NsfwRoute(SpecialRoute):
    team = "nsfw"
    team_label = "成人向け（NSFW）"
    use_label = "NSFW（成人向け）"
    job_key = "aoidots_adult_routing"
    control_key = "adult_routing_enabled"
    unavailable_message = "成人向け（NSFW）チームに利用できる経路がありません。AoiDots の 設定 › モデル選出 › NSFW用モデル を確認してください。"
    mode_conflict_message = "この仕事は通常のルーティングで開始されました。成人向けモードをオフにすると追加指示や回答を送れます。"

    purpose = "adult"

    def enabled(self, config: Any) -> bool:
        from pydantic import ValidationError

        from src.aoidots import control_plane
        from src.features import Features
        from src.jobs.team_composition import setting

        if Features.is_enterprise():
            return False
        saved = setting(config, control_plane.SETTING_KEY, {}) or {}
        try:
            control_plane.ControlSettings.model_validate(saved)
        except ValidationError:
            return False
        return saved.get(self.control_key) is True

    def routes(self, config: Any, **options: Any) -> list[dict]:
        from .routing import selected_routes

        return selected_routes(config, **options)

    @property
    def fallback_on(self) -> frozenset:
        from src.jobs.types import FailureClass

        return frozenset({FailureClass.QUOTA_EXHAUSTED, FailureClass.RATE_LIMITED,
                          FailureClass.UNAVAILABLE, FailureClass.AUTHENTICATION})

    def extend_control_patch(self, model: type) -> type:
        from pydantic import create_model

        return create_model(model.__name__, __base__=model, __module__=model.__module__,
                            **{self.control_key: (bool, False)})

    def extend_control_out(self, model: type) -> type:
        from pydantic import create_model

        # null means the setting is not exposed by this deployment profile.
        return create_model(model.__name__, __base__=model, __module__=model.__module__,
                            **{self.control_key: (bool | None, None)})

    def control_values(self, config: Any) -> dict[str, Any]:
        from src.features import Features

        return {self.control_key: None if Features.is_enterprise() else self.enabled(config)}

    def register_api(self, app: Any, server: Any) -> None:
        from .settings_api import register_nsfw_model_routes

        register_nsfw_model_routes(app, server)

    def migrate_specialty_config(self, jobs: dict) -> None:
        from .migration import migrate_specialty_config

        migrate_specialty_config(jobs)

    def describe_benchmark(self, description: str) -> str:
        # 評価の実績は説明文を含む hash で比較するので、個人版の文面を変えない。
        return description.replace("日本語文体は", "日本語文体、成人向け能力は")


ROUTE = NsfwRoute()
