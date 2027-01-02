"""キャラ選択からシステムプロンプトを組み立てる。チャットと同じ組み立て関数を使う。

共有キャラクターの定義違い（通常版と U1 定義）は別の slug で登録されている。
どちらを使うかは画面で明示的に選び、記録の表示名にも残す。
"""

from __future__ import annotations

from typing import Any

from src.persona_slot import current as persona

PROMPT_ENGINES = ("classic", "vellium")
ENGINE_LABELS = {"classic": "通常（classic）", "vellium": "Vellium"}

# 版の組は ``<base>_general``（通常版）と ``<base>``（U1定義）。
_GENERAL_SUFFIX = "_general"
# U1定義を勧める base。ここに無い組は通常版を勧める。
_U1_RECOMMENDED = frozenset({"meika_hime"})


def variant_info(slug: str, slugs: set[str]) -> tuple[str, bool]:
    """``(定義の版の表示, この版を勧めるか)``。版の違いが無いキャラは ``("", True)``。"""
    general = slug.endswith(_GENERAL_SUFFIX)
    base = slug.removesuffix(_GENERAL_SUFFIX)
    if base not in slugs or base + _GENERAL_SUFFIX not in slugs:
        return "", True
    recommended = (base not in _U1_RECOMMENDED) == general
    return ("通常版" if general else "U1定義"), recommended


def character_label(name: str, slug: str, variant: str, shared: bool) -> str:
    """どの定義を使ったかが記録だけで分かる表示名。"""
    notes = [item for item in (variant, "共有版" if shared else "") if item]
    return f"{name}（{'・'.join(notes)}・{slug}）" if notes else f"{name}（{slug}）"


def build_system_prompt(card: dict[str, Any], engine: str) -> str:
    if engine == "vellium":
        from src.native_engine import native
        from src.services.character_engine.provider import vellium_card_fields
        from src.services.character_engine.store import encoded

        bound = vellium_card_fields(card, str(card.get("name") or ""), "rp")
        prompt = native().vellium_instructions(encoded(bound))
        return prompt + "\n\n" + persona().scene_direction()
    if engine != "classic":
        raise ValueError(f"未対応のプロンプト組み立てです: {engine}")
    return persona().instructions(
        {"name": card.get("name") or "", "_db_character": card}, {"character_type": "roleplay"}, None, None,
    ) or ""


async def load_character(slug: str) -> dict[str, Any]:
    """選択した slug そのもののカード。別名解決で違う版にすり替わらないことを確認する。"""
    from src.services.character_service import get_character_for_prompt

    card = await get_character_for_prompt(slug)
    if not isinstance(card, dict) or card.get("slug") != slug:
        raise ValueError(f"キャラクターが見つからないか、無効になっています: {slug}")
    if card.get("character_type", "roleplay") != "roleplay":
        raise ValueError(f"ロールプレイ用ではないキャラクターです: {slug}")
    return card


async def character_snapshot(slug: str) -> dict[str, Any]:
    """カードと、記録に残す素性。"""
    from src.services.character_service import list_characters

    card = await load_character(slug)
    slugs = {row["slug"] for row in await list_characters("roleplay", enabled_only=True)}
    variant, _ = variant_info(slug, slugs)
    shared_id = card.get("shared_character_id")
    return {
        "card": card,
        "record": {
            "slug": slug,
            "name": card.get("name") or slug,
            "id": str(card.get("id") or ""),
            "shared_character_id": str(shared_id) if shared_id else None,
            "shared_revision_id": str(card.get("shared_revision_id") or "") or None,
            "label": character_label(card.get("name") or slug, slug, variant, bool(shared_id)),
        },
    }


async def character_options() -> list[dict[str, Any]]:
    from src.services.character_service import list_characters

    rows = await list_characters("roleplay", enabled_only=True)
    slugs = {row["slug"] for row in rows}
    options = []
    for row in rows:
        variant, recommended = variant_info(row["slug"], slugs)
        shared = bool(row.get("shared_character_id"))
        snapshot = row.get("shared_profile_snapshot") or {}
        profile = snapshot.get("profile") if isinstance(snapshot, dict) else None
        name = (profile or {}).get("name") or row.get("name") or row["slug"]
        options.append({
            "slug": row["slug"],
            "name": name,
            "variant": variant,
            "recommended": recommended,
            "shared": shared,
            "label": character_label(name, row["slug"], variant, shared),
        })
    return sorted(options, key=lambda item: (item["name"], not item["recommended"], item["slug"]))
