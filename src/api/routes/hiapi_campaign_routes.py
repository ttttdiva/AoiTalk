"""Validated, secret-safe administrator interface for the HiAPI campaign."""
from typing import Literal

from src.api.operations import Operations, Depends
from starlette.exceptions import HTTPException
from starlette.requests import Request
from src.api.operations import RequestValidationError
from starlette.responses import JSONResponse
from src.api.operations import Operation
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, field_validator

from ...services import hiapi_campaign as campaign
from ...services.runtime_policy_utils import config_get


class CampaignUpdate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    enabled: StrictBool | None = None
    header_name: StrictStr | None = None
    header_value: StrictStr | None = Field(default=None, repr=False)
    starts_at: StrictStr | None = None
    ends_at: StrictStr | None = None
    daily_limit: StrictInt | None = Field(default=None, ge=1, le=10000000)
    total_limit: StrictInt | None = Field(default=None, ge=1, le=70000000)
    rpm: StrictInt | None = Field(default=None, ge=1, le=10)
    concurrency: StrictInt | None = Field(default=None, ge=1, le=2)
    tool_mode: Literal['native', 'text'] | None = None
    reasoning_effort: Literal['none', 'high', 'max'] | None = None

    @field_validator('header_name')
    @classmethod
    def header_name_valid(cls, value):
        if value is not None and value and not campaign.valid_header_name(value):
            raise ValueError('invalid header name')
        return value

    @field_validator('header_value')
    @classmethod
    def header_value_valid(cls, value):
        if value is not None and (value != value.strip() or any(not 32 <= ord(c) <= 126 for c in value)):
            raise ValueError('invalid header value')
        return value

    @field_validator('starts_at', 'ends_at')
    @classmethod
    def time_valid(cls, value):
        if value is not None:
            try:
                parsed = campaign._time(value)
                if not campaign._START <= parsed <= campaign._END:
                    raise ValueError()
            except (ValueError, TypeError, OverflowError):
                raise ValueError('invalid campaign time') from None
        return value


class CampaignStatus(BaseModel):
    enabled: bool
    header_name: str
    header_configured: bool
    header_value_configured: bool
    starts_at: str | None
    ends_at: str | None
    daily_used: int | None
    daily_limit: int | None
    total_used: int | None
    total_limit: int | None
    rpm: int | None
    concurrency: int | None
    active: bool
    reason: str
    in_period: bool
    tool_mode: Literal['native', 'text']
    reasoning_effort: Literal['none', 'high', 'max']


def _reasoning_effort(config) -> str:
    effort = str(config_get(config, 'hiapi.reasoning_effort', 'none') or 'none').strip().lower()
    return effort if effort in {'none', 'high', 'max'} else 'none'


def _campaign_setting_key(key: str) -> str:
    if key == 'tool_mode':
        return 'hiapi.tool_mode'
    if key == 'reasoning_effort':
        return 'hiapi.reasoning_effort'
    return 'hiapi.campaign.' + key


class SecretSafeRoute(Operation):
    def get_route_handler(self):
        handler = super().get_route_handler()
        async def safe(request):
            try:
                return await handler(request)
            except RequestValidationError:
                return JSONResponse(status_code=422, content={'detail': 'Invalid campaign settings'})
        return safe


def register_campaign_routes(app, server, require_admin, persist):
    router = Operations(route_class=SecretSafeRoute)

    async def status():
        config = server.config
        result = await campaign.campaign_status(config)
        result.update(header_name=config_get(config, 'hiapi.campaign.header_name', '') or '',
                      header_value_configured=bool(config_get(config, 'hiapi.campaign.header_value', '')),
                      rpm=config_get(config, 'hiapi.campaign.rpm'), concurrency=config_get(config, 'hiapi.campaign.concurrency'),
                      tool_mode=config_get(config, 'hiapi.tool_mode', 'native'),
                      reasoning_effort=_reasoning_effort(config))
        return result

    @router.get('/api/llm/hiapi-campaign', response_model=CampaignStatus)
    async def get_campaign(_: None = Depends(require_admin)):
        return await status()

    @router.put('/api/llm/hiapi-campaign', response_model=CampaignStatus)
    async def put_campaign(body: CampaignUpdate, _: None = Depends(require_admin)):
        updates = body.model_dump(exclude_unset=True)
        if any(value is None for value in updates.values()):
            raise HTTPException(422, 'Invalid campaign settings')
        config = server.config
        try:
            start = campaign._time(updates.get('starts_at', config_get(config, 'hiapi.campaign.starts_at')))
            end = campaign._time(updates.get('ends_at', config_get(config, 'hiapi.campaign.ends_at')))
            if not campaign._START <= start < end <= campaign._END:
                raise ValueError()
        except (TypeError, ValueError, OverflowError):
            # Legacy absent dates may still be repaired by an explicit pair.
            if 'starts_at' in updates or 'ends_at' in updates:
                raise HTTPException(422, 'Invalid campaign settings') from None
        changes = {_campaign_setting_key(key): value for key, value in updates.items()}
        persist(config, changes)
        # The campaign / tool_mode fix clears the HiAPI route's failure penalty.
        try:
            from ...jobs.routing import clear_route_health
            reset_map = clear_route_health(config, ["hiapi"])
            persist(config, {"agent_jobs.route_health_reset_at": reset_map})
        except Exception:
            pass
        return await status()

    app.include_router(router)
