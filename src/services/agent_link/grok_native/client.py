"""Narrow Grok Bot API client with fixed errors and bounded responses."""

from __future__ import annotations

from .dpapi import DPAPIUnprotector
from .profile import ProfileReader
from .route import GrokAgentStatus, GrokLinkFailure, GrokRouteProvider, HttpResponse, HttpTransport, _decode_json


class GrokGatewayClient:
    """Expose Grok Bot send and inspection methods."""

    def __init__(
        self,
        profile_reader: ProfileReader,
        dpapi_unprotector: DPAPIUnprotector,
        transport: HttpTransport,
        *,
        expected_account_identity: str | None = None,
        expected_team_identity: str | None = None,
        timeout_s: float = 30.0,
        max_response_bytes: int = 2 * 1024 * 1024,
    ) -> None:
        self._routes = GrokRouteProvider(
            profile_reader,
            dpapi_unprotector,
            transport,
            expected_account_identity=expected_account_identity,
            expected_team_identity=expected_team_identity,
            timeout_s=timeout_s,
            max_response_bytes=max_response_bytes,
        )
        self.last_failure: GrokLinkFailure | None = None

    @property
    def credentials(self):
        return self._routes.credentials

    async def list_agent_statuses(self, agent_ids: list[str]) -> tuple[GrokAgentStatus, ...]:
        return await self._routes.list_agent_statuses(agent_ids)

    async def get_selected_live_status(self, agent_id: str) -> GrokAgentStatus | None:
        return await self._routes.get_selected_live_status(agent_id)

    async def get_sand_usage_availability(self) -> bool | None:
        return await self._routes.get_sand_usage_availability()

    async def get_weekly_usage(self) -> tuple[float, str | None] | None:
        return await self._routes.get_weekly_usage()

    async def inspect_turn_failure(self, *, agent_id: str, turn_id: str,
                                   session_id: str | None = None):
        return await self._routes.inspect_turn_failure(
            agent_id=agent_id, turn_id=turn_id, session_id=session_id
        )

    async def send_prompt(
        self, *, agent_id: str, prompt: str, client_nonce: str
    ) -> tuple[object, HttpResponse]:
        response = await self._routes.send_user_message(
            agent_id=agent_id, text=prompt, message_id=client_nonce
        )
        body = _decode_json(response, stage="send")
        return {"messageId": client_nonce, **body}, response

    async def list_transcript_entries(self, *, agent_id: str, limit: int) -> list[dict]:
        return await self._routes.list_transcript_entries(agent_id=agent_id, limit=limit)

    async def close(self) -> None:
        await self._routes.close()
