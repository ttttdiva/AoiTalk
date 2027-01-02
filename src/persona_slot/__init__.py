"""会話の担当（ペルソナ）の登録口。

共通側が知るのは「会話には担当の名前があり得る」ことと、ここに並ぶ呼び出し口だけ。担当の一覧と選択、
専用の生成経路、画面の API は、この package 直下の subpackage が ``PERSONA`` として登録する。
subpackage の無い配布では、担当は固定の単一「アシスタント」になる。

subpackage の読み込み失敗は握りつぶさない。握りつぶすと担当の設定が黙って既定へ戻る。
subpackage の ``__init__`` は軽く保ち、重い import はメソッドの中で行う。
"""
from __future__ import annotations

import importlib
import pkgutil
from collections.abc import Callable, Mapping
from contextlib import nullcontext
from functools import lru_cache
from typing import Any

from src.features import Features

ASSISTANT_SLUG = "assistant"
ASSISTANT_NAME = "アシスタント"


class FixedSwitchManager:
    """担当を切り替えられない場合の切り替え窓口。"""

    _current_character = ASSISTANT_SLUG
    _current_yaml = ASSISTANT_SLUG

    def register_callback(self, callback: Callable[[str, str], None]) -> None:
        return None

    def unregister_callback(self, callback: Callable[[str, str], None]) -> None:
        return None

    def switch_character(self, character_name: str, yaml_filename: str) -> bool:
        return False

    def get_current_character(self) -> str:
        return ASSISTANT_SLUG

    def get_current_yaml(self) -> str:
        return ASSISTANT_SLUG


class Persona:
    """登録が無いときの振る舞い（固定の単一アシスタント）。subpackage はこれを継承して上書きする。"""

    #: 画面とログで担当を指す語。
    noun = ASSISTANT_NAME
    #: ``agent_jobs`` の委譲などで担当を対象にする印。
    delegation_kind = ""

    # ── 担当の情報 ──

    def assistant_record(self) -> dict[str, Any]:
        return {"slug": ASSISTANT_SLUG, "name": ASSISTANT_NAME, "character_type": "assistant"}

    def fetch_record(self, name: str) -> dict[str, Any] | None:
        """名前か slug から担当の記録を引く。無ければ ``None``。

        固定の担当しか無い場合は、どの名前を指定しても固定の担当を返す。
        """
        return self.assistant_record() if str(name or "").strip() else None

    async def fetch_record_async(self, name: str) -> dict[str, Any] | None:
        return self.fetch_record(name)

    def list_records(self) -> list[dict[str, Any]]:
        return [self.assistant_record()]

    def switch_manager(self) -> Any:
        return FixedSwitchManager()

    def keyword_detectors(self, keyword_config: Mapping[str, Any], config: Any) -> list[Any]:
        """担当の切り替えを聞き取る検出器。"""
        return []

    def agent_tools(self, config: Any) -> list[Any]:
        """担当ごとの委譲ツール。"""
        return []

    async def knowledge_entries(self, name: str, recent_text: str) -> list[dict[str, Any]]:
        """担当に紐付く知識の断片。"""
        return []

    # ── 指示文 ──

    def instructions(
        self,
        character_config: Any,
        db_record: Mapping[str, Any],
        rp_settings: Mapping[str, Any] | None,
        scene_state: Mapping[str, Any] | None,
    ) -> str | None:
        """担当専用の指示文。``None`` なら通常のアシスタント指示を使う。"""
        return None

    def scene_direction(self) -> str:
        """担当専用の指示文に足す、場面の進め方の段落。専用の担当が無ければ空。"""
        return ""

    def intro(self, db_record: Any, display_name: str) -> str | None:
        """アシスタント指示の冒頭の紹介を差し替える。``None`` なら通常の紹介を使う。"""
        return None

    def custom_instructions_allowed(self, db_record: Any) -> bool:
        """利用者の追加指示を使う担当か。"""
        return True

    async def load_scene_state(self, session_id: str) -> dict[str, Any] | None:
        return None

    # ── 応答の生成 ──

    async def prepare_turn(
        self,
        session_id: Any,
        user_id: Any,
        name: str,
        exclude_message_id: Any,
        *,
        client: Any,
        images: bool,
    ) -> Any:
        """担当が専用の文脈を持つ場合の 1 回分の状態。通常は ``None``。"""
        return None

    def speaker_scope(self, turn: Any) -> Any:
        return nullcontext()

    async def finish_turn(self, turn: Any, reply_id: Any, config: Any) -> None:
        return None

    def public_reply_metadata(self, metadata: dict[str, Any]) -> dict[str, Any]:
        return metadata

    def owns_reply(self, turn: Any) -> bool:
        """生成に失敗した返答を履歴へ残さない担当の発話中か。"""
        return False

    def private_window(self) -> Any:
        """進行中の担当専用の文脈窓。無ければ ``None``。"""
        return None

    async def respond_in_window(self, client: Any, window: Any, user_input: str, **options: Any) -> str:
        raise RuntimeError("担当専用の文脈窓は使えません")

    async def explicit_completion(
        self, client: Any, window: Any, user_input: str, image_data: Any, *, stream_callback: Any = None,
    ) -> str:
        raise RuntimeError("担当専用の文脈窓は使えません")

    def finalize_response(self, client: Any, response: str, stream_callback: Any, user_text: str = "") -> str:
        """同期の生成経路で返答を受け取った直後の後処理。"""
        return response

    def schedule_response_media(self, client: Any, response: str, *, stream_callback: Any = None) -> str:
        """返答を先に返し、付随する生成を裏で始める（同期経路）。"""
        return response

    async def attach_response_media(
        self,
        client: Any,
        response: str,
        *,
        message_id: str,
        stream_callback: Any,
        agent_run_id: Any,
        user_text: str,
    ) -> str:
        return response

    def analysis_eligible(self, config: Any, route: Mapping[str, Any]) -> bool:
        """担当の状態解析に使える経路か（ローカルの接続先の確認は呼び出し側）。"""
        return False

    # ── 会話の記録 ──

    async def start_conversation(self, user_id: str, session_id: Any) -> None:
        return None

    def fork_state_copier(self) -> Callable[..., Any] | None:
        return None

    async def message_deleted(self, session_id: Any) -> None:
        return None

    async def discard_conversation(self, session_id: Any) -> None:
        return None

    def chat_mode_condition(self, mode: str) -> Any:
        """チャットのモードで会話を絞る条件。絞らない場合は ``None``。"""
        if mode == "character":
            from sqlalchemy import false

            return false()
        return None

    async def settle_delegation(
        self, request_id: Any, *, card_id: str, owner: str, config: Any, broadcast: Any
    ) -> None:
        return None

    async def add_group_members(self, repo: Any, session_id: str, names: list[str]) -> list[dict[str, Any]]:
        """グループ会話の作成時に担当を参加させ、最初の発言を返す。"""
        return []

    async def group_responses(self, **request: Any):
        """担当のグループ応答と、保存後に呼ぶ後処理。担当がいなければ空。"""

        async def finish(saved: list) -> None:
            return None

        return [], finish

    # ── 画面の API ──

    def register_api(self, app: Any, server: Any) -> None:
        return None

    def register_config_routes(self, app: Any, server: Any, context: Any) -> None:
        return None

    def register_conversation_routes(self, router: Any, context: Any) -> None:
        return None

    def register_ecc_routes(self, router: Any, app_instance: Any, require_auth: Any) -> None:
        return None

    async def current_name(self, server: Any, request: Any) -> str:
        """``/api/config`` が返す今の担当の名前。"""
        return ASSISTANT_NAME

    def take_settings_update(self, updates: dict[str, Any], user_id: str) -> Any:
        """利用者設定の保存要求から、担当側が保存する部分を取り出す。"""
        return None


_excluded = False


def exclude_from_shared_contract() -> None:
    """共有の API 仕様書を作る道具専用。登録内容を読み込む前に呼ぶ。"""
    global _excluded
    _excluded = True
    _discover.cache_clear()


@lru_cache(maxsize=1)
def _discover() -> Persona:
    if _excluded:
        return Persona()
    found: list[Persona] = []
    # edition:personal begin character
    found = [importlib.import_module(f"{__name__}.{item.name}").PERSONA
             for item in pkgutil.iter_modules(__path__) if item.ispkg]
    if len(found) > 1:
        raise RuntimeError("会話の担当の登録は1つだけです")
    # edition:personal end character
    return found[0] if found else Persona()


def current() -> Persona:
    """今の構成で使う担当。会社版の構成では、subpackage があっても固定の担当を使う。"""
    if Features.is_enterprise():
        return Persona()
    return _discover()


def switch_manager() -> Any:
    """今の担当の切り替え窓口。"""
    return current().switch_manager()
