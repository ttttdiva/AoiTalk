#!/usr/bin/env python3
"""
Application operations and lifecycle for the AoiTalk Axum server

WebChatServer 本体（合成クラス）。実際の振る舞いは server_parts/ 配下の Mixin へ委譲し、
このファイルには __init__・ライフサイクル・ルート登録オーケストレーションのみを残す。
モジュールレベルの import / 可用性フラグ / logger は server_shared に集約している。
"""

import asyncio
import ipaddress
import inspect
import os
import re
from typing import Mapping
from uuid import UUID
from urllib.parse import urlsplit

from .server_shared import *  # noqa: F401,F403
from .. import feature_modules
from ..features import Features
from ..persona_slot import current as persona
from ..runtime import AsyncResourceScope
from src.utils.startup_timing import get_startup_timer
from .server_parts import (
    AuthMixin,
    ChatMessageMixin,
    ConversationMixin,
    MessagingMixin,
)

# edition:personal begin mobile
from .server_parts import MobileCommandsMixin

# edition:personal end mobile

_startup_timer = get_startup_timer()
_STARTED = datetime.utcnow()  # What ran before this belongs to an earlier process.


def _task_notification_broadcaster(manager):
    """Keep in-app notification WebSocket events scoped to their recipient."""

    async def broadcast(message):
        data = message.get("data") if isinstance(message, Mapping) else None
        user_id = data.get("user_id") if isinstance(data, Mapping) else None
        if isinstance(message, Mapping) and message.get("type") == "notification_created":
            try:
                recipient = str(UUID(user_id)) if isinstance(user_id, str) else None
            except (TypeError, ValueError, AttributeError):
                recipient = None
            if recipient is None:
                return
            await manager.broadcast(message, user_id=recipient)
            return
        await manager.broadcast(message)

    return broadcast


_CORS_DOMAIN_LABEL_RE = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$",
    re.IGNORECASE,
)


def _normalize_cors_origin(value: Any) -> str | None:
    """Return a canonical credential-safe HTTP(S) origin or reject it."""
    text = str(value or "").strip()
    if not text or text == "*" or any(character.isspace() for character in text):
        return None
    if any(ord(character) < 32 or ord(character) == 127 for character in text):
        return None

    try:
        parsed = urlsplit(text)
        port = parsed.port
    except ValueError:
        return None

    scheme = parsed.scheme.casefold()
    hostname = parsed.hostname
    if (
        scheme not in {"http", "https"}
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
        or parsed.netloc.endswith(":")
    ):
        return None

    try:
        normalized_host = hostname.encode("idna").decode("ascii").casefold()
    except UnicodeError:
        return None
    if (
        not normalized_host
        or normalized_host.startswith(".")
        or normalized_host.endswith(".")
    ):
        return None

    is_ipv6 = ":" in normalized_host
    try:
        address = ipaddress.ip_address(normalized_host)
    except ValueError:
        if is_ipv6 or all(
            character.isdigit() or character == "." for character in normalized_host
        ):
            return None
        labels = normalized_host.split(".")
        if len(normalized_host) > 253 or not all(
            _CORS_DOMAIN_LABEL_RE.fullmatch(label) for label in labels
        ):
            return None
    else:
        normalized_host = address.compressed
        is_ipv6 = address.version == 6

    authority = f"[{normalized_host}]" if is_ipv6 else normalized_host
    if port is not None:
        authority = f"{authority}:{port}"
    return f"{scheme}://{authority}"


# edition:personal begin personal-ai
def _register_remote_llm_consumer_routes(server: "WebChatServer") -> None:
    """Register consumer routes with the current deployment's ticket verifier."""
    from types import SimpleNamespace

    from ..services.remote_consumer_auth import RemoteConsumerAuth
    from ..services.remote_llm_consumers import RemoteLLMConsumers, normal_bot_service_factory
    muse_binding_resolver = None
    from ..services.remote_llm_consumers import resolve_canonical_muse_binding
    muse_binding_resolver = resolve_canonical_muse_binding
    from .routes.remote_llm_consumer_routes import create_remote_llm_consumer_router

    async def get_user(user_id):
        manager = server._db_manager
        if manager is None or not USER_REPOSITORY_AVAILABLE:
            raise RuntimeError("user_repository_unavailable")
        session = await manager.get_session()
        try:
            user = await UserRepository.get_by_id(session, user_id)
            if user is None:
                return None
            return SimpleNamespace(
                is_active=user.is_active,
                is_password_reset_required=user.is_password_reset_required,
                session_version=user.session_version,
                role=user.role,
            )
        finally:
            await session.close()

    server.app.include_router(create_remote_llm_consumer_router(
        get_current_user=server._get_user_info_from_request,
        ticket_auth=RemoteConsumerAuth(
            get_user=get_user,
            get_secret=lambda: os.getenv("NEXTAUTH_SECRET"),
            get_registry=lambda: os.getenv("AOITALK_AUTH_HANDOFF_CLIENTS"),
            get_issuer=lambda: os.getenv("AOITALK_AUTH_HANDOFF_ISSUER"),
        ),
        service=RemoteLLMConsumers(
            get_config=server._load_project_overview_config_snapshot,
            muse_binding=None,
            muse_binding_resolver=muse_binding_resolver,
            muse_service_factory=lambda _config: server._cli_development_session_service,
            bot_service_factory=normal_bot_service_factory,
        ),
    ))
# edition:personal end personal-ai


def _register_verification_provenance_middleware(
    app: Application,
    server: "WebChatServer",
) -> None:
    """Install the production verification provenance request boundary."""
    from ..services.verification_provenance import (
        VerificationProvenanceError,
        VerificationProvenanceService,
    )
    from ..verification.context import (
        context_from_run,
        reset_current_verification_context,
        set_current_verification_context,
        verify_verification_headers,
    )

    @app.middleware("http")
    async def _verification_provenance_middleware(request: Request, call_next):
        try:
            context = verify_verification_headers(request.headers)
        except (TypeError, ValueError):
            return JSONResponse(
                {
                    "detail": "Invalid verification provenance headers",
                    "code": "verification_headers_invalid",
                },
                status_code=400,
            )
        if context is None:
            return await call_next(request)

        manager = server._db_manager
        if manager is None or not callable(getattr(manager, "get_session", None)):
            return JSONResponse(
                {
                    "detail": "Verification provenance is unavailable",
                    "code": "verification_unavailable",
                },
                status_code=503,
            )

        session = None
        token = None
        try:
            session = await manager.get_session()
            run = await VerificationProvenanceService().start_run(
                session,
                run_id=context.run_id,
                source=context.source,
                harness=context.harness,
                commit=True,
            )
            # A completed run cannot be reused to create new domain rows.
            # Cleanup/preview retries are read/maintenance operations and
            # are allowed through without rebinding a write context.
            if run.status != "running":
                path = request.url.path.rstrip("/")
                if path != "/api/admin/verification-data" and not path.startswith(
                    "/api/admin/verification-data/"
                ):
                    return JSONResponse(
                        {
                            "detail": "Verification run is no longer active",
                            "code": "verification_run_closed",
                        },
                        status_code=409,
                    )
                return await call_next(request)

            # Bind the durable row's canonical attribution/timestamp,
            # rather than reusing mutable header text for entity markers.
            token = set_current_verification_context(context_from_run(run))
            return await call_next(request)
        except VerificationProvenanceError:
            if session is not None and callable(getattr(session, "rollback", None)):
                await session.rollback()
            return JSONResponse(
                {
                    "detail": "Verification provenance is unavailable",
                    "code": "verification_unavailable",
                },
                status_code=503,
            )
        except Exception:
            if session is not None and callable(getattr(session, "rollback", None)):
                await session.rollback()
            logger.exception("Failed to establish verification provenance context")
            return JSONResponse(
                {
                    "detail": "Verification provenance is unavailable",
                    "code": "verification_unavailable",
                },
                status_code=503,
            )
        finally:
            if token is not None:
                reset_current_verification_context(token)
            if session is not None and callable(getattr(session, "close", None)):
                await session.close()


class WebChatServer(
    AuthMixin,
    ChatMessageMixin,
    ConversationMixin,
    MessagingMixin,
    # edition:personal begin mobile
    MobileCommandsMixin,
    # edition:personal end mobile
):
    """Own domain services independently of the HTTP transport."""

    def __init__(self, config, character_name: str):
        self.config = config
        self.character_name = character_name
        self._static_mounts_registered = False

        # Store reference to self for lifespan to use (set before app creation)
        self._db_manager_for_lifespan = None

        # Project Steward worker reference
        self._project_steward_worker = None
        self._project_steward_dispatcher = None
        self._schedules: Dict[str, Any] = {}
        self._cli_development_session_service = None
        self._task_notification_worker = None
        try:
            from ..project_steward_runtime.runner import ProjectStewardWorker
            from ..project_steward_runtime.models import StewardSchedule

            steward_config = config.get("project_steward_schedule", {}) if hasattr(config, "get") else {}
            if steward_config.get("enabled", True):
                self._project_steward_worker = ProjectStewardWorker(
                    schedule=StewardSchedule(interval_minutes=max(1, int(steward_config.get("interval_minutes", 60))))
                )
        except Exception:
            logger.exception("Project Steward worker initialization failed")
        # application lifespan owns the resources started by the hook queues
        # below.  Keep the legacy lists as the registration surface used by
        # route modules, while retaining enough metadata to roll back only
        # hooks whose corresponding startup completed successfully.
        self._lifespan_scope: AsyncResourceScope | None = None
        # Alias retained for lifecycle introspection and consistency with
        # other resource-owning services.
        self._resource_scope: AsyncResourceScope | None = None
        self._lifespan_run_count = 0
        self._lifespan_shutdown_complete = False
        self._lifespan_startup_failed = False
        self._lifespan_dispatch_started = False
        self._lifespan_project_steward_started = False
        self._lifespan_notification_worker_started = False
        self._lifespan_startup_tasks: dict[asyncio.Task[Any], tuple[Any, Any | None]] = {}
        self._lifespan_scheduled_shutdown_ids: set[int] = set()
        self._lifespan_started_shutdown_ids: set[int] = set()
        self._lifecycle_startup_shutdown_pairs: dict[int, Any] = {}
        self._startup_background_tasks: list[Any] = []
        self._shutdown_background_tasks: list[Any] = []
        self._content_retention_worker = None
        try:
            from ..services.content_retention_worker import ContentRetentionWorker

            self._content_retention_worker = ContentRetentionWorker()
            self._register_lifecycle_pair(
                self._content_retention_worker.start,
                self._content_retention_worker.stop,
            )
        except Exception as exc:
            # Retention housekeeping is intentionally optional during a
            # rolling deploy where the Python task purge helper may not yet be
            # importable.  File operations themselves remain fail-closed.
            logger.warning("コンテンツ保持期間ワーカーを登録できませんでした: %s", exc)
        self._mage_vl_preload_factory: Any = None
        self._mage_vl_preload_task: asyncio.Task[Any] | None = None
        self._register_mage_vl_lifecycle()
        self._register_gpu_admission_lifecycle()
        self._register_embedding_resident_lifecycle()
        self._register_docs_index_lifecycle()
        self._register_media_index_lifecycle()
        self._register_files_index_lifecycle()
        self._conversation_dispatch_tasks: set[Any] = set()
        self._conversation_dispatch_recovery_task: Any | None = None
        self._conversation_dispatch_shutting_down = False
        self._conversation_generation_tasks: Dict[str, Set[Any]] = {}
        self._background_worker_session_ids: set[str] = set()
        self._conversation_generation_status: Dict[str, Dict[str, Any]] = {}
        self._conversation_steering_queues: Dict[str, List[str]] = {}
        self._conversation_late_finalize_tasks: set[asyncio.Task[Any]] = set()

        # Create lifespan context manager
        @asynccontextmanager
        async def lifespan(app: Application):
            """Lifespan event handler for startup/shutdown"""
            scope = AsyncResourceScope("web-chat-server")
            self._lifespan_scope = scope
            self._resource_scope = scope
            self._lifespan_shutdown_complete = False
            self._lifespan_startup_failed = False
            self._lifespan_dispatch_started = False
            self._lifespan_project_steward_started = False
            self._lifespan_notification_worker_started = False
            if self._lifespan_run_count and not self._startup_background_tasks:
                templates = getattr(
                    self,
                    "_startup_background_task_templates",
                    (),
                )
                self._startup_background_tasks.extend(templates)
            if self._lifespan_run_count and not self._shutdown_background_tasks:
                templates = getattr(
                    self,
                    "_shutdown_background_task_templates",
                    (),
                )
                self._shutdown_background_tasks.extend(templates)
            self._lifespan_startup_tasks.clear()
            self._lifespan_scheduled_shutdown_ids.clear()
            self._lifespan_started_shutdown_ids.clear()

            # A test/runtime may reuse the same app for another
            # lifespan after a clean shutdown.  Re-register the retained
            # callback owner before startup; the switch manager itself
            # de-duplicates an already-active callback.
            manager = getattr(self, "_character_switch_manager", None)
            callback = getattr(
                self,
                "_character_switch_callback",
                getattr(self, "_on_character_switch", None),
            )
            register = getattr(manager, "register_callback", None)
            if callable(register) and callback is not None:
                try:
                    register(callback)
                except Exception as exc:
                    logger.warning("Character switch callback re-registration failed: %s", exc)

            # Keep shutdown order explicit.  The dispatch service may still
            # need the notification/Project Steward infrastructure while it drains,
            # so a generic AsyncExitStack LIFO order would be unsafe here.
            try:
                from ..services.web_push import ensure_web_push_vapid_keys

                ensure_web_push_vapid_keys()
            except Exception as exc:
                logger.warning("Failed to initialize Web Push VAPID keys: %s", exc)
            scope.add_async_cleanup(self._shutdown_lifespan_resources)
            from ..services.torchcast_decision_runtime import torchcast_runtime
            scope.add_async_cleanup(torchcast_runtime.stop)
            shared_access = getattr(self, "_shared_torchcast_access", None)
            if shared_access is not None:
                scope.add_async_cleanup(shared_access.close)
            decision_gateway = getattr(self, "_decision_gateway", None)
            if decision_gateway is not None:
                from .routes.decision_gateway_routes import publish_decision_gateway
                # Only a really starting server publishes its endpoint and client keys.
                await asyncio.to_thread(publish_decision_gateway, decision_gateway)
            # The callback is registered during server construction, before
            # this lifespan exists.  Release it through the scope so startup
            # rollback cannot leave a process-global switch manager
            # retaining this server instance.
            scope.add_cleanup(self._release_character_switch_callback)
            async def _stop_provider_detection() -> None:
                from ..jobs.team_detection import stop_provider_detection
                await asyncio.to_thread(stop_provider_detection, self.config)
            scope.add_async_cleanup(_stop_provider_detection)
            if self.shared_resources is not None:
                from ..rag.embedding import configure_embedding_resource_runtime, clear_embedding_resource_runtime
                configure_embedding_resource_runtime(self.shared_resources)
                scope.add_cleanup(lambda: clear_embedding_resource_runtime(self.shared_resources))
            startup_succeeded = False
            try:
                # Startup order intentionally mirrors the historical
                # composition root.
                if self._shared_resource_discovery is not None:
                    scope.add_async_cleanup(self._shared_resource_discovery.stop)
                    from ..services.shared_resources.ticket_link import configure_generation_runtime, end_left_over_generations
                    try:
                        await end_left_over_generations(self._shared_resource_discovery.runtime)
                    except Exception:
                        logger.warning("The last server's local model requests could not be ended", exc_info=True)
                    await self._shared_resource_discovery.start()
                    configure_generation_runtime(self._shared_resource_discovery.runtime, asyncio.get_running_loop())
                    scope.add_cleanup(lambda: configure_generation_runtime(None, None))
                with _startup_timer.phase("startup.web.lifespan.on_startup"):
                    await self._on_startup()
                # edition:personal begin free-team
                # The board registers its day with the runtime built by _on_startup.
                self._start_work_chats(scope)
                # edition:personal end free-team
                # A real registry must be used when available: a temporary
                # registry without its session factory would misdetect providers.
                # The worker never holds up startup or the event loop.
                from ..jobs.team_detection import detect_providers, register_quota_refresh
                register_quota_refresh(self.config, getattr(self, "_db_manager", None), asyncio.get_running_loop())
                detect_providers(self.config, getattr(self._kanban(), "executors", None), force=True)
                with _startup_timer.phase("startup.web.lifespan.dispatch_recovery"):
                    # Treat a dispatch start attempt as owned before awaiting
                    # it: implementations may allocate resources and then
                    # raise, and their idempotent stop path must still run on
                    # startup rollback.
                    self._lifespan_dispatch_started = True
                    await self._start_conversation_dispatch_recovery()
                # Start Project Steward worker
                if self._project_steward_worker:
                    try:
                        self._lifespan_project_steward_started = True
                        with _startup_timer.phase("startup.web.lifespan.project_steward_start"):
                            await self._project_steward_worker.start()
                        logger.info("Project Steward worker started")
                    except Exception as e:
                        logger.error(f"Project Steward worker start failed: {e}")
                runtime = getattr(self, "_automation_runtime", None)
                if runtime is not None:
                    await runtime.start()
                elif self._memory_maintenance_worker is not None:
                    await self._memory_maintenance_worker.start()
                if self._task_notification_worker:
                    try:
                        self._lifespan_notification_worker_started = True
                        with _startup_timer.phase("startup.web.lifespan.notification_worker_start"):
                            await self._task_notification_worker.start()
                    except Exception as e:
                        logger.error(f"Task notification worker start failed: {e}")
                if self._db_manager is not None:
                    from ..services.docs_album_import import DocsAlbumImporter

                    album_importer = DocsAlbumImporter(
                        self._db_manager.get_session,
                        self._resolve_workspace_root(),
                        vision_config=self.config,
                    )
                    album_task = scope.spawn(album_importer.run(), name="docs-album-import")
                    scope.add_async_cleanup(album_importer.stop, album_task)
                voice = getattr(self, "_mobile_voice_service", None)
                if Features.tts_output() and hasattr(voice, "prepare"):
                    scope.spawn(voice.prepare(), name="character-voice-libraries")
                startup_succeeded = True
                yield
            except BaseException:
                # ``scope.aclose`` below cancels/awaits every startup task and
                # invokes the explicit resource cleanup callback.  Marking the
                # phase as failed lets that callback skip hooks whose start
                # coroutine never completed.
                self._lifespan_startup_failed = not startup_succeeded
                raise
            finally:
                try:
                    await scope.aclose()
                finally:
                    if self._lifespan_scope is scope:
                        self._lifespan_scope = None
                    if self._resource_scope is scope:
                        self._resource_scope = None
                    self._lifespan_run_count += 1

        self.app = Application(title="AoiTalk Web Interface", lifespan=lifespan, native_workspace=True)

        from .http_errors import register_http_error_handlers

        register_http_error_handlers(self.app)

        # Debug logging
        logger.info(f"WebChatServer initialized with character: {character_name}")
        logger.info(f"Config type: {type(config)}")
        if hasattr(config, "config"):
            logger.info(f"Config has 'config' attribute")

        # 担当の切り替え通知の登録
        self._register_character_switch_callback()
        if not getattr(self, "_character_switch_manager", None):
            try:
                # Compatibility fallback for older mixins that do not retain
                # their callback owner themselves.
                self._character_switch_manager = persona().switch_manager()
            except Exception:
                self._character_switch_manager = None

        # Add CORS middleware
        # allow_credentials=True と allow_origins=["*"] の併用は CORS 仕様上無効なため、
        # 許可オリジンを明示する（AOITALK_CORS_ORIGINS 環境変数で上書き可能）
        self.app.add_middleware(
            CORSMiddleware,
            allow_origins=self._build_cors_origins(),
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )
        # 低帯域環境向け: JSON/text 応答の gzip 圧縮を有効化する。
        # Range / 206・media・添付ファイルは部分配信のバイト位置を守るため除外する。
        from .safe_gzip import SafeGZipMiddleware

        self.app.add_middleware(SafeGZipMiddleware, minimum_size=1024)
        # ``UploadFile`` is parsed before endpoint dependencies, so route code
        # cannot stop an unauthenticated oversized multipart body from being
        # spooled.  Keep this as the outermost user middleware and enforce the
        # complete request size at the ASGI receive boundary.
        from .request_body_limits import MultipartBodyLimitMiddleware

        self.app.add_middleware(MultipartBodyLimitMiddleware)
        self._register_static_mounts()

        # Database manager for login logging (must be before auth settings)
        self._db_manager = None
        if get_database_manager is not None:
            try:
                self._db_manager = get_database_manager()
            except Exception as e:
                logger.warning(
                    f"Failed to initialize database manager for login logging: {e}"
                )

        self.shared_resources = None
        self._shared_resource_discovery = None
        if self._db_manager is not None:
            try:
                self.get_shared_resource_runtime()
            except Exception:
                logger.exception("Shared resource initialization failed")

        # Verification requests carry a server-signed run identity.  Establish
        # the durable run before dispatching the endpoint and bind the context
        # for the lifetime of the request so every Project/Task/User writer can
        # attach provenance in the same transaction.  A partial or forged
        # header set is rejected here; ordinary requests remain completely
        # unaffected.  The middleware deliberately does not trust request
        # bodies or query parameters for provenance.
        _register_verification_provenance_middleware(self.app, self)

        # Auth settings (depends on _db_manager for DB auth)
        (
            self.auth_enabled,
            self.auth_user,
            self.auth_pass,
            self.auth_secret,
            self.session_ttl_seconds,
        ) = self._load_auth_settings()
        if self.auth_enabled is not True and self.auth_enabled is not False:
            raise RuntimeError(
                "WebUI authentication state must be explicitly enabled or disabled"
            )
        # FastAPI and Next.js use different session formats. Keep their cookie
        # names separate so logging in through one surface does not overwrite
        # the other's session.
        self.cookie_name = os.getenv(
            "AOITALK_FASTAPI_SESSION_COOKIE", "aoitalk_fastapi_session"
        )
        self.next_cookie_name = (
            os.getenv("AOITALK_SESSION_COOKIE_NAME", "aoitalk_session").strip()
            or "aoitalk_session"
        )
        # Keep the old FastAPI fallback aligned with the configured Next.js
        # cookie.  In particular, the disposable QA frontend must not accept
        # the production aoitalk_session cookie shared by the same browser.
        self.legacy_cookie_name = self.next_cookie_name

        # Connection manager
        self.manager = ConnectionManager()
        self.manager.set_authorization_checker(self._websocket_connection_allowed)
        self.manager.set_admin_role_checker(self._websocket_is_admin_user)

        # Install the durable Project Steward execution callback before lifespan start.
        self._configure_project_steward()

        # Register BGM change callback
        if set_bgm_callback:

            async def _bgm_broadcast(bgm_id: str, volume: float):
                await self.manager.broadcast(
                    {
                        "type": "bgm_change",
                        "data": {
                            "bgm_id": bgm_id,
                            "volume": volume,
                            "timestamp": datetime.now().strftime("%H:%M:%S"),
                        },
                    }
                )

            set_bgm_callback(_bgm_broadcast)
            logger.info("WebChatServer: BGM切り替えコールバックを登録しました")

        if TASK_NOTIFICATION_WORKER_AVAILABLE and self._db_manager is not None:
            self._task_notification_worker = TaskNotificationWorker(
                self._db_manager,
                broadcaster=_task_notification_broadcaster(self.manager),
                poll_interval_seconds=self._extract_task_notification_poll_interval(),
                config=self.config,
            )

        # Callbacks
        self.on_user_input = None
        self.on_clear_chat = None  # Callback for clear chat events
        self.on_llm_client_change = None
        self.on_session_llm_route_change = None
        self.main_event_loop = None

        # Voice status
        self.voice_recognition_ready = False
        self.current_rms = 0.0
        self.is_recording = False

        # Duplicate prevention for voice messages
        self._last_user_message = ""
        self._last_user_message_time = 0
        self._duplicate_threshold = 2.0  # seconds

        # Mobile UI settings
        # edition:personal begin mobile
        self.mobile_ui_config = self._extract_mobile_ui_config()
        # edition:personal end mobile

        # Login session tracking for calculating session duration
        self._login_sessions: Dict[str, datetime] = {}  # username -> login time

        # Crawler status cache for Push API
        self._crawler_status_cache: Dict[str, Dict[str, Any]] = {}

        # Initialize external LLM permission manager
        self._external_llm_permission_manager = None
        self._permission_broadcast_loop = None
        if EXTERNAL_LLM_PERMISSION_AVAILABLE:
            self._init_external_llm_permission_manager()
        self._human_interaction_manager = None
        self._init_human_interaction_manager()

        # LLM client reference (will be set by terminal/voice mode)
        self._llm_client = None
        self._current_llm_mode = "fast"  # 'fast' or 'thinking'
        self._ollama_model_manager = OllamaModelManager(config)
        from ..services.local_llm_runtime_manager import ManagedLocalRuntimeManager

        self._local_llm_runtime_manager = ManagedLocalRuntimeManager(config)

        self._project_overview_worker = None
        self._register_project_overview_lifecycle()

        self._native_chat_recovery_worker = None
        self._register_native_chat_recovery_lifecycle()

        self._knowledge_capture_worker = None
        self._register_knowledge_capture_lifecycle()

        self._memory_maintenance_worker = None
        self._register_memory_maintenance_lifecycle()

        # Setup routes
        self._setup_routes()

        # Register project routes if available
        if PROJECT_ROUTES_AVAILABLE and create_project_router:
            self._register_project_routes()

        # Register the Project Overview API independently from the base
        # Project CRUD router.
        if PROJECT_OVERVIEW_ROUTES_AVAILABLE and create_project_overview_router:
            self._register_project_overview_routes()

        if PROJECT_BOARD_ROUTES_AVAILABLE and create_project_board_router:
            self._register_project_board_routes()

        # Register Project-scoped Docs candidate review routes immediately
        # after the base Project routes.  These endpoints intentionally do
        # not use the generic memory candidate decision API.
        if (
            PROJECT_DOCS_CANDIDATE_ROUTES_AVAILABLE
            and create_project_docs_candidate_router
        ):
            self._register_project_docs_candidate_routes()

        # Register Resolution Knowledge Capture independently from the legacy
        # Docs candidate queue.  Its optional import boundary keeps startup
        # available during a rolling deployment where the new domain services
        # are not present yet.
        if KNOWLEDGE_CAPTURE_ROUTES_AVAILABLE and create_knowledge_capture_router:
            self._register_knowledge_capture_routes()

        # Register the authenticated Engagement Operations kernel after the
        # project-scoped routes so its service can enforce the same ACL model.
        if OPERATIONS_ROUTES_AVAILABLE and create_operations_router:
            self._register_operations_routes()

        # 個人版だけの API。
        feature_modules.register_api(self)

        # Register Knowledge Workspace routes if available
        if KNOWLEDGE_ROUTES_AVAILABLE and create_knowledge_router:
            self._register_knowledge_routes()

        # Register Deep Research routes if available
        if DEEP_RESEARCH_ROUTES_AVAILABLE and create_deep_research_router:
            self._register_deep_research_routes()

        # Register conversation routes if available
        if CONVERSATION_ROUTES_AVAILABLE and create_conversation_router:
            self._register_conversation_routes()

        # External DOTS dialogue remains absent unless explicitly enabled.

        self._register_chat_intent_routes()

        # Register group chat routes if available
        if GROUP_CHAT_ROUTES_AVAILABLE and create_group_chat_router:
            self._register_group_chat_routes()

        # Register skill routes if available
        if SKILL_ROUTES_AVAILABLE and create_skill_router:
            self._register_skill_routes()

        # Register task event routes if available
        if TASK_ROUTES_AVAILABLE and create_task_router:
            self._register_task_routes()

        # Register per-user Webex OAuth and read-only messaging routes.
        if WEBEX_ROUTES_AVAILABLE and create_webex_router:
            self._register_webex_routes()

        # edition:personal begin mobile
        # Register mobile sync routes after task routes; it reuses task service semantics.
        if (
            not Features.is_enterprise()
            and SYNC_ROUTES_AVAILABLE
            and create_sync_router
        ):
            self._register_sync_routes()
        # edition:personal end mobile

        # Register Docs REST routes (shares apply_docs_operation with sync push).
        if DOCS_ROUTES_AVAILABLE and create_docs_router:
            self._register_docs_routes()

        # Meeting-processing is an authenticated server-to-server backend.
        # Keep all runtime dependencies behind the composition root so the
        # route's readiness response reflects the actual durable worker rather
        # than a second, request-scoped implementation.  Constructors are
        # intentionally lazy: Whisper/torch/model weights are not imported or
        # loaded during server startup.
        self._meeting_processing_storage = None
        self._meeting_processing_whisper = None
        self._meeting_processing_local_llm = None
        self._meeting_processing_docs = None
        self._meeting_processing_worker = None
        if (
            MEETING_PROCESSING_ROUTES_AVAILABLE
            and create_meeting_processing_router
        ):
            try:
                from ..services.meeting_docs_service import MeetingDocsService
                from ..services.meeting_local_llm_service import MeetingLocalLlmService
                from ..services.meeting_processing_storage import MeetingAudioStorage
                from ..services.meeting_processing_worker import MeetingProcessingWorker
                from ..services.meeting_whisper_service import MeetingWhisperService

                meeting_workspace_root = self._resolve_workspace_root()
                self._meeting_processing_storage = MeetingAudioStorage(
                    meeting_workspace_root,
                    defer_staging_cleanup=True,
                )
                self._meeting_processing_whisper = MeetingWhisperService(self.config, shared_resource_runtime=self.get_shared_resource_runtime())
                self._meeting_processing_local_llm = MeetingLocalLlmService(self.config)
                self._meeting_processing_docs = MeetingDocsService(
                    workspace_root=meeting_workspace_root,
                    get_db_manager=lambda: self._db_manager,
                )
                self._meeting_processing_worker = MeetingProcessingWorker(
                    lambda: self._db_manager,
                    config=self.config,
                    workspace_root=meeting_workspace_root,
                    storage=self._meeting_processing_storage,
                    whisper=self._meeting_processing_whisper,
                    local_llm=self._meeting_processing_local_llm,
                    docs=self._meeting_processing_docs,
                )
                self._register_lifecycle_pair(
                    self._meeting_processing_worker.start,
                    self._meeting_processing_worker.stop,
                )
            except Exception as exc:
                # Keep the API surface available while failing closed on
                # /ready and /jobs when an optional runtime dependency cannot
                # be constructed in this process.
                logger.warning(
                    "Meeting-processing worker registration skipped: %s", exc,
                    exc_info=True,
                )

            self.app.include_router(
                create_meeting_processing_router(
                    db_manager=self._db_manager,
                    resolve_long_lived_token=(
                        self._get_user_info_from_long_lived_token
                    ),
                    readiness_provider=(
                        self._meeting_processing_worker.readiness_snapshot
                        if self._meeting_processing_worker is not None
                        else None
                    ),
                    storage=self._meeting_processing_storage,
                )
            )



        self._register_cli_development_session_routes()

        if APPS_ROUTES_AVAILABLE and create_apps_router:
            self._register_apps_routes()

        # Register ECC feature routes if available
        if ECC_ROUTES_AVAILABLE and create_ecc_router:
            self._register_ecc_routes()

        # edition:personal begin media
        # Register comfyui routes if available
        if COMFYUI_ROUTES_AVAILABLE and create_comfyui_router:
            self._register_comfyui_routes()
        # edition:personal end media
        self._register_generated_media_routes()
        self._register_generated_images_route()

        # Keep immutable registration templates so a test/runtime that reuses
        # the same application for another lifespan can start and stop the
        # same owned workers again.  The queues remain the canonical entries;
        # per-lifespan scope state tracks which hooks were scheduled.
        self._startup_background_task_templates = list(
            self._startup_background_tasks
        )
        self._shutdown_background_task_templates = list(
            self._shutdown_background_tasks
        )

    def _register_lifecycle_pair(self, startup: Any, shutdown: Any) -> None:
        """Register a startup/shutdown pair while preserving legacy queues.

        Several route modules append directly to the public hook lists.  This
        helper is used for pairs owned by the composition root so rollback can
        identify the matching shutdown callback without changing those module
        interfaces.
        """

        startup_tasks = getattr(self, "_startup_background_tasks", None)
        if not isinstance(startup_tasks, list):
            startup_tasks = []
            self._startup_background_tasks = startup_tasks
        shutdown_tasks = getattr(self, "_shutdown_background_tasks", None)
        if not isinstance(shutdown_tasks, list):
            shutdown_tasks = []
            self._shutdown_background_tasks = shutdown_tasks
        startup_tasks.append(startup)
        shutdown_tasks.append(shutdown)
        pairs = getattr(self, "_lifecycle_startup_shutdown_pairs", None)
        if not isinstance(pairs, dict):
            pairs = {}
            self._lifecycle_startup_shutdown_pairs = pairs
        pairs[id(startup)] = shutdown

    def _release_character_switch_callback(self) -> None:
        """Unregister the server callback from the process-global manager."""

        manager = getattr(self, "_character_switch_manager", None)
        callback = getattr(
            self,
            "_character_switch_callback",
            getattr(self, "_on_character_switch", None),
        )
        if manager is None or callback is None:
            return
        unregister = getattr(manager, "unregister_callback", None)
        if not callable(unregister):
            return
        try:
            unregister(callback)
        except Exception as exc:
            logger.warning("Character switch callback cleanup failed: %s", exc)
        finally:
            self._character_switch_callback_registered = False

    def _lifecycle_shutdown_for_startup(self, startup: Any) -> Any | None:
        """Best-effort matching for hooks registered by route modules.

        Composition-root registrations use an explicit identity map.  For
        legacy route modules that still append to both lists independently,
        match bound methods by owner first, then the conventional
        ``start_*``/``stop_*`` names.  Unknown startup-only hooks remain
        task-owned and are cancelled by ``AsyncResourceScope``.
        """

        pairs = getattr(self, "_lifecycle_startup_shutdown_pairs", None)
        if isinstance(pairs, dict):
            shutdown = pairs.get(id(startup))
            if shutdown is not None:
                return shutdown

        shutdown_tasks = getattr(self, "_shutdown_background_tasks", None)
        if not isinstance(shutdown_tasks, list):
            return None
        owner = getattr(startup, "__self__", None)
        if owner is not None:
            for candidate in shutdown_tasks:
                if getattr(candidate, "__self__", None) is owner:
                    return candidate

        startup_name = str(getattr(startup, "__name__", "") or "")
        candidate_names: list[str] = []
        if startup_name.startswith("start_"):
            candidate_names.append(f"stop_{startup_name[6:]}")
        elif startup_name == "start":
            candidate_names.extend(("stop", "close", "shutdown", "cleanup"))
        for candidate in shutdown_tasks:
            if str(getattr(candidate, "__name__", "") or "") in candidate_names:
                return candidate
        return None

    def _spawn_lifespan_task(
        self,
        coro: Any,
        *,
        name: str,
        startup_factory: Any | None = None,
    ) -> asyncio.Task[Any]:
        """Spawn a task owned by the current lifespan scope.

        ``_on_startup`` is also called directly by a few integrations/tests;
        retain a safe fallback for that path while the application lifespan uses
        ``AsyncResourceScope`` for cancellation and exception retrieval.
        """

        scope = getattr(self, "_lifespan_scope", None)
        if isinstance(scope, AsyncResourceScope):
            task = scope.spawn(coro, name=name)
        else:
            try:
                task = asyncio.create_task(coro, name=name)
            except Exception:
                close = getattr(coro, "close", None)
                if callable(close):
                    close()
                raise

        if startup_factory is not None:
            stop_hook = self._lifecycle_shutdown_for_startup(startup_factory)
            startup_tasks = getattr(self, "_lifespan_startup_tasks", None)
            if not isinstance(startup_tasks, dict):
                startup_tasks = {}
                self._lifespan_startup_tasks = startup_tasks
            startup_tasks[task] = (startup_factory, stop_hook)
            if stop_hook is not None:
                scheduled_ids = getattr(
                    self,
                    "_lifespan_scheduled_shutdown_ids",
                    None,
                )
                if isinstance(scheduled_ids, set):
                    # A startup hook may partially acquire a resource before
                    # raising.  Mark the paired stop as eligible immediately
                    # so rollback does not depend on a successful task result.
                    scheduled_ids.add(id(stop_hook))

            def _startup_done(completed: asyncio.Task[Any]) -> None:
                metadata = startup_tasks.pop(completed, None)
                if metadata is None or completed.cancelled():
                    return
                try:
                    error = completed.exception()
                except BaseException:
                    return
                if error is not None:
                    logger.error(
                        "Lifespan startup task failed (%s): %s",
                        name,
                        error,
                    )
                    return
                shutdown = metadata[1]
                if shutdown is not None:
                    started_ids = getattr(
                        self,
                        "_lifespan_started_shutdown_ids",
                        None,
                    )
                    if isinstance(started_ids, set):
                        started_ids.add(id(shutdown))

            task.add_done_callback(_startup_done)
        return task

    def get_shared_resource_runtime(self, session_factory=None, config=None):
        """Return the one resource runtime owned by this server instance."""
        if self.shared_resources is None:
            if session_factory is None:
                if self._db_manager is None:
                    raise RuntimeError("shared resources require a database session factory")
                session_factory = self._db_manager.get_session
            from ..services.shared_resources.discovery import ResourceDiscovery
            self._shared_resource_discovery = ResourceDiscovery(
                session_factory, self.config if config is None else config)
            self.shared_resources = self._shared_resource_discovery.runtime
        return self.shared_resources

    async def _shutdown_lifespan_resources(self) -> None:
        """Release every server-owned lifespan resource in dependency order."""

        if getattr(self, "_lifespan_shutdown_complete", False):
            return
        self._lifespan_shutdown_complete = True
        rollback = bool(getattr(self, "_lifespan_startup_failed", False))

        async def timed_stop(name: str, operation: Any) -> None:
            started = asyncio.get_running_loop().time()
            logger.info("Lifespan shutdown started: %s", name)
            try:
                await operation
            finally:
                logger.info("Lifespan shutdown finished: %s elapsed=%.3fs",
                            name, asyncio.get_running_loop().time() - started)

        # Preserve the established order: dispatch first, then notification,
        # Project Steward, and finally the hook queue.  Each callback is isolated so
        # one failure never prevents the remaining resources from closing.
        if not rollback or getattr(self, "_lifespan_dispatch_started", False):
            try:
                await timed_stop("self._stop_conversation_dispatch_recovery", self._stop_conversation_dispatch_recovery())
            except BaseException as exc:
                logger.exception("Conversation dispatch shutdown failed: %s", exc)

        # The shared runtime owns all periodic producers; stop it before
        # draining the work coordinator.
        runtime = getattr(self, "_automation_runtime", None)
        if runtime is not None:
            try:
                await timed_stop("automation_runtime.stop", runtime.stop())
            except BaseException as exc:
                logger.error("Automation runtime stop failed: %s", exc)
            finally:
                self._automation_runtime = None
                self._schedules = {}
        elif getattr(self, "_memory_maintenance_worker", None) is not None:
            try:
                await self._memory_maintenance_worker.stop()
            except Exception:
                logger.exception("Memory maintenance stop failed")

        notification_worker = getattr(self, "_task_notification_worker", None)
        if notification_worker and (
            not rollback
            or getattr(self, "_lifespan_notification_worker_started", False)
        ):
            try:
                await timed_stop("notification_worker.stop", notification_worker.stop())
            except BaseException as exc:
                logger.error(f"Task notification worker stop failed: {exc}")

        steward_worker = getattr(self, "_project_steward_worker", None)
        if steward_worker and (
            not rollback or getattr(self, "_lifespan_project_steward_started", False)
        ):
            try:
                await timed_stop("project_steward_worker.stop", steward_worker.stop())
            except BaseException as exc:
                logger.error(f"Project Steward worker stop failed: {exc}")

        shutdown_queue = getattr(self, "_shutdown_background_tasks", None)
        # Keep the registration queues as the server's canonical startup
        # contract.  A WebChatServer/TestClient can be started more than once
        # during its lifetime; consuming the lists here would silently omit
        # resources on the second lifespan.  The per-lifespan scope and flags
        # still make each invocation idempotent.
        pending_shutdown_tasks = list(shutdown_queue or [])
        scheduled_ids = getattr(self, "_lifespan_scheduled_shutdown_ids", set())
        for shutdown in pending_shutdown_tasks:
            if rollback and id(shutdown) not in scheduled_ids:
                continue
            try:
                result = shutdown()
                if inspect.isawaitable(result):
                    await timed_stop(getattr(shutdown, "__qualname__", repr(shutdown)), result)
            except BaseException as exc:
                logger.exception("Shutdown task failed: %s", exc)

        from ..services.web_acquisition._connection_pool import close_idle_connections
        from ..services.web_acquisition.service import shutdown_firecrawl_managers

        try:
            close_idle_connections()
        except Exception as exc:
            logger.exception("Web acquisition HTTP shutdown failed: %s", exc)
        try:
            await shutdown_firecrawl_managers()
        except BaseException as exc:
            logger.exception("Firecrawl Local shutdown failed: %s", exc)

    def apply_embedding_resident(self, enabled: bool) -> None:
        """Apply the persisted setting and warm asynchronously when enabled."""
        from ..rag.embedding import peek_embedding_runtime

        runtime = peek_embedding_runtime()
        if runtime is not None:
            runtime.apply_resident(enabled)
        if enabled:
            self._spawn_lifespan_task(self._warm_embedding_resident(), name="embedding-resident")

    async def _warm_embedding_resident(self) -> None:
        try:
            if self.config.get("search.embedding_resident", False) is not True:
                return
            from ..rag.config import get_rag_config
            from ..rag.embedding import get_embedding

            config = await asyncio.to_thread(get_rag_config)
            if self.config.get("search.embedding_resident", False) is not True:
                return
            runtime = get_embedding(config.embedding)
            runtime.apply_resident(True)
            await runtime.initialize()
        except Exception:
            logger.warning("EmbeddingGemma 2 resident startup failed", exc_info=True)

    def _register_embedding_resident_lifecycle(self) -> None:
        async def start() -> None:
            if self.config.get("search.embedding_resident", False) is True:
                await self._warm_embedding_resident()

        async def stop() -> None:
            from ..rag.embedding import peek_embedding_runtime

            runtime = peek_embedding_runtime()
            if runtime is not None:
                runtime.apply_resident(False)
                await runtime.release()

        self._register_lifecycle_pair(start, stop)

    def _register_mage_vl_lifecycle(self) -> None:
        """Register lazy Mage-VL warmup and owned-process cleanup."""

        async def _preload_mage_vl() -> None:
            try:
                from ..services.mage_vl_service import get_mage_vl_service

                await get_mage_vl_service(self.config).preload_if_configured()
            except Exception as exc:
                # A missing optional SGLang install must not prevent AoiTalk
                # from serving text/image/audio conversations.
                logger.warning("Mage-VLの事前ロードに失敗しました: %s", exc)

        async def _shutdown_mage_vl() -> None:
            from ..services.mage_vl_service import shutdown_mage_vl_services

            preload_task = self._mage_vl_preload_task
            if preload_task is not None:
                if not preload_task.done():
                    preload_task.cancel()
                try:
                    await preload_task
                except asyncio.CancelledError:
                    pass
                except Exception as exc:
                    logger.warning("Mage-VL事前ロードの終了処理に失敗しました: %s", exc)
                finally:
                    if self._mage_vl_preload_task is preload_task:
                        self._mage_vl_preload_task = None
            await shutdown_mage_vl_services()

        self._mage_vl_preload_factory = _preload_mage_vl
        self._register_lifecycle_pair(_preload_mage_vl, _shutdown_mage_vl)

    def _build_gpu_lease_backend(self) -> Any:
        """The real trial backend (psutil, nvidia-smi and shared-broker ports), or None.

        Opt-in by ``AOITALK_GPU_TRIAL_PROFILE`` (see ``gpu_admission_factory``). None keeps
        cooperative admission a pass-through watchdog: no lease can be granted, so indexing is
        never paused, and ``_gpu_admission_unavailable_reason`` says why (never "ready").
        Installing a backend starts the coordinator in RECOVERY until surviving trial
        processes are reconciled.
        """
        from ..services.gpu_admission_factory import build_gpu_trial_runtime

        runtime, reason = build_gpu_trial_runtime(self.config)
        self._gpu_trial_runtime = runtime
        self._gpu_admission_unavailable_reason = reason
        return runtime.backend if runtime is not None else None

    def _register_gpu_admission_lifecycle(self) -> None:
        """Own the GPU admission watchdog; registered before any ticket holder starts."""
        from ..services.gpu_admission import MAX_LEASE_TTL_SECONDS, configure_gpu_admission
        from ..services.gpu_admission_driver import GpuAdmissionDriver

        backend = self._build_gpu_lease_backend()
        runtime = getattr(self, "_gpu_trial_runtime", None)
        max_lease_ttl_seconds = (
            runtime.max_lease_ttl_seconds
            if backend is not None and runtime is not None
            else MAX_LEASE_TTL_SECONDS
        )
        coordinator = configure_gpu_admission(
            recovering=backend is not None,
            max_ttl=max_lease_ttl_seconds,
        )
        driver = self._gpu_admission_driver = GpuAdmissionDriver(coordinator, backend)
        if runtime is None:
            self._gpu_trial_launcher = None
            self._register_lifecycle_pair(driver.start, driver.stop)
            return
        launcher = self._gpu_trial_launcher = runtime.launcher(driver)

        async def _start_gpu_admission() -> None:
            from ..services.shared_resources.gpu_trial import GpuTrialGate
            driver.shared_resource_gate = GpuTrialGate(self.get_shared_resource_runtime())
            await driver.start()

        async def _stop_gpu_admission() -> None:
            # Producers first (they only request cancels), then the watchdog, and the state store
            # last: it must still be there to persist whatever the stopping calls recorded, and its
            # shutdown waits for every write already queued.
            await launcher.aclose()
            await driver.stop()
            await runtime.backend.aclose()

        self._register_lifecycle_pair(_start_gpu_admission, _stop_gpu_admission)

    def _register_docs_index_lifecycle(self) -> None:
        """Pair the durable Docs index worker with this server lifespan."""
        from ..services.docs_index_worker import DocsIndexWorker
        from ..rag.docs_index import DocsIndexService
        from ..memory.database import get_db_session

        async def session_factory():
            manager = getattr(self, "_db_manager", None)
            return await manager.get_session() if manager is not None else await get_db_session()

        self._docs_index_worker = DocsIndexWorker(session_factory, index_factory=DocsIndexService)
        self._register_lifecycle_pair(self._docs_index_worker.start, self._docs_index_worker.stop)

    def _register_media_index_lifecycle(self) -> None:
        from ..services.media_index_worker import MediaIndexWorker
        from ..memory.database import get_db_session

        async def session_factory():
            manager = getattr(self, "_db_manager", None)
            return await manager.get_session() if manager is not None else await get_db_session()

        self._media_index_worker = MediaIndexWorker(session_factory)
        self._register_lifecycle_pair(self._media_index_worker.start, self._media_index_worker.stop)

    def _register_files_index_lifecycle(self) -> None:
        """Scan User/Project Files into the workspace_file media index inventory."""
        from ..services.workspace_file_index import WorkspaceFileIndexService
        from ..memory.database import get_db_session

        async def session_factory():
            manager = getattr(self, "_db_manager", None)
            return await manager.get_session() if manager is not None else await get_db_session()

        self._files_index_service = WorkspaceFileIndexService(
            session_factory, workspace_root=self._resolve_workspace_root())
        self._register_lifecycle_pair(self._files_index_service.start, self._files_index_service.stop)

    def _register_project_overview_lifecycle(self) -> None:
        """Register the durable Project Overview refresh worker."""

        if getattr(self, "_project_overview_worker", None) is not None:
            return
        if self._db_manager is None:
            logger.warning(
                "Project Overview worker registration skipped: database unavailable"
            )
            return

        try:
            from ..services.project_overview_worker import ProjectOverviewWorker

            self._project_overview_worker = ProjectOverviewWorker(
                config=self.config,
                db_manager=self._db_manager,
                config_loader=self._load_project_overview_config_snapshot,
            )
        except Exception as exc:
            logger.warning(
                "Project Overview worker registration skipped: %s",
                exc,
            )
            self._project_overview_worker = None
            return

        self._register_lifecycle_pair(
            self._project_overview_worker.start,
            self._project_overview_worker.stop,
        )

    def _register_native_chat_recovery_lifecycle(self) -> None:
        """Resume native agent-link rows while the API process is alive."""

        if self._db_manager is None:
            return
        # edition:personal begin personal-ai
        try:
            from ..services.grok_bot_chat_service import resolve_grok_bot_chat_settings

            native_grok = resolve_grok_bot_chat_settings(self.config)[0] is not None
        except Exception:
            native_grok = False
        try:
            from ..services.muse_chat_service import resolve_muse_chat_settings

            muse_chat = resolve_muse_chat_settings(self.config)[0] is not None
        except Exception:
            muse_chat = False
        if not native_grok and not muse_chat:
            return
        try:
            from ..services.muse_native_recovery_worker import (
                NativeChatRecoveryWorker,
            )

            worker = NativeChatRecoveryWorker(self.config)
            self._native_chat_recovery_worker = worker
            self._register_lifecycle_pair(worker.start, worker.stop)
        except Exception as exc:
            logger.warning(
                "Native Chat recovery worker registration skipped: exception_type=%s",
                type(exc).__name__,
            )
        # edition:personal end personal-ai

    def _register_knowledge_capture_lifecycle(self) -> None:
        """Register the optional Knowledge Capture worker.

        The worker owns only durable polling/claim/recovery orchestration;
        candidate research and Docs publication remain in their domain
        services.  Keep construction behind the availability and database
        gates so an older checkout still boots normally.
        """

        if not KNOWLEDGE_CAPTURE_WORKER_AVAILABLE or self._db_manager is None:
            if KNOWLEDGE_CAPTURE_WORKER_AVAILABLE:
                logger.warning(
                    "Knowledge Capture worker registration skipped: database unavailable"
                )
            return

        try:
            self._knowledge_capture_worker = KnowledgeCaptureWorker(
                self._db_manager,
                config=self.config,
            )
        except TypeError:
            # Preserve compatibility with a rolling-deploy worker that uses a
            # keyword-only db_manager constructor.
            try:
                self._knowledge_capture_worker = KnowledgeCaptureWorker(
                    db_manager=self._db_manager,
                    config=self.config,
                )
            except Exception as exc:
                logger.warning(
                    "Knowledge Capture worker registration skipped: %s",
                    exc,
                )
                self._knowledge_capture_worker = None
                return
        except Exception as exc:
            logger.warning(
                "Knowledge Capture worker registration skipped: %s",
                exc,
            )
            self._knowledge_capture_worker = None
            return

        start = getattr(self._knowledge_capture_worker, "start", None)
        stop = getattr(self._knowledge_capture_worker, "stop", None)
        if not callable(start) or not callable(stop):
            logger.warning(
                "Knowledge Capture worker registration skipped: start/stop unavailable"
            )
            self._knowledge_capture_worker = None
            return
        self._register_lifecycle_pair(start, stop)
        logger.info("Knowledge Capture worker registered")

    async def _load_project_overview_config_snapshot(self) -> Any:
        """Load DB-backed Project Automation settings for one worker claim."""

        from ..app_config_store import (
            AppConfigSnapshotUnavailable,
            load_app_config_snapshot_sync,
        )

        try:
            return await asyncio.to_thread(
                load_app_config_snapshot_sync,
                bootstrap_config=self.config,
            )
        except AppConfigSnapshotUnavailable:
            logger.warning(
                "Project Overview config snapshot unavailable: exception_type=%s",
                AppConfigSnapshotUnavailable.__name__,
            )
            raise
        except Exception as exc:
            # A worker must never route a Project Overview request through a
            # stale startup Config after the DB-backed snapshot fails.  Keep
            # the public signal stable and secret-free while retaining the
            # exception type in server logs only.
            logger.warning(
                "Project Overview config snapshot unavailable: exception_type=%s",
                type(exc).__name__,
            )
            raise AppConfigSnapshotUnavailable() from exc

    def _register_memory_maintenance_lifecycle(self) -> None:
        """Share one maintenance worker between the API and scheduler."""
        from ..app_config_store import load_app_config_snapshot_sync
        from ..memory.database import get_database_manager
        from ..services.memory_maintenance_service import MemoryMaintenanceService
        from ..services.scoped_memory_service import ScopedMemoryService

        async def get_config():
            return await asyncio.to_thread(
                load_app_config_snapshot_sync, bootstrap_config=self.config
            )

        self._memory_maintenance_worker = MemoryMaintenanceService(
            get_database_manager(), ScopedMemoryService(), get_config
        )

    # edition:personal begin free-team
    def _start_work_chats(self, scope: AsyncResourceScope) -> None:
        if not Features.autonomous_agent_runtime():
            return
        from ..services.aoidots_desk import close_kanban, start_hosts

        scope.add_async_cleanup(close_kanban)
        scope.spawn(start_hosts(self), name="aoidots-start")

    def _register_work_chat_routes(self) -> None:
        if not Features.autonomous_agent_runtime():
            return
        from .routes.chat_work_routes import register_chat_work_routes
        from .routes.kanban_routes import register_kanban_routes

        register_kanban_routes(self.app, self)
        register_chat_work_routes(self.app, self)
    # edition:personal end free-team

    @staticmethod
    def _kanban() -> Any:
        """The kanban, or None where there is none."""
        # edition:personal begin free-team
        if Features.autonomous_agent_runtime():
            from ..services.aoidots_kanban import find_kanban
            return find_kanban()
        # edition:personal end free-team
        return None

    async def _on_startup(self):
        """Startup event handler - ensures admin user exists"""
        if not Features.validate_dependencies():
            errors = Features.dependency_errors()
            logger.error("Feature dependency validation failed: %s", errors)
            if Features.is_enterprise():
                raise RuntimeError("invalid Enterprise feature dependency configuration")
        if self._db_manager is not None and Features.autonomous_agent_runtime():
            from ..services import (agent_tool_id_migration, front_desk_routes, operations_purpose_team_seed,
                                    project_docs_lifecycle_migration, retired_model_routes)
            sessions = self._db_manager.get_session
            for label, migrate in (
                ("retired tool IDs", lambda: agent_tool_id_migration.migrate_retired_agent_tool_ids(sessions)),
                ("retired worker tools", lambda: agent_tool_id_migration.remove_retired_worker_grants(sessions)),
                ("front desk routes", lambda: front_desk_routes.ensure_front_desk_routes(sessions, self.config)),
                ("retired model routes", lambda: retired_model_routes.ensure_retired_model_routes(sessions)),
                # A new environment has none of the fixed roles; an existing one keeps what the user saved.
                ("purpose team", lambda: operations_purpose_team_seed.ensure_purpose_team(sessions)),
                ("deleted project docs", lambda: project_docs_lifecycle_migration.archive_deleted_project_docs(sessions)),
            ):
                try:
                    await migrate()
                except Exception as exc:
                    logger.warning("Startup migration of %s skipped: %s", label, type(exc).__name__)
        # AgentRun provider tasks and human-interaction Futures are process
        # local; they cannot be resumed safely after a restart.  Reconcile any
        # stale running run before dispatch recovery so its terminal audit is
        # visible to callers, while queued outbox rows remain recoverable.
        try:
            from ..services.agent_run_service import AgentRunService

            if self._db_manager is not None:
                with _startup_timer.phase(
                    "startup.web.lifespan.agent_run_reconciliation"
                ):
                    reconciliation = await AgentRunService(
                        self._db_manager
                    ).reconcile_stale_runs_after_restart(before=_STARTED)
                if reconciliation.get("reconciled"):
                    logger.info(
                        "AgentRun startup reconciliation: runs=%s",
                        reconciliation.get("reconciled", 0),
                    )
                    try:
                        from ..services.chat_restart_recovery import (
                            schedule_chat_restart_recovery,
                        )

                        recovery = await schedule_chat_restart_recovery(
                            self._db_manager,
                            reconciliation.get("reconciled_run_ids") or (),
                        )
                        if recovery.get("resumed"):
                            logger.info(
                                "Chat restart recovery queued: runs=%s",
                                recovery.get("resumed", 0),
                            )
                    except Exception as recovery_exc:
                        logger.warning(
                            "Chat restart recovery skipped: %s",
                            recovery_exc,
                        )
        except Exception as exc:
            # Normal profiles keep startup available if the optional database
            # is down; enterprise/database-required startup will fail later at
            # its existing bootstrap gate.
            logger.warning("AgentRun startup reconciliation skipped: %s", exc)

        # 料金カタログをDBへ同期する（idempotent upsert）。
        # ファイル同期はDBのみで完結するので同期実行し、外部APIを叩く
        # OpenRouter の更新だけは起動をブロックしないよう背後で走らせる。
        try:
            from ..services.token_tracking_service import get_token_tracking_service

            tracking = get_token_tracking_service()
            with _startup_timer.phase("startup.web.lifespan.pricing_sync"):
                sync_result = await tracking.ensure_pricing_catalog(
                    refresh_openrouter=False
                )
            catalog = (sync_result or {}).get("catalog") or {}
            logger.info(
                "料金カタログを同期しました: version=%s inserted=%s updated=%s unchanged=%s",
                catalog.get("catalog_version"),
                catalog.get("inserted"),
                catalog.get("updated"),
                catalog.get("unchanged"),
            )

            async def _refresh_openrouter_pricing() -> None:
                try:
                    from ..services.pricing.updater import refresh_openrouter_catalog

                    result = await refresh_openrouter_catalog()
                    logger.info("OpenRouter料金表の更新: %s", result.get("status"))
                except Exception as exc:
                    logger.warning("OpenRouter料金表の更新に失敗しました: %s", exc)

            self._spawn_lifespan_task(
                _refresh_openrouter_pricing(),
                name="aoitalk-web-startup:refresh-openrouter-pricing",
            )
        except Exception as exc:
            logger.error(f"Failed to sync pricing catalog: {exc}")

        if not USER_REPOSITORY_AVAILABLE or self._db_manager is None:
            logger.info("Admin initialization skipped: UserRepository not available")
            return

        require_database = os.getenv("AOITALK_REQUIRE_DATABASE", "").lower() in {
            "1", "true", "yes", "on"
        } or Features.is_enterprise()

        try:
            session = await self._db_manager.get_session()
            try:
                with _startup_timer.phase("startup.web.lifespan.admin_bootstrap"):
                    admin_created = await UserRepository.ensure_admin_exists(session)
                if admin_created:
                    logger.warning(
                        "初期管理者を作成しました。"
                        "AOITALK_BOOTSTRAP_ADMIN_PASSWORD でログインし、"
                        "必ずパスワードを変更してください。"
                    )
                else:
                    logger.info("Admin user already exists")

                if Features.is_enterprise():
                    from ..memory.enterprise_bootstrap_repository import (
                        EnterpriseBootstrapRepository,
                    )

                    bootstrap_username = (
                        os.getenv("AOITALK_BOOTSTRAP_ADMIN_USERNAME", "admin").strip()
                        or "admin"
                    )
                    with _startup_timer.phase(
                        "startup.web.lifespan.enterprise_bootstrap"
                    ):
                        await EnterpriseBootstrapRepository.initialize(
                            session,
                            configured_username=bootstrap_username,
                        )
                        await session.commit()

                # WS01 deployment-wide Organization bootstrap.  This is an
                # additive singleton and does not add tenancy columns to
                # existing Space/Project/Task rows.  The service's fixed-key
                # uniqueness and transaction-safe replay handle concurrent
                # startup processes.
                try:
                    from ..services.agent_identity_service import OrganizationService

                    with _startup_timer.phase(
                        "startup.web.lifespan.organization_bootstrap"
                    ):
                        await OrganizationService(self._db_manager).bootstrap()
                    logger.info("Organization singleton bootstrap complete")
                except Exception as organization_error:
                    logger.exception(
                        "Failed to bootstrap Organization singleton: %s",
                        organization_error,
                    )
                    if require_database:
                        raise RuntimeError(
                            "Organization singleton bootstrap failed; refusing to start"
                        ) from organization_error

            except Exception as e:
                logger.exception(f"Failed to ensure admin exists: {e}")
                if require_database:
                    raise RuntimeError(
                        "Enterprise admin bootstrap failed; refusing to start"
                    ) from e
            finally:
                await session.close()
        except Exception as e:
            logger.exception(
                f"Failed to get database session for admin initialization: {e}"
            )
            if require_database:
                raise RuntimeError(
                    "Enterprise admin bootstrap could not obtain a database session"
                ) from e

        # The Guide is a canonical, user-owned Docs subtree rather than a
        # lazy first-request side effect.  Backfill every existing account in
        # isolated transactions before notification workers can dispatch a
        # request.  Required-database profiles fail closed if any account
        # cannot be repaired; optional profiles remain available and retry on
        # the next startup while retaining the per-user error log above.
        try:
            from ..services.aoitalk_guide import backfill_aoitalk_guides

            with _startup_timer.phase("startup.web.lifespan.aoitalk_guide_backfill"):
                guide_backfill = await backfill_aoitalk_guides(self._db_manager)
            guide_failures = int((guide_backfill or {}).get("failed", 0) or 0)
            if guide_failures:
                message = (
                    "AoiTalk Guide backfill failed for "
                    f"{guide_failures}/{int((guide_backfill or {}).get('users', 0) or 0)} users"
                )
                if require_database:
                    raise RuntimeError(message)
                logger.warning(message)
            else:
                logger.info(
                    "AoiTalk Guide backfill complete: users=%s ensured=%s",
                    (guide_backfill or {}).get("users", 0),
                    (guide_backfill or {}).get("ensured", 0),
                )
        except Exception as exc:
            logger.exception("AoiTalk Guide backfill failed: %s", exc)
            if require_database:
                raise RuntimeError(
                    "Enterprise AoiTalk Guide backfill failed; refusing to start"
                ) from exc

        # Rename each owner's legacy Docs navigation (案件情報 / 案件一覧) in
        # place, keeping node IDs and system keys.  Cosmetic, so never fatal.
        try:
            from ..services.project_information_docs import (
                backfill_project_navigation_titles,
            )

            with _startup_timer.phase("startup.web.lifespan.project_navigation_titles"):
                navigation = await backfill_project_navigation_titles(self._db_manager)
            if navigation.get("libraries"):
                logger.info("Project navigation rename: %s", navigation)
        except Exception as exc:
            logger.warning("Project navigation rename failed: %s", exc)

        if self._task_notification_worker:
            try:
                with _startup_timer.phase("startup.web.lifespan.notification_worker_sync"):
                    await self._task_notification_worker.run_once()
            except Exception as exc:
                logger.error(f"Task startup sync failed: {exc}")

        # Keep optional workers from opening a burst of new PostgreSQL
        # connections while the required recovery and bootstrap steps are
        # still waiting for their own connection.  On Windows that burst can
        # stall the AgentRun reconciliation until the server's readiness timeout.
        pending_background_tasks = list(self._startup_background_tasks)
        with _startup_timer.phase("startup.web.lifespan.background_schedule"):
            for task_factory in pending_background_tasks:
                try:
                    startup_coro = task_factory()
                    if not inspect.isawaitable(startup_coro):
                        raise TypeError(
                            f"startup hook {task_factory!r} did not return an awaitable"
                        )
                    task_name = str(
                        getattr(task_factory, "__name__", "startup") or "startup"
                    )
                    task = self._spawn_lifespan_task(
                        startup_coro,
                        name=f"aoitalk-web-startup:{task_name}",
                        startup_factory=task_factory,
                    )
                    if task_factory is self._mage_vl_preload_factory:
                        self._mage_vl_preload_task = task
                except Exception as exc:
                    logger.error(f"Failed to schedule startup background task: {exc}")

        # One owner runs both durable automation dispatch and the existing
        # domain due checks.  Each callback keeps its original source of truth.
        self._automation_runtime = None
        if self._db_manager is not None:
            from ..services.admin_restart_admission import admin_restart_pending
            from ..services.automation_platform.runtime import AutomationRuntime
            runtime = AutomationRuntime(
                self._db_manager, self._kanban,
                shutdown_pending=lambda: admin_restart_pending(self),
            )
            self._automation_runtime = runtime
            # Local expiry also runs when automatic job searches are disabled.
            if not Features.is_enterprise():
                from ..services.operations_service import OperationsService

                async def expire_applications():
                    async with await self._db_manager.get_session() as session:
                        await OperationsService().expire_pending_applications(session)

                runtime.register_periodic("application_expiry", expire_applications, 3600)
            if self._project_steward_worker is not None:
                runtime.register_periodic("project_steward", self._project_steward_worker.scheduled_tick,
                                          self._project_steward_worker._check_interval)
            if self._memory_maintenance_worker is not None:
                runtime.register_periodic("memory_maintenance", self._memory_maintenance_worker.tick,
                                          3600, initial_delay_seconds=self._memory_maintenance_worker.startup_delay_seconds)
            # 頻出依頼のスキル提案。利用者ごとの実行間隔と有効/無効は tick が判定する。
            # 会社版だけの機能。個人版で学んだ手順は AoiDots のカードのスキルが持つ。
            if Features.is_enterprise():
                from ..services.skill_suggestion_service import get_skill_suggestion_service
                runtime.register_periodic("skill_suggestion", get_skill_suggestion_service(self.config).tick,
                                          3600, initial_delay_seconds=1200)
            if Features.autonomous_agent_runtime():
                self._schedules = feature_modules.schedules(self._db_manager, config=self.config, runtime=runtime)
                for key, schedule in self._schedules.items():
                    runtime.register_periodic(key, schedule.tick, schedule.interval_seconds)

    def _setup_routes(self):
        """Setup API routes (ドメイン別の registrar モジュールへ委譲)"""
        persona().register_api(self.app, self)
        from .routes.client_resources import register_client_resources

        register_system_routes(self.app, self)
        register_client_resources(self.app, self)
        from .routes.embedding_runtime_routes import register_embedding_runtime_routes

        register_embedding_runtime_routes(self.app, self)
        from .routes.gpu_admission_routes import register_gpu_admission_routes

        register_gpu_admission_routes(self.app, self)
        # edition:personal begin personal
        if not Features.is_enterprise():
            try:
                from .routes.model_lab_routes import register_model_lab_routes
            except ImportError:  # 個人版のソースを含まない配布物
                logger.debug("model lab routes are not included", exc_info=True)
            else:
                register_model_lab_routes(self.app, self)
        # edition:personal end personal
        # edition:personal begin personal-ai
        from .routes.grok_dead_letter_routes import register_grok_dead_letter_routes

        register_grok_dead_letter_routes(self.app, self)
        # edition:personal end personal-ai
        register_config_routes(self.app, self)
        from .routes.pc_bridge_routes import register_pc_bridge_routes
        register_pc_bridge_routes(self.app, self)
        # edition:personal begin personal-ai
        register_chatgpt_web_routes(self.app, self)
        # edition:personal end personal-ai
        # edition:personal begin voice
        register_yomi_linter_routes(self.app, self)
        # edition:personal end voice
        register_llm_routes(self.app, self)
        # edition:personal begin free-team
        register_free_team_routes(self.app, self)
        self._register_work_chat_routes()
        # edition:personal end free-team
        from .routes.provider_usage_routes import register_provider_usage_routes
        register_provider_usage_routes(self.app, self)
        from .routes.model_priority_routes import register_model_priority_routes
        register_model_priority_routes(self.app, self)
        from .routes.work_rule_routes import register_work_rule_routes
        register_work_rule_routes(self.app, self)
        try:
            # AoiDots の常駐の会話（Chat から切り離した高速な会話）の API。
            from .routes.aoidots_routes import register_aoidots_routes
            register_aoidots_routes(self.app, self)
            from .routes.aoidots_settings_routes import register_aoidots_settings_routes
            register_aoidots_settings_routes(self.app, self)
        except ImportError as exc:
            logger.warning("AoiDots routes not registered: %s", exc)
        # edition:personal begin integrations
        if Features.crawler_status():
            register_crawler_routes(self.app, self)
        # edition:personal end integrations
        # edition:personal begin mobile
        if not Features.is_enterprise():
            register_mobile_command_routes(self.app, self)
        # edition:personal end mobile
        register_conversation_dispatch_routes(self.app, self)
        from .routes.conversation_notification_routes import (
            register_conversation_notification_routes,
        )

        register_conversation_notification_routes(self.app, self)
        # edition:personal begin personal-ai
        _register_remote_llm_consumer_routes(self)
        # edition:personal end personal-ai
        from .media_search_routes import create_media_search_router
        self.app.include_router(create_media_search_router(
            get_db_manager=lambda: self._db_manager,
            get_user_from_request=self._get_user_info_from_request,
            require_auth_dependency=cookie_auth_dependency(self._enforce_cookie_auth),
            workspace_root=self._resolve_workspace_root(),
            queue_provider=lambda: self._media_index_worker.queue,
        ))
        from .files_index_routes import create_files_index_router
        self.app.include_router(create_files_index_router(
            get_db_manager=lambda: self._db_manager,
            get_user_from_request=self._get_user_info_from_request,
            require_auth_dependency=cookie_auth_dependency(self._enforce_cookie_auth),
            queue_provider=lambda: self._media_index_worker.queue,
        ))
        from .routes.shared_resources_read import create_shared_resources_read_router
        self.app.include_router(create_shared_resources_read_router(
            get_db_manager=lambda: self._db_manager,
            get_user_from_request=self._get_user_info_from_request,
            require_auth_dependency=cookie_auth_dependency(self._enforce_cookie_auth),
        ))
        from .routes.automation_platform_routes import register_automation_platform_routes

        register_automation_platform_routes(self.app, self)
        from .routes.shared_resources_mutations import register_shared_resource_mutation_routes

        register_shared_resource_mutation_routes(self.app, self)
        register_agent_run_routes(self.app, self)
        if AGENT_IDENTITY_ROUTES_AVAILABLE and create_agent_identity_router:
            self._register_agent_identity_routes()
        # edition:personal begin voice
        if not Features.is_enterprise():
            from .routes.live_voice_routes import register_live_voice_routes
            from .routes.voice_session_routes import register_voice_session_routes

            register_live_voice_routes(self.app, self)
            register_voice_session_routes(self.app, self)
            from .routes.mobile_voice_routes import register_mobile_voice_routes

            register_mobile_voice_routes(self.app, self)
            from .routes.tts_provider_routes import register_tts_provider_routes

            register_tts_provider_routes(self.app, self)
        # edition:personal end voice
        register_file_explorer_routes(self.app, self)
        register_ogp_routes(self.app, self)
        register_document_storage_routes(self.app, self)
        register_auth_routes(self.app, self)
        register_api_token_routes(self.app, self)
        # edition:personal begin personal
        if not Features.is_enterprise():
            from .routes.personal_ledger_routes import register_personal_ledger_routes

            register_personal_ledger_routes(self.app, self)
            from .routes.personal_draft_routes import register_personal_draft_routes

            register_personal_draft_routes(self.app, self)
            from .routes.personal_finance_routes import register_personal_finance_routes

            register_personal_finance_routes(self.app, self)
            from .routes.personal_career_routes import register_personal_career_routes

            register_personal_career_routes(self.app, self)
            from .routes.personal_agent_routes import register_personal_agent_routes

            register_personal_agent_routes(self.app, self)
            from ..services.personal_reminder_service import PersonalReminderService
            from ..services.personal_reminder_worker import PersonalReminderWorker
            from .routes.personal_reminder_routes import register_personal_reminder_routes

            reminder_service = PersonalReminderService(
                lambda: self._db_manager.get_session()
            )
            reminder_worker = PersonalReminderWorker(
                reminder_service,
                config=self.config,
            )
            self._personal_reminder_service = reminder_service
            self._personal_reminder_worker = reminder_worker
            # This worker only delivers schedules explicitly approved by the owner.
            # It is disabled unless an operator deliberately enables the narrow
            # personal_reminders.worker_enabled setting after staging migration 0105.
            self._register_lifecycle_pair(reminder_worker.start, reminder_worker.stop)
            register_personal_reminder_routes(
                self.app,
                self,
                service=reminder_service,
                schema_ready=reminder_service.schema_available,
                worker_ready=lambda: reminder_worker.ready,
            )
            # edition:personal end personal
        register_capabilities_routes(self.app, self)
        if register_remote_server_routes and register_remote_proxy_routes:
            register_remote_server_routes(self.app, self)
            register_remote_proxy_routes(self.app, self)
        register_user_admin_routes(self.app, self)
        register_verification_data_routes(self.app, self)
        register_feedback_routes(self.app, self)
        register_websocket_routes(self.app, self)

    def _register_agent_identity_routes(self):
        """Register the additive WS01 Agent identity/authority API."""

        require_auth = cookie_auth_dependency(self._enforce_cookie_auth)
        router = create_agent_identity_router(
            get_db_manager=lambda: self._db_manager,
            get_user_from_request=self._get_user_info_from_request,
            require_auth_dependency=require_auth,
            config=self.config,
        )
        self.app.include_router(router)
        logger.info("Generic Agent identity routes registered")

    def _build_cors_origins(self) -> List[str]:
        """CORS の許可オリジン一覧を組み立てる。

        - 環境変数 AOITALK_CORS_ORIGINS（カンマ区切り）があれば最優先で使用する。
        - なければローカル開発用デフォルトに、config の公開URL設定
          （web_interface.public_url）があれば追加する。
        """
        env_origins = os.environ.get("AOITALK_CORS_ORIGINS", "")
        if env_origins.strip():
            origins: List[str] = []
            for raw_origin in env_origins.split(","):
                origin = _normalize_cors_origin(raw_origin)
                if origin is None:
                    if raw_origin.strip():
                        logger.warning("安全でないCORS origin設定を無視しました")
                    continue
                if origin not in origins:
                    origins.append(origin)
            return origins

        origins = ["http://127.0.0.1:3002", "http://localhost:3002"]
        try:
            public_url = None
            if isinstance(self.config, dict):
                public_url = self.config.get("web_interface.public_url")
                if public_url is None:
                    public_url = (
                        self.config.get("web_interface", {}) or {}
                    ).get("public_url")
            elif hasattr(self.config, "get"):
                public_url = self.config.get("web_interface.public_url", None)
            if isinstance(public_url, str) and public_url.strip():
                origin = _normalize_cors_origin(public_url)
                if origin is None:
                    logger.warning("安全でない公開URLのCORS originを無視しました")
                elif origin not in origins:
                    origins.append(origin)
        except Exception as exc:
            logger.warning(f"公開URL設定の読み込みに失敗しました: {exc}")
        return origins

    def _extract_task_notification_poll_interval(self) -> int:
        """Read task reminder polling interval from config."""
        default_interval = 60
        try:
            if hasattr(self.config, "get"):
                value = self.config.get(
                    "web_interface.tasks.notification_poll_interval_seconds",
                    default_interval,
                )
            elif isinstance(self.config, dict):
                value = (
                    self.config.get("web_interface", {})
                    .get("tasks", {})
                    .get("notification_poll_interval_seconds", default_interval)
                )
            else:
                value = default_interval
            value = int(value)
            return value if value > 0 else default_interval
        except Exception:
            return default_interval

    def _resolve_workspace_root(self):
        """App/Project workspace の実効 root をプロセス内で 1 度だけ確定する。

        App の排他制御は lock file の path で決まるため、ロックを取る側と
        実ファイルを触る側で root がずれると排他が静かに壊れる。router 生成時に
        解決済みの絶対 path を 1 つ作り、Apps / Project / Sync のすべてへ同じ値を
        配ることで、cwd 変更や env の読み直しで root が分裂しないようにする。
        """
        cached = getattr(self, "_workspace_root_cache", None)
        if cached is None:
            from ..services.app_storage import get_workspaces_root

            cached = get_workspaces_root()
            self._workspace_root_cache = cached
        return cached

    def _register_project_routes(self):
        """Register project API routes"""

        require_auth = cookie_auth_dependency(self._enforce_cookie_auth)

        router = create_project_router(
            get_db_manager=lambda: self._db_manager,
            get_user_from_request=self._get_user_info_from_request,
            require_auth_dependency=require_auth,
            workspace_root=self._resolve_workspace_root(),
        )
        self.app.include_router(router)
        logger.info("Project routes registered")

    def _register_project_overview_routes(self):
        """Register Project Overview routes."""

        require_auth = cookie_auth_dependency(self._enforce_cookie_auth)
        router = create_project_overview_router(
            get_db_manager=lambda: self._db_manager,
            get_user_from_request=self._get_user_info_from_request,
            require_auth_dependency=require_auth,
            get_config=self._load_project_overview_config_snapshot,
        )
        self.app.include_router(router)
        logger.info("Project Overview routes registered")

    def _register_project_board_routes(self):
        """Register the read of parallel projects and their conflicts."""

        self.app.include_router(create_project_board_router(
            get_db_manager=lambda: self._db_manager,
            get_user_from_request=self._get_user_info_from_request,
            require_auth_dependency=cookie_auth_dependency(self._enforce_cookie_auth),
        ))
        logger.info("Project board routes registered")

    def _register_project_docs_candidate_routes(self):
        """Register the Project Docs candidate review queue routes."""

        require_auth = cookie_auth_dependency(self._enforce_cookie_auth)
        router = create_project_docs_candidate_router(
            get_db_manager=lambda: self._db_manager,
            get_user_from_request=self._get_user_info_from_request,
            require_auth_dependency=require_auth,
        )
        self.app.include_router(router)
        logger.info("Project Docs candidate routes registered")

    def _register_knowledge_capture_routes(self):
        """Register authenticated Resolution Knowledge Capture routes."""

        if not KNOWLEDGE_CAPTURE_ROUTES_AVAILABLE or not create_knowledge_capture_router:
            logger.warning("Knowledge Capture routes not available")
            return
        require_auth = cookie_auth_dependency(self._enforce_cookie_auth)
        router = create_knowledge_capture_router(
            get_db_manager=lambda: self._db_manager,
            get_user_from_request=self._get_user_info_from_request,
            require_auth_dependency=require_auth,
            config=self.config,
        )
        self.app.include_router(router)
        logger.info("Knowledge Capture routes registered")

    def _register_operations_routes(self):
        """Register the authenticated Engagement Operations API."""

        if not OPERATIONS_ROUTES_AVAILABLE or not create_operations_router:
            logger.warning("Operations routes not available")
            return
        require_auth = cookie_auth_dependency(self._enforce_cookie_auth)
        router = create_operations_router(
            get_db_manager=lambda: self._db_manager,
            get_user_from_request=self._get_user_info_from_request,
            require_auth_dependency=require_auth,
        )
        self.app.include_router(router)
        logger.info("Engagement Operations routes registered")

    def _register_knowledge_routes(self):
        """Register Knowledge Workspace routes"""

        require_auth = cookie_auth_dependency(self._enforce_cookie_auth)

        router = create_knowledge_router(
            get_db_manager=lambda: self._db_manager,
            get_user_from_request=self._get_user_info_from_request,
            require_auth_dependency=require_auth,
        )
        self.app.include_router(router)
        logger.info("Knowledge Workspace routes registered")

    def _register_deep_research_routes(self):
        """Register local Deep Research API routes."""

        require_auth = cookie_auth_dependency(self._enforce_cookie_auth)

        from .router_helpers import conversation_restart_admission_dependency

        router = create_deep_research_router(
            require_auth_dependency=require_auth,
            chat_admission_dependency=conversation_restart_admission_dependency(self, require_auth),
            get_current_user=self._get_user_info_from_request,
            config=self.config if hasattr(self, "config") else {},
        )
        self.app.include_router(router)
        # The group lifespan owns its pool. Do not re-register the same
        # start and shutdown hooks with the global resource scope.
        logger.info("Deep Research routes registered")

    def _register_conversation_routes(self):
        """Register Conversation History API routes"""

        require_auth = cookie_auth_dependency(self._enforce_cookie_auth)
        from .router_helpers import conversation_restart_admission_dependency

        async def generate_title_via_llm(prompt: str) -> Optional[str]:
            """Generate title using the already-running main LLM client."""
            from ..assistant.conversation_title_events import generate_title_with_configured_routes

            return await generate_title_with_configured_routes(
                self.config,
                prompt,
                lambda value: generate_title_with_llm_client(self._llm_client, value),
                llm_client=self._llm_client,
            )

        router = create_conversation_router(
            require_auth=require_auth,
            get_current_user=self._get_user_info_from_request,
            get_llm_for_title_generation=generate_title_via_llm,
            get_title_config=lambda: self.config,
            chat_admission_dependency=conversation_restart_admission_dependency(
                self, require_auth
            ),
            remember_background_worker_session=self._remember_background_worker_session,
            ws_manager=self.manager,
            on_session_closed=lambda session_id: (
                self.on_session_llm_route_change(session_id)
                if callable(getattr(self, "on_session_llm_route_change", None))
                else None
            ),
        )
        self.app.include_router(router)
        if CONVERSATION_ROUTES_AVAILABLE and create_conversation_agent_router:
            self.app.include_router(
                create_conversation_agent_router(
                    require_auth=require_auth,
                    get_current_user=self._get_user_info_from_request,
                    config=self.config,
                )
            )
        logger.info("Conversation routes registered")

    def _register_chat_intent_routes(self):
        """Register optional, non-persistent pre-send intent suggestions."""
        from .chat_intent_routes import create_chat_intent_router
        from ..services.chat_intent_service import CHAT_INTENT_TIMEOUT_SECONDS
        from ..services.jev_decision_service import JevClientPool

        client_pool = JevClientPool(timeout_seconds=CHAT_INTENT_TIMEOUT_SECONDS)
        self._register_lifecycle_pair(client_pool.start, client_pool.aclose)
        self.app.include_router(create_chat_intent_router(
            require_auth_dependency=cookie_auth_dependency(self._enforce_cookie_auth),
            get_current_user=self._get_user_info_from_request,
            config=self.config,
            client_pool=client_pool,
        ))

    def _register_group_chat_routes(self):
        """Register Group Chat API routes"""
        if not GROUP_CHAT_ROUTES_AVAILABLE:
            logger.warning("Group chat routes not available")
            return

        require_auth = cookie_auth_dependency(self._enforce_cookie_auth)
        from .router_helpers import conversation_restart_admission_dependency

        router = create_group_chat_router(
            require_auth=require_auth,
            get_current_user=self._get_user_info_from_request,
            config=self.config if hasattr(self, "config") else None,
            masking_handler=self._execute_builtin_masking_turn,
            chat_admission_dependency=conversation_restart_admission_dependency(
                self, require_auth
            ),
        )
        self.app.include_router(router)
        logger.info("Group chat routes registered")

    def _register_skill_routes(self):
        """Register Skills API routes"""
        if not SKILL_ROUTES_AVAILABLE:
            logger.warning("Skill routes not available")
            return

        require_auth = cookie_auth_dependency(self._enforce_cookie_auth)

        router = create_skill_router(
            require_auth=require_auth,
            get_current_user=self._get_user_info_from_request,
        )
        self.app.include_router(router)
        logger.info("Skill routes registered")

    def _register_task_routes(self):
        """Register task management API routes"""

        require_auth = cookie_auth_dependency(self._enforce_cookie_auth)

        def require_task_list_auth(request: Request) -> UUID | None:
            # Synchronous dependencies run in the worker pool. Only the compact
            # read needs a subject alone. Other paths keep the ordinary guard.
            if request.query_params.get("projection") == "compact":
                subject = self._signed_read_user_id(request)
                if subject is not None:
                    return subject
            require_auth(request)
            return None

        drive_callbacks = {}
        # edition:personal begin personal
        if not Features.is_enterprise():
            from .routes.personal_drive_routes import register_personal_drive_routes

            drive_callbacks = register_personal_drive_routes(self.app, self)
        # edition:personal end personal
        router = create_task_router(
            require_task_list_auth=require_task_list_auth,
            drive_oauth_callbacks=drive_callbacks,
            get_db_manager=lambda: self._db_manager,
            get_user_from_request=self._get_user_info_from_request,
            require_auth_dependency=require_auth,
            broadcaster=self.manager.broadcast,
            workspace_root=self._resolve_workspace_root(),
            config=getattr(self, "config", None),
        )
        self.app.include_router(router)
        logger.info("Task management routes registered")

    def _register_webex_routes(self):
        """Register Webex Messaging integration routes."""

        require_auth = cookie_auth_dependency(self._enforce_cookie_auth)
        router = create_webex_router(
            get_db_manager=lambda: self._db_manager,
            get_user_from_request=self._get_user_info_from_request,
            require_auth_dependency=require_auth,
            config=getattr(self, "config", None),
        )
        self.app.include_router(router)
        logger.info("Webex Messaging routes registered")

    # edition:personal begin mobile
    def _register_sync_routes(self):
        """Register mobile sync API routes"""

        if Features.is_enterprise():
            return

        require_auth = cookie_auth_dependency(self._enforce_cookie_auth)

        router = create_sync_router(
            get_db_manager=lambda: self._db_manager,
            get_user_from_request=self._get_user_info_from_request,
            require_auth_dependency=require_auth,
            workspace_root=self._resolve_workspace_root(),
        )
        self.app.include_router(router)
        logger.info("Mobile sync routes registered")

        from ..sync_v3.change_feed import PgChangeFeed
        from ..sync_v3.settings import sync_v3_enabled
        from .sync_v3_ops_routes import create_sync_v3_ops_router
        from .sync_v3_routes import create_sync_v3_router

        self.app.include_router(
            create_sync_v3_router(
                PgChangeFeed(),
                get_db_manager=lambda: self._db_manager,
                get_user_from_request=self._get_user_info_from_request,
                require_auth_dependency=require_auth,
            )
        )
        self.app.include_router(
            create_sync_v3_ops_router(
                sync_v3_enabled,
                get_db_manager=lambda: self._db_manager,
                get_user_from_request=self._get_user_info_from_request,
                require_auth_dependency=require_auth,
                workspace_root=self._resolve_workspace_root(),
            )
        )
        logger.info("Mobile sync v3 routes registered")

    # edition:personal end mobile

    def _register_docs_routes(self):
        """Register Docs REST API routes"""

        require_auth = cookie_auth_dependency(self._enforce_cookie_auth)

        @asynccontextmanager
        async def docs_ingest_plan_llm_session(
            *,
            user_id: str | None = None,
            session_id: str | None = None,
            project_id: str | None = None,
        ):
            from ..services.clip_ingest.routes import clip_ingest_strong_is_inherited
            from ..services.docs_ingest_service import (
                ClipIngestPlanChain,
                cleanup_ingest_llm_client,
                DocsIngestUnavailableError,
                resolve_clip_ingest_llm_client,
                resolve_clip_ingest_strong_llm_client,
                resolved_clip_ingest_route,
            )

            # クリップ取り込み枠に専用モデルが指定されていればそれを使う。
            default_client = self._llm_client
            client = default_client
            try:
                client = resolve_clip_ingest_llm_client(
                    self.config,
                    default_client,
                    user_id=user_id,
                    session_id=session_id,
                    project_id=project_id,
                )
            except DocsIngestUnavailableError:
                # A configured dedicated route must fail closed; falling back
                # here would claim the dedicated provider/model while calling
                # the main endpoint.  Explicit main fallback is handled by
                # ``resolve_clip_ingest_llm_client`` and marks the actual
                # request-scoped client for route recomputation below.
                raise
            except Exception as exc:
                raise DocsIngestUnavailableError(
                    f"クリップ取り込み用LLMの解決に失敗しました: {exc}"
                ) from exc
            # An inherited route is represented by a shallow request-scoped
            # view; it must not invoke cleanup on the process-wide main client.
            owns_client = client is not default_client and not bool(
                getattr(client, "_aoitalk_shared_ingest_client", False)
            )
            strong_state: dict = {}

            def plan_chain(route, client_factory) -> ClipIngestPlanChain:
                return ClipIngestPlanChain(
                    (str(route.get("provider") or ""), str(route.get("model") or "")),
                    client_factory, owner=user_id, project_id=project_id,
                )

            try:
                clip_route = resolved_clip_ingest_route(self.config, client)
                plan_llm = plan_chain(clip_route, lambda: client)

                # Expose the request-scoped resolved route/client to the Docs
                # ingest workflow.  This is metadata on the ephemeral closure,
                # not a mutation of global ``vision`` settings or the shared
                # main client.
                plan_llm.clip_ingest_route = clip_route
                plan_llm.clip_ingest_client = client

                # 高精度枠（clip_ingest_strong）。inheritなら軽量枠と同じclient。
                # 専用routeのclientは初回使用時にだけ生成する。
                def strong_client_factory():
                    if "client" not in strong_state:
                        strong_state["client"] = resolve_clip_ingest_strong_llm_client(
                            self.config,
                            default_client,
                            user_id=user_id,
                            session_id=session_id,
                            project_id=project_id,
                        )
                    return strong_state["client"] or client

                strong_route = clip_route
                if not clip_ingest_strong_is_inherited(self.config):
                    strong_route = self.config.get("model_routing.classes.clip_ingest_strong", {}) or {}
                plan_llm.strong_plan_llm = plan_chain(strong_route, strong_client_factory)

                yield plan_llm
            finally:
                # 専用clientは1 HTTP取り込み内だけで共有し、利用者間では共有しない。
                if owns_client:
                    await cleanup_ingest_llm_client(client)
                strong_client = strong_state.get("client")
                if strong_client is not None and strong_client is not default_client and not bool(
                    getattr(strong_client, "_aoitalk_shared_ingest_client", False)
                ):
                    await cleanup_ingest_llm_client(strong_client)

        router = create_docs_router(
            get_db_manager=lambda: self._db_manager,
            get_user_from_request=self._get_user_info_from_request,
            require_auth_dependency=require_auth,
            docs_ingest_plan_llm_factory=docs_ingest_plan_llm_session,
            docs_ingest_config=self.config,
            workspace_root=self._resolve_workspace_root(),
        )
        self.app.include_router(router)
        # edition:personal begin integrations
        from .routes.event_monitor_roster_routes import create_event_monitor_roster_router
        self.app.include_router(create_event_monitor_roster_router(
            lambda: self._db_manager, self._get_user_info_from_request, require_auth
        ))
        from .routes.contact_media_routes import create_contact_media_router
        self.app.include_router(create_contact_media_router(
            lambda: self._db_manager, self._get_user_info_from_request,
            require_auth, self._resolve_workspace_root(),
        ))
        # edition:personal end integrations
        from .routes.docs_album_routes import create_docs_album_router
        self.app.include_router(create_docs_album_router(
            lambda: self._db_manager,
            self._get_user_info_from_request,
            require_auth,
            self._resolve_workspace_root(),
            config=self.config,
        ))
        from .routes.docs_attachment_routes import create_docs_attachment_router
        self.app.include_router(create_docs_attachment_router(lambda: self._db_manager, self._get_user_info_from_request, require_auth, self._resolve_workspace_root()))

        # edition:personal begin personal
        if not Features.is_enterprise():
            # ClipIngestと検索の汎用フックへ、個人版の振り分け・受付記録を登録する。
            from ..services.personal_clip_intake import register_personal_clip_intake
            from .routes.personal_clip_intake_routes import register_personal_clip_intake_routes

            intake_service = register_personal_clip_intake(
                get_db_manager=lambda: self._db_manager,
                config=self.config,
                plan_llm_factory=docs_ingest_plan_llm_session,
                workspace_root=self._resolve_workspace_root(),
            )
            register_personal_clip_intake_routes(self.app, self, service=intake_service)
        # edition:personal end personal

        # Durable ClipIngest jobs are optional during rolling deployments.  Keep
        # this import local so an unavailable worker (or one of its optional
        # dependencies) does not prevent the synchronous Docs routes from
        # registering.
        try:
            from ..services.docs_clip_ingest_worker import DocsClipIngestWorker
        except ImportError as exc:
            logger.warning(
                "Docs ClipIngest worker is unavailable; durable ingest jobs will not run: %s",
                exc,
            )
        else:
            worker = getattr(self, "_docs_clip_ingest_worker", None)
            if worker is None:
                worker = DocsClipIngestWorker(
                    get_db_manager=lambda: self._db_manager,
                    plan_llm_factory=docs_ingest_plan_llm_session,
                    config=self.config,
                    workspace_root=self._resolve_workspace_root(),
                )
                self._docs_clip_ingest_worker = worker
                self._register_lifecycle_pair(worker.start, worker.stop)

        from ..services.daily_capture_worker import DailyCaptureWorker
        daily_worker = DailyCaptureWorker(
            get_db_manager=lambda: self._db_manager,
            config=self.config,
        )
        self._daily_capture_worker = daily_worker
        self._register_lifecycle_pair(daily_worker.start, daily_worker.stop)

        logger.info("Docs routes registered")

    def _register_cli_development_session_routes(self) -> None:
        """Register the authenticated CLI development session facade.

        The optional service is deliberately resolved lazily.  A disabled or
        rolling deployment still exposes the status route, while create/send
        endpoints fail closed until startup has attached the service to the
        shared AgentWork coordinator.
        """

        try:
            from .cli_development_session_routes import (
                create_cli_development_session_router,
            )
        except Exception as exc:
            logger.warning(
                "CLI development session routes unavailable: %s",
                type(exc).__name__,
            )
            return

        async def require_admin(request: Request) -> None:
            self._enforce_cookie_auth(request)
            if not await self._is_admin_user(request):
                raise HTTPException(
                    status_code=403,
                    detail="Administrator privileges required",
                )

        self.app.include_router(
            create_cli_development_session_router(
                require_admin=require_admin,
                get_user_from_request=self._get_user_info_from_request,
                # Built lazily on first use: the service only needs the DB
                # manager and the shared Job engine, both ready after startup.
                get_service=self._build_cli_development_session_service,
                get_config=lambda: self.config,
            )
        )
        logger.info("CLI development session routes registered")

    def _build_cli_development_session_service(self) -> Any | None:
        """Construct the optional session service at the composition root."""

        if self._cli_development_session_service is not None:
            return self._cli_development_session_service
        enabled = False
        try:
            raw = self.config.get("cli_development_sessions.enabled", False)
            if isinstance(self.config, Mapping) and raw is False:
                section = self.config.get("cli_development_sessions", {})
                raw = section.get("enabled", False) if isinstance(section, Mapping) else False
            enabled = raw is True or str(raw).strip().lower() in {
                "1",
                "true",
                "yes",
                "on",
            }
        except Exception:
            enabled = False
        if not enabled:
            return None
        try:
            from ..services.cli_development_sessions import CLIDevelopmentSessionService
        except Exception as exc:
            logger.warning(
                "CLI development session service import skipped: %s",
                type(exc).__name__,
            )
            return None
        try:
            instance = CLIDevelopmentSessionService(
                self._db_manager,
                config=self.config,
                remote_config_supplier=self._load_project_overview_config_snapshot,
            )
            self._cli_development_session_service = instance
            return instance
        except Exception as exc:
            logger.warning(
                "CLI development session service construction skipped: %s",
                type(exc).__name__,
            )
            return None


    def _register_apps_routes(self):
        """Register persistent App APIs."""
        if not APPS_ROUTES_AVAILABLE:
            logger.warning("Apps routes not available")
            return
        require_auth = cookie_auth_dependency(self._enforce_cookie_auth)
        # App Action runs are persisted and dispatched by the execution
        # service.  Keep the owner/device-bound PC transport behind this
        # server seam so routes never construct AppActionRun rows directly.
        execution_service = getattr(self, "_app_action_execution_service", None)
        if execution_service is None:
            try:
                from ..services.app_action_runtime_service import (
                    build_app_action_execution_service,
                )
                transport_config = (
                    self.config
                    if isinstance(self.config, dict)
                    else getattr(self.config, "config", {})
                )
                execution_service = build_app_action_execution_service(
                    self._db_manager,
                    config=transport_config,
                    workspace_root=self._resolve_workspace_root(),
                )
            except Exception:
                logger.exception("App Action execution service initialization failed")
                execution_service = None
        self._app_action_execution_service = execution_service

        if execution_service is not None:
            # RunService commits its dispatch fence before invoking transport.
            # A preflight callback can therefore fail closed on a stale
            # Gateway/PC registration without ever sending a start request.
            if getattr(execution_service, "preflight", None) is None:
                transport = getattr(execution_service, "transport", None)

                async def _app_action_preflight(run):
                    checker = getattr(execution_service, "preflight_run", None)
                    if callable(checker):
                        return await checker(run)
                    availability = getattr(transport, "availability", None)
                    if not callable(availability):
                        return {"allowed": False, "error_code": "app_action_preflight_unavailable"}
                    try:
                        result = await availability(
                            owner_user_id=str(getattr(run, "owner_user_id", None) or getattr(run, "started_by", "")),
                            device_id=str(getattr(run, "device_id", "")),
                            machine_id=str(getattr(run, "machine_id", "")),
                            execution_target_id=str(getattr(run, "execution_target_id", "")),
                            execution_target_kind=str(getattr(run, "execution_target_kind", "")),
                            execution_mode=str(getattr(run, "execution_mode", "finite")),
                            saved_action_id=getattr(run, "saved_action_id", None),
                            sha256=getattr(run, "target_sha256", None),
                            contract_hash=getattr(run, "target_contract_hash", None),
                            mode=str(getattr(run, "execution_mode", "finite")),
                            input_sha256=getattr(run, "input_hash", None),
                        )
                    except Exception:
                        return {"allowed": False, "error_code": "app_action_preflight_unavailable"}
                    if isinstance(result, dict):
                        return {
                            **result,
                            "allowed": bool(result.get("online", result.get("available", False))),
                            "error_code": (
                                None
                                if result.get("online", result.get("available", False))
                                else "app_action_target_unavailable"
                            ),
                        }
                    return {"allowed": bool(result), "error_code": None if result else "app_action_target_unavailable"}

                execution_service.preflight = _app_action_preflight

            recover = getattr(execution_service, "recover_pending_runs", None)
            if callable(recover):
                async def _recover_app_action_runs() -> None:
                    try:
                        await recover()
                    except Exception:
                        # Recovery is status-only and must not prevent the API
                        # from starting.  The run remains observable as
                        # unknown/blocked for a later explicit reconcile.
                        logger.exception("App Action run recovery failed")

                async def _stop_app_action_recovery() -> None:
                    return None

                self._register_lifecycle_pair(
                    _recover_app_action_runs,
                    _stop_app_action_recovery,
                )
        router = create_apps_router(
            get_db_manager=lambda: self._db_manager,
            get_user_from_request=self._get_user_info_from_request,
            require_auth_dependency=require_auth,
            get_llm_client=lambda: getattr(self, "_llm_client", None),
            workspace_root=self._resolve_workspace_root(),
            get_app_config=lambda: getattr(self, "config", {}) or {},
            execution_service=execution_service,
        )
        self.app.include_router(router)
        logger.info("Persistent Apps routes registered")

    def _register_ecc_routes(self):
        """Register ECC feature routes (agents, automations, usage, workflows, etc.)"""
        if not ECC_ROUTES_AVAILABLE:
            logger.warning("ECC routes not available")
            return

        router = create_ecc_router(self)
        self.app.include_router(router)
        logger.info("ECC feature routes registered (49 endpoints)")

    def _register_generated_media_routes(self):
        """Register durable generated media delivery routes."""
        # edition:personal begin media
        from .routes.generated_media_routes import build_generated_media_router

        router = build_generated_media_router(
            self._enforce_cookie_auth,
            self._get_user_info_from_request,
        )
        self.app.include_router(router)
        logger.info("Generated media routes registered")
        # edition:personal end media

    # edition:personal begin media
    def _register_comfyui_routes(self):
        """Register ComfyUI management API routes"""
        if not COMFYUI_ROUTES_AVAILABLE:
            logger.warning("ComfyUI routes not available")
            return

        router = create_comfyui_router(self)
        self.app.include_router(router)
        logger.info("ComfyUI routes registered")
    # edition:personal end media
    def get_app(self):
        """Get the configured operation registry"""
        return self.app
    def _register_generated_images_route(self):
        """旧 temp 配信経路は廃止し、正規 media API へ誘導する。"""

        @self.app.get("/api/generated-images/{filename}", include_in_schema=False)
        async def serve_generated_image_legacy(filename: str, request: Request):
            self._enforce_cookie_auth(request)
            raise HTTPException(
                status_code=410,
                detail="この画像配信経路は廃止されました。/api/generated-media/{id} を使用してください。",
            )

    def _register_static_mounts(self):
        """Static assets are served by Axum."""
        if not self._static_mounts_registered:
            self._static_mounts_registered = True


def create_web_interface(config, character_name: str):
    """Factory function for WebChatServer"""
    runtime_feature_manager.configure(config)
    return WebChatServer(config, character_name)
