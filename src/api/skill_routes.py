"""
Skills API Routes

スキルの一覧取得・詳細・作成・更新・削除を提供する REST API。
"""
import logging
from typing import Any, Awaitable, Dict, Optional, List
from uuid import UUID

from src.api.operations import Operations, Depends
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse
from pydantic import BaseModel

logger = logging.getLogger(__name__)


class CreateSkillRequest(BaseModel):
    """スキル作成リクエスト"""
    name: str
    description: str
    prompt_template: str
    trigger_mode: str = "both"
    aliases: List[str] = []
    bound_tools: List[str] = []
    examples: List[str] = []
    tags: List[str] = []
    parameters: dict = {}


class UpdateSkillRequest(BaseModel):
    """スキル更新リクエスト"""
    description: Optional[str] = None
    prompt_template: Optional[str] = None
    trigger_mode: Optional[str] = None
    aliases: Optional[List[str]] = None
    bound_tools: Optional[List[str]] = None
    examples: Optional[List[str]] = None
    tags: Optional[List[str]] = None
    parameters: Optional[dict] = None


class UpdateSkillProposalRequest(BaseModel):
    proposed_content: Dict[str, Any]


class UpdateSkillSuggestionSettingsRequest(BaseModel):
    enabled: bool


def create_skill_router(require_auth, get_current_user=None) -> Operations:
    """スキルAPI ルーターを作成

    Args:
        require_auth: 認証依存関数

    Returns:
        APIRouter
    """
    router = Operations(prefix="/api/skills", tags=["skills"])

    # ``WebChatServer`` passes its bound ``_get_user_info_from_request`` method.
    # That method intentionally returns no principal in auth-disabled mode,
    # while the rest of the local runtime uses ``default_user``.  Detect only
    # that explicit server state; never treat an authenticated lookup failure
    # as the local administrator principal.
    auth_owner = (
        getattr(get_current_user, "__self__", None)
        if get_current_user is not None
        else None
    )
    auth_explicitly_disabled = getattr(auth_owner, "auth_enabled", None) is False

    async def authorize_project(request: Request, project_id: Optional[str]) -> None:
        """Validate membership before reading any project workspace files."""
        if not project_id:
            return
        try:
            UUID(project_id)
        except (ValueError, TypeError):
            raise HTTPException(status_code=404, detail="プロジェクトが見つかりません")
        user = None
        if get_current_user is not None:
            user = await get_current_user(request)
        if not user:
            state_user = getattr(request.state, "user", None)
            user = state_user if isinstance(state_user, dict) else None
        user_id = (user or {}).get("user_id") or (user or {}).get("id")
        if not user_id:
            raise HTTPException(status_code=403, detail="プロジェクトへのアクセス権がありません")
        from ..services.project_context import ProjectContextResolver
        context = await ProjectContextResolver().get_project_context(project_id, user_id=str(user_id))
        if context is None:
            # Do not reveal whether the project exists to a non-member.
            raise HTTPException(status_code=404, detail="プロジェクトが見つかりません")

    async def actor_id_for_request(request: Request) -> str:
        user = None
        if get_current_user is not None:
            user = await get_current_user(request)
        if not user:
            state_user = getattr(request.state, "user", None)
            user = state_user if isinstance(state_user, dict) else None
        actor_id = (user or {}).get("user_id") or (user or {}).get("id")
        if not actor_id and auth_explicitly_disabled:
            return "default_user"
        if not actor_id:
            raise HTTPException(status_code=401, detail="認証が必要です")
        return str(actor_id)

    async def load_own_skills(request: Request) -> Optional[str]:
        """本人専用スキルを読み込み、その所有者キーを返す。"""
        from ..services.user_skill_scope import skill_owner_key
        from ..skills.loader import load_user_skills

        try:
            owner = skill_owner_key(await actor_id_for_request(request))
        except HTTPException:
            return None
        if owner:
            load_user_skills(owner)
        return owner

    def suggestion_service():
        from ..services.skill_suggestion_service import get_skill_suggestion_service

        return get_skill_suggestion_service()

    async def suggestion_owner(request: Request) -> str:
        """頻出依頼のスキル提案を使える本人。会社版だけの機能で、個人版では存在しない扱いにする。"""
        from ..features import Features
        from ..services.user_skill_scope import skill_owner_key

        if not Features.is_enterprise():
            raise HTTPException(status_code=404, detail="Not Found")
        owner = skill_owner_key(await actor_id_for_request(request))
        if not owner:
            raise HTTPException(status_code=403, detail="このユーザーでは利用できません")
        return owner

    async def proposal_result(operation: Awaitable[dict[str, Any]]) -> JSONResponse:
        from ..services.skill_learning_service import (
            SkillLearningConflict,
            SkillLearningNotFound,
            SkillLearningStale,
            SkillLearningValidationError,
        )

        try:
            return JSONResponse(content={"success": True, "proposal": await operation})
        except SkillLearningStale as exc:
            raise HTTPException(
                status_code=409, detail={"message": str(exc), "proposal": exc.proposal}
            ) from exc
        except SkillLearningConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except SkillLearningValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except SkillLearningNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            logger.exception("Skill proposal operation failed")
            raise HTTPException(status_code=500, detail="Skill proposal operation failed") from exc

    def proposal_service():
        from ..services.skill_learning_service import SkillLearningService

        return SkillLearningService()

    @router.get("")
    async def list_skills(request: Request, project_id: Optional[str] = None, _=Depends(require_auth)):
        """全スキル一覧を取得"""
        try:
            await authorize_project(request, project_id)
            from ..skills.registry import get_skill_registry
            from ..skills.loader import load_project_skills
            registry = get_skill_registry()
            if project_id:
                load_project_skills(project_id)
            owner = await load_own_skills(request)
            skills = [s.to_dict() for s in registry.get_all(project_id, user_id=owner)]
            return JSONResponse(content={"success": True, "skills": skills})
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"スキル一覧取得エラー: {e}")
            raise HTTPException(status_code=500, detail=str(e))

    @router.get("/proposals")
    async def list_skill_proposals(request: Request, limit: int = 100, _=Depends(require_auth)):
        owner = await suggestion_owner(request)
        try:
            proposals = await proposal_service().list_proposals(actor_id=owner, limit=limit)
        except Exception as exc:
            logger.exception("Skill proposal list failed")
            raise HTTPException(status_code=500, detail="提案を取得できません") from exc
        return JSONResponse(content={"success": True, "proposals": proposals})

    @router.put("/proposals/{proposal_id}")
    async def revise_skill_proposal(
        proposal_id: str,
        req: UpdateSkillProposalRequest,
        request: Request,
        _=Depends(require_auth),
    ):
        owner = await suggestion_owner(request)
        return await proposal_result(proposal_service().revise_proposal(
            proposal_id, actor_id=owner, proposed_content=req.proposed_content
        ))

    @router.post("/proposals/{proposal_id}/apply")
    async def apply_skill_proposal(proposal_id: str, request: Request, _=Depends(require_auth)):
        owner = await suggestion_owner(request)
        return await proposal_result(proposal_service().apply_proposal(proposal_id, actor_id=owner))

    @router.post("/proposals/{proposal_id}/reject")
    async def reject_skill_proposal(proposal_id: str, request: Request, _=Depends(require_auth)):
        owner = await suggestion_owner(request)
        return await proposal_result(proposal_service().reject_proposal(proposal_id, actor_id=owner))

    @router.post("/proposals/{proposal_id}/rollback")
    async def rollback_skill_proposal(proposal_id: str, request: Request, _=Depends(require_auth)):
        owner = await suggestion_owner(request)
        return await proposal_result(proposal_service().rollback_proposal(proposal_id, actor_id=owner))

    @router.get("/suggestions")
    async def get_skill_suggestion_status(request: Request, _=Depends(require_auth)):
        """本人の頻出依頼の検知の設定と最後の結果"""
        owner = await suggestion_owner(request)
        try:
            status = await suggestion_service().status(owner)
        except Exception as exc:
            logger.exception("Skill suggestion status failed")
            raise HTTPException(status_code=500, detail="検知の状態を取得できません") from exc
        return JSONResponse(content={"success": True, "status": status})

    @router.put("/suggestions/settings")
    async def update_skill_suggestion_settings(
        req: UpdateSkillSuggestionSettingsRequest,
        request: Request,
        _=Depends(require_auth),
    ):
        owner = await suggestion_owner(request)
        try:
            status = await suggestion_service().set_enabled(owner, req.enabled)
        except Exception as exc:
            logger.exception("Skill suggestion settings update failed")
            raise HTTPException(status_code=500, detail="検知の設定を保存できません") from exc
        return JSONResponse(content={"success": True, "status": status})

    @router.post("/suggestions/scan")
    async def scan_skill_suggestions(request: Request, _=Depends(require_auth)):
        """本人の依頼だけを今すぐ確認する。結果は状態の取得で確認する。"""
        owner = await suggestion_owner(request)
        started = suggestion_service().start_scan(owner)
        return JSONResponse(content={"success": True, "started": started}, status_code=202)

    @router.get("/{name}")
    async def get_skill(name: str, request: Request, project_id: Optional[str] = None, _=Depends(require_auth)):
        """スキル詳細を取得"""
        try:
            await authorize_project(request, project_id)
            from ..skills.registry import get_skill_registry
            from ..skills.loader import load_project_skills
            registry = get_skill_registry()
            if project_id:
                load_project_skills(project_id)
            owner = await load_own_skills(request)
            skill = registry.get_by_alias(name, project_id, user_id=owner) or registry.get(
                name, project_id, user_id=owner
            )
            if not skill:
                raise HTTPException(status_code=404, detail=f"スキル '{name}' が見つかりません")
            return JSONResponse(content={"success": True, "skill": skill.to_dict()})
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"スキル取得エラー: {e}")
            raise HTTPException(status_code=500, detail=str(e))

    @router.post("")
    async def create_skill(req: CreateSkillRequest, request: Request, _=Depends(require_auth)):
        """新しいスキルを作成"""
        try:
            from ..skills.models import SkillDefinition, SkillTriggerMode
            from ..skills.registry import get_skill_registry, register_skill
            from ..skills.loader import save_skill_to_yaml

            registry = get_skill_registry()
            if req.name in registry:
                raise HTTPException(status_code=409, detail=f"スキル '{req.name}' は既に存在します")

            try:
                trigger_mode = SkillTriggerMode(req.trigger_mode)
            except ValueError:
                trigger_mode = SkillTriggerMode.BOTH

            skill = SkillDefinition(
                name=req.name,
                description=req.description,
                prompt_template=req.prompt_template,
                trigger_mode=trigger_mode,
                aliases=req.aliases,
                bound_tools=req.bound_tools,
                examples=req.examples,
                tags=req.tags,
                parameters=req.parameters,
            )

            if not save_skill_to_yaml(skill):
                raise HTTPException(status_code=500, detail="YAML保存に失敗しました")

            register_skill(skill)
            return JSONResponse(content={"success": True, "skill": skill.to_dict()}, status_code=201)
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"スキル作成エラー: {e}")
            raise HTTPException(status_code=500, detail=str(e))

    @router.put("/{name}")
    async def update_skill(name: str, req: UpdateSkillRequest, request: Request, _=Depends(require_auth)):
        """スキルを更新"""
        try:
            from ..skills.models import SkillTriggerMode
            from ..skills.registry import get_skill_registry, register_skill
            from ..skills.loader import save_skill_to_yaml

            registry = get_skill_registry()
            skill = registry.get(name)
            if not skill:
                raise HTTPException(status_code=404, detail=f"スキル '{name}' が見つかりません")

            # 提供されたフィールドのみ更新
            if req.description is not None:
                skill.description = req.description
            if req.prompt_template is not None:
                skill.prompt_template = req.prompt_template
            if req.trigger_mode is not None:
                try:
                    skill.trigger_mode = SkillTriggerMode(req.trigger_mode)
                except ValueError:
                    pass
            if req.aliases is not None:
                skill.aliases = req.aliases
            if req.bound_tools is not None:
                skill.bound_tools = req.bound_tools
            if req.examples is not None:
                skill.examples = req.examples
            if req.tags is not None:
                skill.tags = req.tags
            if req.parameters is not None:
                skill.parameters = req.parameters

            if not save_skill_to_yaml(skill):
                raise HTTPException(status_code=500, detail="YAML保存に失敗しました")

            # レジストリ再登録（エイリアス更新のため）
            registry.unregister(name)
            register_skill(skill)
            return JSONResponse(content={"success": True, "skill": skill.to_dict()})
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"スキル更新エラー: {e}")
            raise HTTPException(status_code=500, detail=str(e))

    @router.delete("/{name}")
    async def delete_skill(name: str, request: Request, _=Depends(require_auth)):
        """スキルを削除"""
        try:
            from ..skills.registry import get_skill_registry
            from ..skills.loader import delete_skill_yaml

            registry = get_skill_registry()
            if name not in registry:
                raise HTTPException(status_code=404, detail=f"スキル '{name}' が見つかりません")

            if not delete_skill_yaml(name):
                raise HTTPException(status_code=500, detail="YAML削除に失敗しました")

            # Durable deletion succeeded before changing the live registry.
            registry.unregister(name)
            return JSONResponse(content={"success": True, "message": f"スキル '{name}' を削除しました"})
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"スキル削除エラー: {e}")
            raise HTTPException(status_code=500, detail=str(e))

    @router.post("/{name}/test")
    async def test_skill(name: str, request: Request, project_id: Optional[str] = None, _=Depends(require_auth)):
        """スキルのプロンプトテンプレートをテストレンダリング"""
        try:
            await authorize_project(request, project_id)
            from ..skills.registry import get_skill_registry

            from ..skills.loader import load_project_skills
            registry = get_skill_registry()
            if project_id:
                load_project_skills(project_id)
            owner = await load_own_skills(request)
            skill = registry.get_by_alias(name, project_id, user_id=owner) or registry.get(
                name, project_id, user_id=owner
            )
            if not skill:
                raise HTTPException(status_code=404, detail=f"スキル '{name}' が見つかりません")

            body = await request.json()
            input_text = body.get("input", "テスト入力")
            params = body.get("parameters", {})

            rendered = skill.render_prompt(input_text, **params)
            return JSONResponse(content={"success": True, "rendered": rendered})
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"スキルテストエラー: {e}")
            raise HTTPException(status_code=500, detail=str(e))

    return router
