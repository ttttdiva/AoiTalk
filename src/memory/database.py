"""
Database configuration and setup for memory management
"""

import copy
import os
import asyncio
import logging
import sys
import threading
import time
import weakref
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote_plus

from sqlalchemy.ext.asyncio import create_async_engine, AsyncEngine, AsyncSession, async_sessionmaker
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, Session
from sqlalchemy.pool import NullPool
from .migrations import run_migrations
from .config import MemoryConfig, postgres_search_path
from ..utils.windows_optimization import get_windows_optimizer
from ..utils.logging_config import FILE_ONLY_LOG_EXTRA
from ..utils.startup_console import safe_startup_reason


logger = logging.getLogger(__name__)


# asyncpg connections belong to the event loop that opened them, and this
# process runs many short-lived loops (``asyncio.run`` bridges in worker
# threads), so a process-wide pool is unsafe.  Instead the owner of a
# long-lived loop (the HTTP server loop) registers it here; sessions opened on
# a registered loop share a bounded per-loop pool, every other loop keeps the
# connection-per-session ``NullPool`` behaviour.
#
# Why pool at all: without it every session opened a new PostgreSQL backend
# (TCP + SCRAM + type introspection).  Measured on the production database that
# was ~60 new backends per second at idle (13M sessions in 5 days), against a
# measured ceiling of ~130 per second on this Windows host.  Any burst or stall
# of the event loop turned into a connection storm whose connects exceeded the
# asyncpg timeout, so unrelated endpoints failed together with TimeoutError.
#
# 24 warm connections cover the observed parallelism (a 30-request burst of
# short sessions); overflow beyond that is served immediately and closed on
# return, up to a hard cap of 80 that leaves room under PostgreSQL
# ``max_connections`` (100) for the Next.js pool (10) and the unpooled loops.
# The cap is high on purpose: a session that is held while another one is
# opened (nested use) can only starve the pool once ~40 requests nest at once.
# PostgreSQL on Windows creates a backend process per new connection.
# Limit cold connects independently of the number of usable warm sessions.
POOLED_CONNECT_LIMIT = 4
POOLED_LOOP_SIZE = 24
POOLED_LOOP_MAX_OVERFLOW = 56
POOLED_LOOP_TIMEOUT_SECONDS = 30.0
POOLED_LOOP_RECYCLE_SECONDS = 1800

_POOLED_LOOPS: "weakref.WeakSet[asyncio.AbstractEventLoop]" = weakref.WeakSet()


def _bounded_asyncpg_connect():
    """One gate per ordinary loop pool. Control connections stay independent."""
    import asyncpg

    slots = asyncio.BoundedSemaphore(POOLED_CONNECT_LIMIT)

    async def connect(*args, **kwargs):
        # Queueing consumes the same deadline as the handshake. Never hold a
        # permit for the lifetime of a session (callers can nest sessions).
        async with asyncio.timeout(kwargs.get("timeout", 60)):
            async with slots:
                return await asyncpg.connect(*args, **kwargs)

    return connect


def register_pooled_event_loop(loop: Optional[asyncio.AbstractEventLoop] = None) -> None:
    """Let sessions opened on a long-lived ``loop`` share pooled connections.

    Call from the thread that owns the loop (or pass the loop).  Never register
    a loop that is created for one ``asyncio.run`` call: its pooled connections
    would outlive the loop.
    """
    if loop is None:
        loop = asyncio.get_running_loop()
    _POOLED_LOOPS.add(loop)


# --- Connection hold measurement (diagnostic only) -------------------------
# Records which task borrowed each pooled connection, when, and from where, so
# a connection held for a long time (or an exhausted pool) names its holder.
# It never closes connections or changes waits, and never logs SQL text.
POOL_HOLD_WARN_SECONDS = 60.0
POOL_HOLD_CHECK_SECONDS = 30.0
_HOLD_KEY = "aoitalk_pool_hold"
_HOLD_STACK_FRAMES = 8
_APP_FRAME_MARKERS: tuple[str, ...] = (os.sep + "src" + os.sep, "/src/")


@dataclass
class _PoolHold:
    pool_id: int
    task: str
    since: float
    stack: tuple[str, ...]
    transaction_since: Optional[float] = None
    reported: bool = False


_HOLDS: dict[int, _PoolHold] = {}
_HOLDS_LOCK = threading.Lock()
_TRACKED_POOLS: "weakref.WeakValueDictionary[int, Any]" = weakref.WeakValueDictionary()
_EXHAUSTED_REPORTED: set[int] = set()


def _app_stack() -> tuple[str, ...]:
    """Application frames of the borrower, including the awaiting coroutines.

    SQLAlchemy's asyncio layer checks connections out inside a greenlet, so the
    awaiting coroutine chain lives in the parent greenlet's frames.
    """
    frames = []
    frame = sys._getframe(2)
    while frame is not None:
        frames.append(frame)
        frame = frame.f_back
    try:
        import greenlet

        parent = greenlet.getcurrent().parent
        while parent is not None:
            frame = parent.gr_frame
            while frame is not None:
                frames.append(frame)
                frame = frame.f_back
            parent = parent.parent
    except Exception:
        pass
    found: list[str] = []
    for frame in frames:
        filename = frame.f_code.co_filename
        if filename == __file__ and frame.f_code.co_name.startswith(("_on_pool", "_app_stack")):
            continue
        if any(marker in filename for marker in _APP_FRAME_MARKERS):
            found.append(f"{Path(filename).name}:{frame.f_lineno} {frame.f_code.co_name}")
            if len(found) >= _HOLD_STACK_FRAMES:
                break
    return tuple(found)


def _task_name() -> str:
    try:
        task = asyncio.current_task()
    except RuntimeError:
        task = None
    return task.get_name() if task is not None else threading.current_thread().name


def install_pool_hold_tracking(engine: AsyncEngine) -> None:
    """Measure checkout/checkin and transaction spans of ``engine``'s pool."""
    from sqlalchemy import event

    sync_engine = engine.sync_engine
    pool = sync_engine.pool
    pool_id = id(pool)

    def _on_pool_checkout(dbapi_connection, record, proxy) -> None:
        hold = _PoolHold(pool_id, _task_name(), time.monotonic(), _app_stack())
        record.info[_HOLD_KEY] = hold
        with _HOLDS_LOCK:
            _HOLDS[id(hold)] = hold

    def _on_pool_checkin(dbapi_connection, record) -> None:
        hold = record.info.pop(_HOLD_KEY, None) if record is not None else None
        if hold is not None:
            with _HOLDS_LOCK:
                _HOLDS.pop(id(hold), None)

    def _hold_of(connection) -> Optional[_PoolHold]:
        try:
            return connection.connection.info.get(_HOLD_KEY)
        except Exception:
            return None

    def _on_pool_begin(connection) -> None:
        hold = _hold_of(connection)
        if hold is not None:
            hold.transaction_since = time.monotonic()

    def _on_pool_end(connection) -> None:
        hold = _hold_of(connection)
        if hold is not None:
            hold.transaction_since = None

    event.listen(pool, "checkout", _on_pool_checkout)
    event.listen(pool, "checkin", _on_pool_checkin)
    event.listen(sync_engine, "begin", _on_pool_begin)
    event.listen(sync_engine, "commit", _on_pool_end)
    event.listen(sync_engine, "rollback", _on_pool_end)
    _TRACKED_POOLS[pool_id] = pool


def _describe(hold: _PoolHold, now: float) -> tuple[float, float, str, str]:
    in_transaction = now - hold.transaction_since if hold.transaction_since is not None else 0.0
    return now - hold.since, in_transaction, hold.task, " <- ".join(hold.stack) or "(no application frame)"


def report_pool_holds(threshold: float = POOL_HOLD_WARN_SECONDS) -> None:
    """Warn once per connection held for ``threshold`` seconds, and once per pool exhaustion."""
    now = time.monotonic()
    with _HOLDS_LOCK:
        holds = list(_HOLDS.values())
    for hold in holds:
        if not hold.reported and now - hold.since >= threshold:
            hold.reported = True
            logger.warning("DB connection held for %.0fs (in transaction %.0fs) by task=%s at %s",
                           *_describe(hold, now))
    for pool_id, pool in list(_TRACKED_POOLS.items()):
        try:
            capacity = pool.size() + max(int(getattr(pool, "_max_overflow", 0)), 0)
            exhausted = capacity > 0 and pool.checkedout() >= capacity
        except Exception:
            continue
        if not exhausted:
            _EXHAUSTED_REPORTED.discard(pool_id)
            continue
        if pool_id in _EXHAUSTED_REPORTED:
            continue
        _EXHAUSTED_REPORTED.add(pool_id)
        top = sorted((hold for hold in holds if hold.pool_id == pool_id), key=lambda hold: hold.since)[:20]
        logger.warning("DB connection pool exhausted (%d checked out); longest holders:\n%s",
                       pool.checkedout(),
                       "\n".join("  %.0fs (in transaction %.0fs) task=%s at %s" % _describe(hold, now)
                                 for hold in top))


async def monitor_pool_holds(*, interval: float = POOL_HOLD_CHECK_SECONDS,
                             threshold: float = POOL_HOLD_WARN_SECONDS) -> None:
    while True:
        await asyncio.sleep(interval)
        try:
            report_pool_holds(threshold)
        except Exception:
            logger.debug("DB connection hold report failed", exc_info=True)


def start_pool_hold_monitor(loop: asyncio.AbstractEventLoop, *, interval: float = POOL_HOLD_CHECK_SECONDS,
                            threshold: float = POOL_HOLD_WARN_SECONDS) -> "asyncio.Task[None]":
    """Run the hold report on ``loop``; cancel the returned task to stop it."""
    return loop.create_task(monitor_pool_holds(interval=interval, threshold=threshold),
                            name="db-pool-hold-monitor")


@dataclass
class _LoopPool:
    loop_ref: "weakref.ReferenceType[asyncio.AbstractEventLoop]"
    engine: AsyncEngine
    factory: async_sessionmaker


class _SessionFactory:
    """``DatabaseManager.SessionLocal``: picks the engine for the calling loop."""

    def __init__(self, manager: "DatabaseManager") -> None:
        self._manager = manager

    def __call__(self, *args: Any, **kwargs: Any) -> AsyncSession:
        return self._manager._session_factory_for_running_loop()(*args, **kwargs)

    def begin(self):
        return self._manager._session_factory_for_running_loop().begin()


class DatabaseManager:
    """Database manager for conversation memory"""
    
    def __init__(self, database_path: Optional[str] = None, config: Optional[MemoryConfig] = None, *, existing_only: bool = False):
        """Initialize database manager
        
        Args:
            database_path: Not used (kept for backward compatibility)
            config: Memory configuration. If None, uses default config.
        """
        self.config = config or MemoryConfig()
        # Dedicated Job MCP receivers attach to the host-owned database.
        # They must never initiate schema migrations on their own.
        self._existing_only = existing_only
        
        # PostgreSQL configuration only
        # Windows環境では明示的に127.0.0.1を使用（IPv6回避）
        import platform
        postgres_host = self.config.postgres_host
        if platform.system() == "Windows" and postgres_host == "localhost":
            postgres_host = "127.0.0.1"
            
        self.database_url = (
            f"postgresql+asyncpg://{quote_plus(str(self.config.postgres_user))}:"
            f"{quote_plus(str(self.config.postgres_password))}@{postgres_host}:"
            f"{self.config.postgres_port}/{self.config.postgres_db}"
        )
        
        # Create async engine with PostgreSQL-specific settings
        # Windows-specific optimizations
        connect_args = {
            "command_timeout": 30,  # Reduced from 60 for faster startup
            "server_settings": {"jit": "off"}
        }
        
        # Additional Windows-specific optimizations
        import platform
        if platform.system() == "Windows":
            # Use Windows optimizer for database config
            optimizer = get_windows_optimizer()
            db_overrides = optimizer.get_database_config_overrides()
            # Remove 'timeout' from db_overrides as it conflicts with asyncpg connection parameter
            if 'timeout' in db_overrides:
                del db_overrides['timeout']
            # ``dict.update`` would replace the whole ``server_settings`` mapping and silently
            # drop ``jit: off``; the Windows keepalive settings are added to it instead.
            override_server_settings = db_overrides.pop('server_settings', None) or {}
            connect_args.update(db_overrides)
            connect_args["server_settings"] = {
                **connect_args["server_settings"],
                **override_server_settings,
            }
        
        # Windows環境ではタイムアウトを延長
        pool_pre_ping = True if platform.system() == "Windows" else False
        
        # connect_timeoutはconnect_args内で指定する必要がある
        if platform.system() == "Windows":
            connect_args["server_settings"] = connect_args.get("server_settings", {})
            # asyncpgの場合、timeoutパラメータを使用
            if "timeout" not in connect_args:
                connect_args["timeout"] = 30

        # A configured worktree schema is a strict isolation boundary. Merge
        # it into platform-specific settings without adding ``public`` as a
        # fallback.
        search_path = postgres_search_path(self.config.postgres_schema)
        if search_path is not None:
            server_settings = connect_args.setdefault("server_settings", {})
            server_settings["search_path"] = search_path
        
        self.engine = create_async_engine(
            self.database_url,
            echo=False,  # Set to True for SQL debugging
            poolclass=NullPool,  # Use NullPool for async operations
            connect_args=connect_args,
            pool_recycle=3600,  # Recycle connections after 1 hour
            pool_pre_ping=pool_pre_ping  # Windows環境では接続確認を有効化
        )
        
        # Create async session factory.  The NullPool engine serves every loop
        # that is not registered for pooling (see ``register_pooled_event_loop``).
        self._connect_args = copy.deepcopy(connect_args)
        self._null_session_factory = self._make_session_factory(self.engine)
        self._loop_pools: dict[int, _LoopPool] = {}
        self._loop_pools_lock = threading.Lock()
        self.SessionLocal = _SessionFactory(self)
        
        # Create sync engine and session factory for synchronous operations
        self.sync_database_url = (
            f"postgresql://{quote_plus(str(self.config.postgres_user))}:"
            f"{quote_plus(str(self.config.postgres_password))}@{postgres_host}:"
            f"{self.config.postgres_port}/{self.config.postgres_db}"
        )
        
        # Sync engine with Windows optimizations
        sync_connect_args = {}
        if platform.system() == "Windows":
            # Use Windows optimizer for sync database config
            # Note: psycopg2 uses different parameter names than asyncpg
            sync_connect_args = {
                'connect_timeout': 30,  # Windows環境では30秒に延長
                'options': '-c tcp_keepalives_idle=600 -c tcp_keepalives_interval=30 -c tcp_keepalives_count=3'
            }

        # psycopg2 receives PostgreSQL session settings through the ``options``
        # connection argument.  Append rather than replace the Windows
        # keepalive options above, and leave the legacy empty mapping untouched
        # when schema isolation is disabled.
        if search_path is not None:
            search_option = f"-c search_path={search_path}"
            existing_options = sync_connect_args.get("options")
            sync_connect_args["options"] = (
                f"{existing_options} {search_option}" if existing_options else search_option
            )
        
        self.sync_engine = create_engine(
            self.sync_database_url,
            echo=False,
            pool_pre_ping=True,
            connect_args=sync_connect_args,
            pool_recycle=3600
        )
        
        self.SyncSessionLocal = sessionmaker(
            bind=self.sync_engine,
            expire_on_commit=False,
            autoflush=False,
            autocommit=False
        )
        
        self._initialized = False
        self.last_error: str | None = None
        self._initialize_lock = asyncio.Lock()

    @staticmethod
    def _make_session_factory(engine: AsyncEngine) -> async_sessionmaker:
        return async_sessionmaker(
            bind=engine,
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,  # Avoid automatic flush
            autocommit=False  # Manual commit control
        )

    def _session_factory_for_running_loop(self) -> async_sessionmaker:
        """Pooled factory on a registered long-lived loop, NullPool elsewhere."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return self._null_session_factory
        if loop not in _POOLED_LOOPS or loop.is_closed():
            return self._null_session_factory
        key = id(loop)
        pool = self._loop_pools.get(key)
        if pool is not None and pool.loop_ref() is loop:
            return pool.factory
        with self._loop_pools_lock:
            pool = self._loop_pools.get(key)
            if pool is not None and pool.loop_ref() is loop:
                return pool.factory
            # Entries of collected loops can never be reused; drop them.
            for stale_key in [k for k, p in self._loop_pools.items() if p.loop_ref() is None]:
                del self._loop_pools[stale_key]
            engine = create_async_engine(
                self.database_url,
                echo=False,
                pool_size=POOLED_LOOP_SIZE,
                max_overflow=POOLED_LOOP_MAX_OVERFLOW,
                pool_timeout=POOLED_LOOP_TIMEOUT_SECONDS,
                pool_recycle=POOLED_LOOP_RECYCLE_SECONDS,
                pool_pre_ping=True,
                pool_use_lifo=True,  # keep hot connections hot; idle ones age out
                connect_args={**copy.deepcopy(self._connect_args),
                              "async_creator_fn": _bounded_asyncpg_connect()},
            )
            install_pool_hold_tracking(engine)
            pool = _LoopPool(weakref.ref(loop), engine, self._make_session_factory(engine))
            self._loop_pools[key] = pool
            return pool.factory

    def pool_status(self) -> dict[str, Any]:
        """Diagnostic snapshot of the per-loop pools (no connections are opened)."""
        with self._loop_pools_lock:
            pools = list(self._loop_pools.values())
        return {
            "pooled_loops": len(pools),
            "pools": [pool.engine.pool.status() for pool in pools],
        }

    async def initialize(self, force: bool = False, max_retries: int = 10, retry_delay: float = 2.0) -> bool:
        """Initialize the database once, serializing concurrent callers."""
        if self._existing_only:
            raise RuntimeError("Existing-database receiver cannot initialize or migrate the schema")
        if self._initialized and not force:
            return True

        self.last_error = None
        async with self._initialize_lock:
            if self._initialized and not force:
                return True
            return await self._initialize_unlocked(
                force=force,
                max_retries=max_retries,
                retry_delay=retry_delay,
            )

    async def _initialize_unlocked(
        self,
        force: bool = False,
        max_retries: int = 10,
        retry_delay: float = 2.0,
    ) -> bool:
        """Initialize database tables

        Args:
            force: If True, run Alembic verification even if already initialized
            max_retries: Maximum number of connection retry attempts (for Docker)
            retry_delay: Delay between retries in seconds
        
        Returns:
            bool: True if initialization succeeded
        """
        import platform
        
        if self._initialized and not force:
            return True

        # Docker environment detection
        is_docker = os.path.exists('/.dockerenv') or os.environ.get('AOITALK_DOCKER', '').lower() == 'true'
        
        # Use retry logic for Docker environment
        if is_docker:
            logger.info(
                "Docker environment detected; using database connection retries",
            )
            for attempt in range(max_retries):
                try:
                    migrated = await asyncio.to_thread(
                        run_migrations,
                        self.sync_database_url,
                        self.config.postgres_schema,
                    )
                    if not migrated:
                        raise RuntimeError("Alembic migration runner returned false")

                    self._initialized = True
                    logger.info(
                        "PostgreSQL database initialized (attempt %s/%s)",
                        attempt + 1,
                        max_retries,
                    )
                    return True
                    
                except Exception as e:
                    self.last_error = safe_startup_reason(e, limit=180)
                    error_msg = str(e).lower()
                    is_retryable = (
                        "connection refused" in error_msg or
                        "could not connect" in error_msg or
                        "timeout" in error_msg or
                        "host" in error_msg
                    )

                    if is_retryable and attempt < max_retries - 1:
                        logger.warning(
                            "PostgreSQL connection attempt %s/%s failed; retrying in %ss",
                            attempt + 1,
                            max_retries,
                            retry_delay,
                            exc_info=True,
                            extra=FILE_ONLY_LOG_EXTRA,
                        )
                        await asyncio.sleep(retry_delay)
                    else:
                        logger.error(
                            "PostgreSQL initialization failed after %s attempt(s)",
                            attempt + 1,
                            exc_info=True,
                            extra=FILE_ONLY_LOG_EXTRA,
                        )
                        return False
            
            return False
        
        # Non-Docker environment - original logic
        try:
            migrated = await asyncio.to_thread(
                run_migrations,
                self.sync_database_url,
                self.config.postgres_schema,
            )
            if not migrated:
                raise RuntimeError("Alembic migration runner returned false")

            self._initialized = True
            logger.info(
                "PostgreSQL database initialized",
            )
            return True

        except Exception as e:
            error_msg = str(e)
            self.last_error = safe_startup_reason(e, limit=180)

            # PostgreSQL-specific error handling
            if platform.system() == "Windows":
                if "TimeoutError" in error_msg or "timeout" in error_msg.lower():
                    logger.warning(
                        "PostgreSQL connection timed out during initialization",
                        exc_info=True,
                        extra=FILE_ONLY_LOG_EXTRA,
                    )
                elif "Connection refused" in error_msg:
                    logger.warning(
                        "PostgreSQL refused the connection during initialization",
                        exc_info=True,
                        extra=FILE_ONLY_LOG_EXTRA,
                    )
                else:
                    logger.error(
                        "PostgreSQL initialization failed",
                        exc_info=True,
                        extra=FILE_ONLY_LOG_EXTRA,
                    )
            else:
                logger.error(
                    "PostgreSQL initialization failed",
                    exc_info=True,
                    extra=FILE_ONLY_LOG_EXTRA,
                )
            
            return False
    
    async def get_session(self) -> AsyncSession:
        """Get async database session
        
        Returns:
            AsyncSession: Database session
        """
        if self._existing_only:
            # The actual live queries still validate identities, permissions,
            # and schema availability. Missing schema/connection fails closed.
            return self.SessionLocal()
        if not self._initialized:
            initialized = await self.initialize()
            if not initialized:
                raise RuntimeError("Database is not initialized; refusing to open a session")
        
        return self.SessionLocal()
    
    def get_sync_session(self) -> Session:
        """Get synchronous database session
        
        Returns:
            Session: Synchronous database session
        """
        if not self._initialized and not self._existing_only:
            raise RuntimeError("Database is not initialized; refusing to open a sync session")
        return self.SyncSessionLocal()
    
    async def close(self):
        """Close database connections"""
        try:
            # Pooled connections can only be closed from the loop that owns
            # them; other loops' pools end with their process.
            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            with self._loop_pools_lock:
                own_pool = self._loop_pools.pop(id(running), None) if running is not None else None
            if own_pool is not None and own_pool.loop_ref() is running:
                await asyncio.wait_for(own_pool.engine.dispose(), timeout=2.0)
            if hasattr(self, 'engine') and self.engine:
                # Close all connections in the pool immediately
                await asyncio.wait_for(self.engine.dispose(), timeout=2.0)
                logger.info(
                    "Database connections closed",
                )
        except asyncio.TimeoutError:
            logger.warning(
                "Database close timed out; forcing shutdown",
                extra=FILE_ONLY_LOG_EXTRA,
            )
        except Exception as e:
            logger.warning(
                "Database close failed; forcing shutdown",
                exc_info=True,
                extra=FILE_ONLY_LOG_EXTRA,
            )
        finally:
            # Force cleanup
            try:
                if hasattr(self, 'engine'):
                    del self.engine
            except:
                pass
    
    def is_initialized(self) -> bool:
        """Check if database is initialized
        
        Returns:
            bool: True if database is initialized
        """
        return self._initialized


# Global database manager instance
_db_manager: Optional[DatabaseManager] = None


def get_database_manager(database_path: Optional[str] = None, config: Optional[MemoryConfig] = None, *, existing_only: bool = False) -> DatabaseManager:
    """Get global database manager instance
    
    Args:
        database_path: Path to database file (only used on first call)
        config: Memory configuration (only used on first call)
        
    Returns:
        DatabaseManager: Global database manager instance
    """
    global _db_manager
    
    if _db_manager is None:
        _db_manager = DatabaseManager(database_path, config, existing_only=existing_only)
    elif existing_only and not _db_manager._existing_only:
        raise RuntimeError("Database manager already owns schema initialization")
    
    return _db_manager


async def init_database(database_path: Optional[str] = None) -> bool:
    """Initialize database with tables
    
    Args:
        database_path: Path to database file
        
    Returns:
        bool: True if initialization succeeded
    """
    db_manager = get_database_manager(database_path)
    return await db_manager.initialize()


async def get_db_session() -> AsyncSession:
    """Get database session
    
    Returns:
        AsyncSession: Database session
    """
    try:
        db_manager = get_database_manager()
        return await db_manager.get_session()
    except Exception as e:
        logger.error(
            "Unable to open a database session",
            exc_info=True,
            extra=FILE_ONLY_LOG_EXTRA,
        )
        raise
