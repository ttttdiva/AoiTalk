"""Durable, coalescing index delivery shared by every database writer."""
from __future__ import annotations

import asyncio
import logging
import threading
from concurrent.futures import Future

from sqlalchemy import select, text, update

from ..memory.models.docs_agent import DocsIndexQueue
from .docs_consistency import DOCS_LOCK_NAMESPACE, contract_available
from .embedding_feature import runtime_embedding_enabled

logger = logging.getLogger(__name__)


class DocsIndexWorker:
    def __init__(self, session_factory, index=None, interval=5.0, *, index_factory=None):
        self.session_factory = session_factory
        self.index = index
        self.interval = interval
        self._index_factory = index_factory
        self._runtime_index = None
        self._thread = None
        self._completion = None
        self._stop_requested = threading.Event()
        self._state_lock = threading.Lock()
        self._worker_loop = None
        self._worker_task = None

    async def start(self):
        """Run delivery on its own loop, never on the HTTP server loop.

        Full reconciliation builds and validates hundreds of thousands of
        records/vectors. Even async Qdrant calls do not yield during the CPU
        work between requests. Create the DB sessions on the worker loop as
        well: an asyncpg connection must not cross event loops.
        """
        if self._thread is not None:
            return
        from ..rag import docs_index
        self._stop_requested.clear()
        self._completion = Future()
        self._thread = threading.Thread(
            target=self._thread_main, name="docs-index-delivery", daemon=True,
        )
        docs_index._durable_worker_active = True
        try:
            self._thread.start()
        except BaseException:
            self._thread = None
            self._completion = None
            docs_index._durable_worker_active = False
            raise

    def _thread_main(self):
        try:
            # Runner owns shutdown of this loop and its executor. Unlike
            # asyncio.run, it is not replaced by the host's nest_asyncio patch.
            with asyncio.Runner() as runner:
                runner.run(self._run_on_worker())
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.exception("Docs index delivery thread stopped unexpectedly")
        finally:
            self._completion.set_result(None)

    async def _run_on_worker(self):
        with self._state_lock:
            if self._stop_requested.is_set():
                return
            self._worker_loop = asyncio.get_running_loop()
            self._worker_task = asyncio.current_task()
        try:
            await self._run()
        finally:
            with self._state_lock:
                self._worker_loop = None
                self._worker_task = None

    async def stop(self):
        thread = self._thread
        if thread is None:
            return
        with self._state_lock:
            if not self._stop_requested.is_set():
                self._stop_requested.set()
                if self._worker_task is not None:
                    self._worker_loop.call_soon_threadsafe(self._worker_task.cancel)
        # Do not drop the worker on cancellation of the lifespan caller.
        # Delivery must finish rollback/close and drain in-flight Qdrant I/O
        # before the database and shared index resources can be shut down.
        completion = asyncio.wrap_future(self._completion)
        cancelled = None
        while True:
            try:
                await asyncio.shield(completion)
                break
            except asyncio.CancelledError as exc:
                cancelled = exc
        thread.join()
        if self._thread is thread:
            self._thread = None
            self._completion = None
            self._runtime_index = None
            from ..rag import docs_index
            docs_index._durable_worker_active = False
        if cancelled is not None:
            raise cancelled

    async def run_once(self):
        """Reindex one library; embedding IPC acquires its own GPU section."""
        # Master switch OFF: leave the queue and in-flight work untouched.
        if not await asyncio.to_thread(runtime_embedding_enabled):
            return False
        return await self._deliver_once()

    async def _deliver_once(self):
        # Master switch OFF: no session, lock, index or queue write, even for a
        # cached/injected Docs index; the reason field is untouched.
        if not await asyncio.to_thread(runtime_embedding_enabled):
            return False
        from ..rag.docs_index import docs_rag_enabled_async, get_docs_index_service
        if self.index is None and not await docs_rag_enabled_async():
            return False
        session = await self.session_factory()
        try:
            if not await contract_available(session):
                return False
            acquired = await session.scalar(text("SELECT pg_try_advisory_xact_lock(:namespace,2)"),
                                            {"namespace": DOCS_LOCK_NAMESPACE})
            if not acquired:
                return False
            row = (await session.execute(select(DocsIndexQueue).where(
                DocsIndexQueue.requested_revision > DocsIndexQueue.applied_revision,
            ).order_by(DocsIndexQueue.updated_at, DocsIndexQueue.library_id).limit(1))).scalar_one_or_none()
            if row is None:
                return False
            library_id, requested = row.library_id, row.requested_revision
            # The production worker owns its service instance. The underlying
            # embedding runtime and Qdrant transport are shared/thread-safe,
            # but the service initialization flags belong to this loop.
            if self.index is not None:
                index = self.index
            elif self._index_factory is not None:
                if self._runtime_index is None:
                    self._runtime_index = self._index_factory()
                index = self._runtime_index
            else:
                index = get_docs_index_service()
            if self.index is None and not await index.initialize_for_reindex():
                return False
            report = await index.reconcile_library(session, library_id)
            if report.get("status") != "synced":
                return False
            # Next.js attachment writes share this durable database queue.
            # Publish attachment jobs only after the corresponding reconcile commits.
            from ..memory.models import DocsLibrary, KnowledgeAttachment, KnowledgeNode
            from .media_index_worker import queue_media_after_commit
            library = await session.get(DocsLibrary, library_id)
            attachments = (await session.execute(select(KnowledgeAttachment).join(
                KnowledgeNode, KnowledgeAttachment.node_id == KnowledgeNode.id,
            ).where(KnowledgeNode.docs_library_id == library_id))).scalars().all()
            for attachment in attachments:
                actor = attachment.created_by or (library.owner_user_id if library else None)
                if actor:
                    queue_media_after_commit(session, actor, "docs_attachment", attachment.id)
            # A writer may have advanced requested_revision while embedding.
            # Acknowledge only the revision observed before this job started.
            await session.execute(update(DocsIndexQueue).where(
                DocsIndexQueue.library_id == library_id,
            ).values(applied_revision=requested))
            await session.commit()
            return True
        except BaseException:
            await session.rollback()
            raise
        finally:
            await session.close()

    async def _run(self):
        delay = self.interval
        while True:
            try:
                await self.run_once()
                delay = self.interval
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("Docs index delivery deferred; durable queue retained", exc_info=True)
                delay = min(60.0, max(self.interval, delay * 2))
            await asyncio.sleep(delay)
