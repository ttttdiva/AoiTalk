"""
Service layer for conversation memory management
"""

import asyncio
import logging
from typing import List, Optional, Dict, Any
from .config import MemoryConfig
from .repository import ConversationRepository
from .summary_validation import validate_generated_summary
from .models import ConversationMessage
from .cross_session_memory import get_cross_session_memory
from .search_window import ConversationSearchWindow, conversation_search_window
from .search_errors import MemorySearchUnavailable

logger = logging.getLogger(__name__)

# Conversation semantic search is exclusively owned by CrossSessionMemoryService
# and the shared EmbeddingGemma 2 + Qdrant RAG infrastructure.


class _SummaryModels:
    """会話のクライアントの前後に試すモデル。前は「用途別モデル」の要約、後は次の無料モデル。"""

    def __init__(self, config: Any, prompt: str, check: Any, *, owner: Any, session_context: Any,
                 project_metadata: Any) -> None:
        self.config, self.prompt, self.check, self.owner = config, prompt, check, owner
        self.session_context, self.project_metadata = session_context, project_metadata

    async def selected(self) -> Optional[str]:
        from ..services.model_fallback import ask_client, client_for_route, role_routes
        from ..services.session_llm_generation import cleanup_ephemeral_llm_client

        async def ask() -> Optional[str]:
            for route in role_routes(self.config, "summarize"):
                client = None
                try:
                    client = client_for_route(self.config, route)
                    text = (await ask_client(client, self.prompt)).strip()
                    self.check(text)
                    logger.info("Memory summary completed via=summarize_role")
                    return text
                except Exception as error:
                    logger.warning("Summarize role model failed (%s)", type(error).__name__)
                finally:
                    if client is not None:
                        await cleanup_ephemeral_llm_client(client)
            return None

        return await self._in_privacy_scope(ask)

    async def free(self) -> Optional[str]:
        from ..services.model_fallback import NoModelAnswered, ask_free_models

        async def ask() -> Optional[str]:
            try:
                text, _model = await ask_free_models(self.prompt, owner=self.owner, check=self.check)
                logger.info("Memory summary completed via=free_models")
                return text.strip()
            except NoModelAnswered as error:
                logger.warning("会話を要約できるモデルがありません: %s", error)
                return None

        return await self._in_privacy_scope(ask)

    async def _in_privacy_scope(self, ask: Any) -> Optional[str]:
        from ..llm.project_privacy import PROJECT_PRIVACY_UNRESOLVED
        from ..services.outbound_privacy_service import reset_privacy_policy_context, set_privacy_policy_context

        if self.config is None or self.project_metadata is PROJECT_PRIVACY_UNRESOLVED:
            return None
        token = set_privacy_policy_context(
            session_context=self.session_context, project_metadata=self.project_metadata)
        try:
            return await ask()
        finally:
            reset_privacy_policy_context(token)


class SummarizationService:
    """Service for conversation summarization"""
    
    def __init__(self, config: MemoryConfig, app_config: Any = None):
        self.config = config
        self.app_config = app_config
        # Keep the repository aware of whether semantic search is enabled.
        self.repository = ConversationRepository(enable_search=config.enable_search)
    
    async def create_summary(
        self,
        messages: List[ConversationMessage],
        llm_client=None,
        previous_summary: Optional[str] = None,
        *,
        app_config: Any = None,
        owner_user_id: Optional[str] = None,
        session_context: Any = None,
        project_metadata: Any = None,
    ) -> Optional[str]:
        """Create summary from conversation messages
        
        Args:
            messages: List of conversation messages
            llm_client: LLM client for generating summary
            
        Returns:
            Optional[str]: Generated summary or None if failed
        """
        if not messages:
            return None
        
        # Use progressive summarization for long conversations
        new_conversation_text = self._build_conversation_text(messages)
        conversation_text = new_conversation_text
        if previous_summary:
            conversation_text = (
                "既存の正本要約（必ず保持・統合すること）:\n"
                f"{previous_summary.strip()}\n\n"
                "今回追加する会話:\n"
                f"{new_conversation_text}"
            )
        summary: Optional[str] = None
        used_aux = False
        effective_config = (
            app_config
            if app_config is not None
            else (self.app_config if self.app_config is not None else getattr(llm_client, "config", None))
        )
        if effective_config is None:
            # A web message is saved by a manager that knows no settings.
            from ..services.model_fallback import running_config

            effective_config = running_config()
        if effective_config is not None:
            from ..llm import aux_text
            from ..services.outbound_privacy_service import PrivacyError, PrivacyReviewDenied

            if await aux_text.should_use(
                effective_config,
                owner_user_id=owner_user_id,
                llm_client=llm_client,
                session_context=session_context,
                project_metadata=project_metadata,
            ):
                max_tokens = max(1, int(getattr(self.config, "summary_max_tokens", 500) or 500))
                summary_prompt = f"""以下の会話を簡潔に要約してください。重要な情報や話題を含めて、{max_tokens}トークン以内で要約してください。

会話:
{conversation_text}

要約:"""
                if not aux_text.within_gate(
                    effective_config,
                    system=None,
                    user=summary_prompt,
                    max_tokens=max_tokens,
                ):
                    logger.info(
                        "Aux summary skipped because the estimate exceeds the gate"
                    )
                else:
                    try:
                        candidate = await aux_text.complete(
                            effective_config,
                            system=None,
                            user=summary_prompt,
                            max_tokens=max_tokens,
                            timeout=60.0,
                            privacy_direct_confirmed=True,
                            session_context=session_context,
                            project_metadata=project_metadata,
                        )
                        if candidate and candidate.strip():
                            aux_validation = validate_generated_summary(
                                candidate,
                                source_text=conversation_text,
                                previous_summary=previous_summary or "",
                            )
                            if aux_validation.accepted:
                                summary = candidate.strip()
                                used_aux = True
                                logger.info("Memory summary completed via=%s", aux_text.LOG_NAME)
                            else:
                                logger.info(
                                    "Aux summary rejected (%s); falling back to existing summarization",
                                    aux_validation.reason,
                                )
                    except (PrivacyError, PrivacyReviewDenied):
                        raise
                    except Exception as exc:
                        logger.warning(
                            "Aux summary failed (%s); falling back to existing summarization",
                            type(exc).__name__,
                        )

        def usable(text: Optional[str]) -> None:
            checked = validate_generated_summary(
                text, source_text=conversation_text, previous_summary=previous_summary or "",
            )
            if not checked.accepted:
                raise ValueError(checked.reason)

        models = _SummaryModels(
            effective_config, self._summary_prompt(conversation_text), usable,
            owner=owner_user_id, session_context=session_context, project_metadata=project_metadata,
        )
        if not used_aux:
            summary = await models.selected()
            used_aux = summary is not None
        if not used_aux:
            if llm_client is None:
                summary = None
            elif len(messages) > 10:
                summary = await self.create_progressive_summary(
                    messages,
                    llm_client,
                    previous_summary=previous_summary,
                )
            else:
                # Generate summary using LLM
                summary = await self._generate_summary_with_llm(conversation_text, llm_client)
            try:
                usable(summary)
                logger.info("Memory summary completed via=existing_llm")
            except ValueError:
                summary = await models.free() or summary

        validation = validate_generated_summary(
            summary,
            source_text=conversation_text,
            previous_summary=previous_summary or "",
        )
        if not validation.accepted:
            if summary:
                print(
                    "[SummarizationService] Summary candidate discarded: "
                    f"{validation.reason}"
                )
            # A lossy deterministic fallback would still delete the source
            # messages at checkpoint time.  Fail open by retaining the source.
            return None

        return str(summary or "").strip() or None
    
    async def create_progressive_summary(
        self,
        messages: List[ConversationMessage],
        llm_client=None,
        previous_summary: Optional[str] = None,
    ) -> Optional[str]:
        """Create progressive summary for long conversations
        
        Args:
            messages: List of conversation messages
            llm_client: LLM client for generating summary
            
        Returns:
            Optional[str]: Generated summary or None if failed
        """
        # 5件ずつ段階的に要約
        chunk_size = 5
        chunks = [messages[i:i+chunk_size] for i in range(0, len(messages), chunk_size)]
        
        summaries = []
        for i, chunk in enumerate(chunks):
            chunk_text = self._build_conversation_text(chunk)
            chunk_prompt = f"""以下の会話の一部（パート{i+1}/{len(chunks)}）を簡潔に要約してください。

会話:
{chunk_text}

要約:"""
            
            try:
                if hasattr(llm_client, 'generate_response_async'):
                    chunk_summary = await llm_client.generate_response_async(chunk_prompt)
                else:
                    # Use sync version in executor
                    loop = asyncio.get_event_loop()
                    chunk_summary = await loop.run_in_executor(
                        None, lambda: llm_client.generate_response(chunk_prompt, stream=False)
                    )
                
                if chunk_summary and chunk_summary.strip():
                    summaries.append(chunk_summary.strip())
                else:
                    return None
            except Exception as e:
                print(f"[SummarizationService] Chunk summarization error: {e}")
                return None

        # 最終統合要約
        if summaries:
            if previous_summary:
                summaries.insert(
                    0,
                    "既存の正本要約（保持必須）: " + previous_summary.strip(),
                )
            return await self._create_final_summary(summaries, llm_client)
        
        return None
    
    async def _create_final_summary(self, summaries: List[str], llm_client = None) -> Optional[str]:
        """Create final summary from chunk summaries
        
        Args:
            summaries: List of chunk summaries
            llm_client: LLM client
            
        Returns:
            Optional[str]: Final integrated summary
        """
        combined_text = "\n\n".join([f"パート{i+1}: {s}" for i, s in enumerate(summaries)])
        
        final_prompt = f"""以下の会話の要約パートを統合して、全体の会話を{self.config.summary_max_tokens}トークン以内で要約してください。

要約パート:
{combined_text}

統合要約:"""
        
        try:
            if hasattr(llm_client, 'generate_response_async'):
                final_summary = await llm_client.generate_response_async(final_prompt)
            else:
                # Use sync version in executor
                loop = asyncio.get_event_loop()
                final_summary = await loop.run_in_executor(
                    None, lambda: llm_client.generate_response(final_prompt, stream=False)
                )
            
            if final_summary and final_summary.strip():
                return final_summary.strip()
        except Exception as e:
            print(f"[SummarizationService] Final summarization error: {e}")
        
        # Fallback: concatenate chunk summaries
        return " / ".join(summaries)
    
    def _build_conversation_text(self, messages: List[ConversationMessage]) -> str:
        """Build formatted conversation text from messages
        
        Args:
            messages: List of messages
            
        Returns:
            str: Formatted conversation text
        """
        lines = []
        for msg in messages:
            role_name = "ユーザー" if msg.role == "user" else "アシスタント"
            lines.append(f"{role_name}: {msg.content}")
        
        return "\n".join(lines)
    
    def _summary_prompt(self, conversation_text: str) -> str:
        return f"""以下の会話を簡潔に要約してください。重要な情報や話題を含めて、{self.config.summary_max_tokens}トークン以内で要約してください。

会話:
{conversation_text}

要約:"""

    async def _generate_summary_with_llm(self, conversation_text: str, 
                                       llm_client = None) -> Optional[str]:
        """Generate summary using LLM client
        
        Args:
            conversation_text: Formatted conversation text
            llm_client: LLM client
            
        Returns:
            Optional[str]: Generated summary
        """
        if not llm_client:
            return None
        
        prompt = self._summary_prompt(conversation_text)
        
        try:
            # Try multiple times if summarization fails
            for attempt in range(self.config.max_summary_retries):
                try:
                    if hasattr(llm_client, 'generate_response_async'):
                        summary = await llm_client.generate_response_async(prompt)
                    else:
                        # Use sync version in executor
                        loop = asyncio.get_event_loop()
                        summary = await loop.run_in_executor(
                            None, lambda: llm_client.generate_response(prompt, stream=False)
                        )
                    
                    if summary and summary.strip():
                        return summary.strip()
                    
                except Exception as e:
                    print(f"[SummarizationService] Attempt {attempt + 1} failed: {e}")
                    if attempt == self.config.max_summary_retries - 1:
                        break
                    await asyncio.sleep(1)  # Wait before retry
            
            return None
            
        except Exception as e:
            print(f"[SummarizationService] Summary generation failed: {e}")
            return None
    
    def _create_fallback_summary(self, messages: List[ConversationMessage]) -> str:
        """Create fallback summary when LLM summarization fails
        
        Args:
            messages: List of messages
            
        Returns:
            str: Fallback summary
        """
        if not messages:
            return "空の会話"
        
        # Simple fallback: combine first and last messages
        first_msg = messages[0]
        last_msg = messages[-1]
        
        summary_parts = []
        
        if first_msg.role == "user":
            summary_parts.append(f"ユーザーの質問: {first_msg.content[:100]}")
        
        if last_msg != first_msg and last_msg.role == "assistant":
            summary_parts.append(f"最終回答: {last_msg.content[:100]}")
        
        summary = " / ".join(summary_parts)
        return summary if summary else f"{len(messages)}件のメッセージ"


class MemorySearchService:
    """Service for searching conversation memory"""
    
    def __init__(self, config: MemoryConfig):
        self.config = config
        # Search is delegated to CrossSessionMemoryService; no repository or
        # legacy embedding resources are needed here.
        

    async def search_conversation_memory(
        self,
        user_id: str,
        character_name: str,
        query: str,
        time_range: str = "all",
        max_results: Optional[int] = None,
        project_id: Optional[str] = None,
        search_window: Optional[ConversationSearchWindow] = None,
        raise_on_unavailable: bool = False,
    ) -> List[Dict[str, Any]]:
        """Search conversation memory
        
        Args:
            user_id: User identifier
            character_name: Character name
            query: Search query
            time_range: Time range filter ("recent", "this_week", "this_month", "all")
            max_results: Maximum results to return
            project_id: Project scope. None searches only non-project conversations.
            
        Returns:
            List[Dict[str, Any]]: Search results with relevance scores
        """
        if not query or not query.strip():
            return []
        
        # Check if search is enabled
        if not hasattr(self.config, 'enable_search') or not self.config.enable_search:
            if raise_on_unavailable:
                raise MemorySearchUnavailable("disabled")
            return []

        max_results = max_results or self.config.max_search_results

        try:
            window = search_window or conversation_search_window(time_range)
            cross_session_memory = get_cross_session_memory({
                "min_relevance_score": self.config.similarity_threshold,
                "max_results": max_results,
            })
            results = await asyncio.wait_for(
                cross_session_memory.search_relevant_conversations(
                    user_id=user_id,
                    query=query,
                    limit=max_results,
                    character_name=character_name,
                    project_id=project_id,
                    **window.sql_bounds(),
                    **({"raise_on_unavailable": True} if raise_on_unavailable else {}),
                ),
                timeout=self.config.search_timeout,
            )
            return [
                {
                    "type": "active_message",
                    "content": result.get("content", ""),
                    "role": result.get("role"),
                    "relevance_score": result.get("relevance_score", 0.0),
                    "timestamp": result.get("timestamp"),
                    "session_id": result.get("session_id"),
                    "character_name": result.get("character_name") or character_name,
                }
                for result in results
            ]

        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError as exc:
            if raise_on_unavailable:
                raise MemorySearchUnavailable("timeout") from exc
            return []
        except MemorySearchUnavailable:
            if raise_on_unavailable:
                raise
            return []
        except Exception as exc:
            if raise_on_unavailable:
                raise MemorySearchUnavailable("backend_failed") from exc
            return []


class ConversationHistoryService:
    """Service for managing complete conversation history"""
    
    def __init__(self, config: MemoryConfig):
        self.config = config
        # Keep the repository aware of whether semantic search is enabled.
        self.repository = ConversationRepository(enable_search=config.enable_search)
    
    async def log_message(self, user_id: str, session_id: str, character_name: str,
                         role: str, content: str, metadata: Optional[Dict[str, Any]] = None,
                         function_call_data: Optional[Dict[str, Any]] = None):
        """Log message to conversation history
        
        Args:
            user_id: User identifier
            session_id: Session identifier
            character_name: Character name
            role: Message role
            content: Message content
            metadata: Optional metadata
            function_call_data: Optional function call data
        """
        if not self.config.enable_history_logging:
            return
        
        try:
            await self.repository.add_to_history(
                user_id=user_id,
                session_id=session_id,
                character_name=character_name,
                role=role,
                content=content,
                metadata=metadata,
                function_call_data=function_call_data
            )
        except Exception as e:
            print(f"[ConversationHistoryService] Failed to log message: {e}")
    
    async def cleanup_old_history(self) -> int:
        """Clean up old conversation history
        
        Returns:
            int: Number of records deleted
        """
        try:
            return await self.repository.cleanup_old_history(self.config.history_retention_days)
        except Exception as e:
            print(f"[ConversationHistoryService] Failed to cleanup history: {e}")
            return 0
