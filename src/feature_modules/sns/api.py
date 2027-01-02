"""投稿・メディア運用と X Cookie の API 登録。"""
from __future__ import annotations

import importlib
import logging

from src.features import Features

from ...api.router_helpers import cookie_auth_dependency

logger = logging.getLogger(__name__)

# (factory の読み込み, 表示名)。どれか1つを読み込めなくても他の API は動かす。
# module 名は会社版の import 検査が追えるようにリテラルで書く。
_MEDIA_ROUTERS = (
    (lambda: importlib.import_module("src.api.media_operations_routes").create_media_operations_router,
     "Media Operations"),
    (lambda: importlib.import_module("src.api.media_operations_setup_routes").create_media_operations_setup_router,
     "Media Operations setup"),
    (lambda: importlib.import_module(
        "src.api.media_operations_research_routes").create_media_operations_research_router,
     "Media Operations research"),
    (lambda: importlib.import_module(
        "src.api.media_operations_generation_routes").create_media_operations_generation_router,
     "Media Operations generation"),
    (lambda: importlib.import_module(
        "src.api.media_operations_content_routes").create_media_operations_content_router,
     "Media Operations content"),
    (lambda: importlib.import_module(
        "src.api.media_operations_overview_routes").create_media_operations_overview_router,
     "Media Operations overview"),
)
_COOKIE_ROUTER = (
    lambda: importlib.import_module("src.api.x_cookie_routes").create_x_cookie_router,
    "Per-user X Cookie",
)


def register(server) -> None:
    routers = [_COOKIE_ROUTER]
    if not Features.is_enterprise():
        routers = [*_MEDIA_ROUTERS, *routers]
    require_auth = cookie_auth_dependency(server._enforce_cookie_auth)
    for load, label in routers:
        try:
            create = load()
        except ImportError:
            logger.warning("%s routes not available", label, exc_info=True)
            continue
        server.app.include_router(create(
            get_db_manager=lambda: server._db_manager,
            get_user_from_request=server._get_user_info_from_request,
            require_auth_dependency=require_auth,
        ))
        logger.info("%s routes registered", label)
