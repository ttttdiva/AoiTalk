"""Admin-only model choices. The private response contains no adapter settings."""

import asyncio

from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse

from ...services import model_selection as selection
from ...services.model_selection import ModelSelectionUpdate, ModelSelectionView
from ..operations import Application, Depends

_PATH = "/api/settings/model-selection"
_PRIVATE = {"Cache-Control": "private, no-store"}


def register_model_selection_routes(app: Application, server, require_auth, canonical_admin) -> None:
    async def serve(request: Request, update: ModelSelectionUpdate | None = None):
        try:
            actor = await canonical_admin(request)
            if request.query_params:
                raise selection.SelectionRejected()
            snapshot = await asyncio.to_thread(selection.inspect_selection, server.config, actor)
            if await canonical_admin(request) != actor:
                raise HTTPException(status_code=403)
            result = snapshot.view
            if update is not None:
                result = await asyncio.to_thread(selection.save_selection, server.config, actor, snapshot, update)
            return JSONResponse(result.model_dump(mode="json"), headers=_PRIVATE)
        except HTTPException as error:
            raise HTTPException(error.status_code, "人間の管理者による認証が必要です。", headers=_PRIVATE) from None
        except selection.SelectionConflict:
            raise HTTPException(409, "設定が変更されています。読み直してください。", headers=_PRIVATE) from None
        except selection.SelectionRejected as exc:
            raise HTTPException(422, str(exc) or "この設定では指定した経路を使用できません。", headers=_PRIVATE) from None
        except Exception:
            # Do not serialize underlying config, SQL, provider or crypto errors.
            raise HTTPException(503, "設定を確認できません。再取得してください。", headers=_PRIVATE) from None

    @app.get(_PATH, response_model=ModelSelectionView)
    async def get_model_selection(request: Request, _: None = Depends(require_auth)):
        """Read approved choices and the effective Project Automation target."""
        return await serve(request)

    @app.put(_PATH, response_model=ModelSelectionView, responses={409: {"description": "Selection changed"}})
    async def put_model_selection(request: Request, payload: ModelSelectionUpdate, _: None = Depends(require_auth)):
        """Atomically update Project Automation without changing permissions or credentials."""
        return await serve(request, payload)
