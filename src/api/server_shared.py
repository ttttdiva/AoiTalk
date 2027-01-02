"""WebChatServer 分割用の共有モジュールレベル定義。

元 server.py のファイル冒頭にあった import 群・可用性フラグ・logger をそのまま移設したもの。
server.py 本体と server_parts/ 配下の各 Mixin が `from .server_shared import *` で参照する。
ロジックは一切変更していない（移動のみ）。
"""


import asyncio
from concurrent.futures import CancelledError as FutureCancelledError
from contextlib import asynccontextmanager
import logging
import os
import sys
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Set
from pathlib import Path
from uuid import UUID

import jwt
from src.api.operations import Application
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.websockets import WebSocket
from starlette.responses import JSONResponse, FileResponse
from starlette.middleware.cors import CORSMiddleware
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired

from .router_helpers import cookie_auth_dependency
from ..features import Features
from .connection_manager import ConnectionManager
from .routes.api_token_routes import register_api_token_routes
from .routes.auth_routes import register_auth_routes
from .routes.agent_run_routes import register_agent_run_routes
# WS01 generic Agent identity/authority routes are kept in a separate module
# so existing conversation/Operations route contracts remain unchanged.
try:
    from .agent_identity_routes import create_agent_identity_router

    AGENT_IDENTITY_ROUTES_AVAILABLE = True
except ImportError:
    create_agent_identity_router = None
    AGENT_IDENTITY_ROUTES_AVAILABLE = False
from .routes.capabilities_routes import register_capabilities_routes
# edition:personal begin personal-ai
from .routes.chatgpt_web_routes import register_chatgpt_web_routes
# edition:personal end personal-ai
from .routes.config_routes import register_config_routes
# edition:personal begin voice
from .routes.yomi_linter_routes import register_yomi_linter_routes
# edition:personal end voice
from .routes.conversation_dispatch_routes import register_conversation_dispatch_routes
# edition:personal begin integrations
from .routes.crawler_routes import register_crawler_routes
# edition:personal end integrations
register_remote_server_routes = None
register_remote_proxy_routes = None
# edition:personal begin integrations
if not Features.is_enterprise():
    from .routes.remote_server_routes import register_remote_server_routes
    from .routes.remote_proxy_routes import register_remote_proxy_routes
# edition:personal end integrations
from .routes.document_storage_routes import register_document_storage_routes
from .routes.feedback_routes import register_feedback_routes
from .routes.file_explorer_routes import register_file_explorer_routes
# edition:personal begin free-team
from .routes.free_team_routes import register_free_team_routes
# edition:personal end free-team
from .routes.llm_routes import register_llm_routes
# edition:personal begin mobile
from .routes.mobile_command_routes import register_mobile_command_routes
# edition:personal end mobile
from .routes.ogp_routes import register_ogp_routes
from .routes.payloads import (
    effective_include_project_context,
    sanitize_response_model_selection,
)
from .routes.system_routes import register_system_routes
from .routes.user_admin_routes import register_user_admin_routes
from .routes.verification_data_routes import register_verification_data_routes
from .routes.websocket_routes import register_websocket_routes
from ..services.conversation_title_llm import generate_title_with_llm_client
from ..services.llm_model_catalog import build_llm_mode_state, model_supports_vision
from ..services.media_recognition_service import MediaRecognitionService
from ..services.ollama_model_service import OllamaModelManager
from ..runtime_features import runtime_feature_manager
from ..assistant.chat_attachment_utils import (
    build_message_with_attachment_context,
    inject_media_recognition_results,
    sanitize_chat_attachments,
)
from ..llm.multimodal import normalize_image_payloads

# Import database and login log repository
try:
    from ..memory.database import get_database_manager
    from ..memory.login_log_repository import LoginLogRepository
    from ..memory.user_repository import UserRepository

    USER_REPOSITORY_AVAILABLE = True
except ImportError:
    # Fallback for environments without database
    get_database_manager = None
    LoginLogRepository = None
    UserRepository = None
    USER_REPOSITORY_AVAILABLE = False

# Import authentication service
try:
    from .auth_service import get_auth_service

    AUTH_SERVICE_AVAILABLE = True
except ImportError:
    AUTH_SERVICE_AVAILABLE = False
    get_auth_service = None

# Import long-lived API token support (server-to-server access)
try:
    from ..memory.api_token_repository import (
        TOKEN_PREFIX as LONG_LIVED_TOKEN_PREFIX,
        ApiTokenRepository,
    )

    API_TOKEN_REPOSITORY_AVAILABLE = True
except ImportError:
    API_TOKEN_REPOSITORY_AVAILABLE = False
    ApiTokenRepository = None
    LONG_LIVED_TOKEN_PREFIX = "aoitpat_"

# Import BGM callback registry
try:
    from ..utils.audio_globals import set_bgm_callback
except ImportError:
    set_bgm_callback = None

# Import file explorer service (@メンションのファイル参照展開に使用)
try:
    from ..tools.file_explorer import get_full_content as explorer_get_full_content

    FILE_EXPLORER_AVAILABLE = True
except ImportError:
    FILE_EXPLORER_AVAILABLE = False
    explorer_get_full_content = None

# Import external LLM permission manager
try:
    from ..tools.external_llm_permission import (
        ExternalLLMPermissionManager,
        set_permission_manager,
    )

    EXTERNAL_LLM_PERMISSION_AVAILABLE = True
except ImportError:
    EXTERNAL_LLM_PERMISSION_AVAILABLE = False
    ExternalLLMPermissionManager = None
    set_permission_manager = None

from ..llm.generation_policy import resolve_generation_profile
from ..llm.planning_policy import resolve_planning_policy
from ..llm.tool_policy import (
    build_command_capability_context,
    command_capabilities_for_current_turn_text,
    filter_review_command_capabilities,
    protect_untrusted_command_context,
    sanitize_command_capabilities,
)

# Import os_operations user context functions
try:
    from ..tools.os_operations.tools import set_current_user_context

    OS_OPS_CONTEXT_AVAILABLE = True
except ImportError:
    OS_OPS_CONTEXT_AVAILABLE = False
    set_current_user_context = None

# Import Knowledge project context
try:
    from ..tools.knowledge import set_current_project_context as set_knowledge_project_context

    KNOWLEDGE_PROJECT_CONTEXT_AVAILABLE = True
except ImportError:
    set_knowledge_project_context = None
    KNOWLEDGE_PROJECT_CONTEXT_AVAILABLE = False

# Import project routes
try:
    from .project_routes import create_project_router

    PROJECT_ROUTES_AVAILABLE = True
except ImportError:
    PROJECT_ROUTES_AVAILABLE = False
    create_project_router = None

# Import Project Overview routes.
try:
    from .routes.project_overview_routes import create_project_overview_router

    PROJECT_OVERVIEW_ROUTES_AVAILABLE = True
except ImportError:
    PROJECT_OVERVIEW_ROUTES_AVAILABLE = False
    create_project_overview_router = None

# Import the project board routes.
try:
    from .routes.project_board_routes import create_project_board_router

    PROJECT_BOARD_ROUTES_AVAILABLE = True
except ImportError:
    PROJECT_BOARD_ROUTES_AVAILABLE = False
    create_project_board_router = None

# Import Project Docs candidate review routes.  Keep this boundary separate
# from the generic memory decision router so approval always goes through the
# canonical Project Information Docs writer.
try:
    from .project_docs_candidate_routes import create_project_docs_candidate_router

    PROJECT_DOCS_CANDIDATE_ROUTES_AVAILABLE = True
except ImportError:
    PROJECT_DOCS_CANDIDATE_ROUTES_AVAILABLE = False
    create_project_docs_candidate_router = None

# Resolution Knowledge Capture is an additive rollout surface.  Keep its
# import independently optional so a legacy checkout can still boot while the
# candidate-domain migration/services are being deployed.
try:
    from .knowledge_capture_routes import create_knowledge_capture_router

    KNOWLEDGE_CAPTURE_ROUTES_AVAILABLE = True
except ImportError:
    KNOWLEDGE_CAPTURE_ROUTES_AVAILABLE = False
    create_knowledge_capture_router = None

# Import the authenticated Engagement Operations kernel routes.  Keep this
# optional at composition time so a source-tree checkout without the optional
# operations migration can still boot and expose the remaining API surface.
try:
    from .operations_routes import create_operations_router

    OPERATIONS_ROUTES_AVAILABLE = True
except ImportError:
    OPERATIONS_ROUTES_AVAILABLE = False
    create_operations_router = None

# Import Knowledge routes
try:
    from .knowledge_routes import create_knowledge_router

    KNOWLEDGE_ROUTES_AVAILABLE = True
except ImportError:
    KNOWLEDGE_ROUTES_AVAILABLE = False
    create_knowledge_router = None

# Import Deep Research routes
try:
    from .deep_research_routes import create_deep_research_router

    DEEP_RESEARCH_ROUTES_AVAILABLE = True
except ImportError:
    DEEP_RESEARCH_ROUTES_AVAILABLE = False
    create_deep_research_router = None

# Import conversation routes
try:
    from .conversation_routes import (
        create_conversation_agent_router,
        create_conversation_router,
    )

    CONVERSATION_ROUTES_AVAILABLE = True
except ImportError:
    CONVERSATION_ROUTES_AVAILABLE = False
    create_conversation_agent_router = None
    create_conversation_router = None

# Import group chat routes
try:
    from .group_chat_routes import create_group_chat_router

    GROUP_CHAT_ROUTES_AVAILABLE = True
except ImportError:
    GROUP_CHAT_ROUTES_AVAILABLE = False
    create_group_chat_router = None

# Import skill routes
try:
    from .skill_routes import create_skill_router

    SKILL_ROUTES_AVAILABLE = True
except ImportError:
    SKILL_ROUTES_AVAILABLE = False
    create_skill_router = None

# Import task event routes
try:
    from .task_event_routes import create_task_router

    TASK_ROUTES_AVAILABLE = True
except ImportError:
    TASK_ROUTES_AVAILABLE = False
    create_task_router = None

# Import Webex routes
try:
    from .webex_routes import create_webex_router

    WEBEX_ROUTES_AVAILABLE = True
except ImportError:
    WEBEX_ROUTES_AVAILABLE = False
    create_webex_router = None

# Import mobile sync routes
SYNC_ROUTES_AVAILABLE = False
create_sync_router = None
# edition:personal begin mobile
try:
    from .sync_routes import create_sync_router

    SYNC_ROUTES_AVAILABLE = True
except ImportError:
    pass
# edition:personal end mobile

# Import Docs REST routes
try:
    from .docs_routes import create_docs_router

    DOCS_ROUTES_AVAILABLE = True
except ImportError:
    DOCS_ROUTES_AVAILABLE = False
    create_docs_router = None

# Import Meeting Processing API routes.  Keep this optional at composition
# time so source-tree checkouts that have not applied the meeting-processing
# model/storage migration can still boot the remaining API surface.
try:
    from .meeting_processing_routes import create_meeting_processing_router

    MEETING_PROCESSING_ROUTES_AVAILABLE = True
except ImportError:
    MEETING_PROCESSING_ROUTES_AVAILABLE = False
    create_meeting_processing_router = None

# Import task reminder worker
try:
    from ..services.task_notification_worker import TaskNotificationWorker

    TASK_NOTIFICATION_WORKER_AVAILABLE = True
except ImportError:
    TASK_NOTIFICATION_WORKER_AVAILABLE = False
    TaskNotificationWorker = None

# The Knowledge Capture worker is optional during rolling deployment.  The
# route surface remains importable, but composition must not make legacy
# startup depend on the new candidate/research stack.
try:
    from ..services.knowledge_capture_worker import KnowledgeCaptureWorker

    KNOWLEDGE_CAPTURE_WORKER_AVAILABLE = True
except ImportError:
    KNOWLEDGE_CAPTURE_WORKER_AVAILABLE = False
    KnowledgeCaptureWorker = None


# Import persistent Apps routes
try:
    from .apps_routes import create_apps_router

    APPS_ROUTES_AVAILABLE = True
except ImportError:
    APPS_ROUTES_AVAILABLE = False
    create_apps_router = None

# Import ECC feature routes
try:
    from .ecc_routes import create_ecc_router

    ECC_ROUTES_AVAILABLE = True
except ImportError:
    ECC_ROUTES_AVAILABLE = False
    create_ecc_router = None

# edition:personal begin media
# ComfyUI can target arbitrary local HTTP endpoints and is disabled by the
# Enterprise product boundary.  Do not register its management API in a
# source-tree Enterprise build; publisher exclusions remain defense in depth.
COMFYUI_ROUTES_AVAILABLE = False
create_comfyui_router = None
if not Features.is_enterprise():
    try:
        from .comfyui_routes import create_comfyui_router

        COMFYUI_ROUTES_AVAILABLE = True
    except ImportError:
        create_comfyui_router = None
# edition:personal end media

# Logging is configured by the application entry point (``main.py``).  Avoid
# mutating the process-wide root handlers at import time: server_shared is
# imported by many routes before startup logging has selected its independent
# console/file thresholds.
logger = logging.getLogger(__name__)

# Suppress noisy websockets library errors for expected disconnections
logging.getLogger("websockets.legacy.protocol").setLevel(logging.WARNING)
