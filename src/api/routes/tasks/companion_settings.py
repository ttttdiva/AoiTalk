"""Atomic room snapshots within the authenticated owner's settings."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from starlette.exceptions import HTTPException


def _json_size(value: dict) -> int:
    try:
        encoded = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        return len(encoded.encode("utf-8"))
    except (ValueError, RecursionError) as exc:
        raise HTTPException(422, "部屋の保存形式を確認してください。") from exc


@dataclass(frozen=True)
class RoomUpdate:
    room_id: str
    revision: int
    state: dict

    @classmethod
    def take(cls, patch: dict, owner: str) -> RoomUpdate | None:
        # Older clients echo the entire settings object. Never recursively
        # merge a stale room, or allow an echoed revision to overwrite ours.
        rooms = patch.pop("companion_rooms", None)
        if "expected_companion_owner" not in patch and "expected_companion_revision" not in patch:
            return None
        if patch.pop("expected_companion_owner", None) != owner:
            raise HTTPException(409, "利用者が切り替わりました。部屋を開き直してください。")
        revision = patch.pop("expected_companion_revision", None)
        if type(revision) is not int or revision < 0 or not isinstance(rooms, dict) or len(rooms) != 1:
            raise HTTPException(422, "保存する部屋と版を確認してください。")
        key, item = next(iter(rooms.items()))
        if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", key) or key in {
            "__proto__", "prototype", "constructor"
        }:
            raise HTTPException(422, "部屋の識別子を確認してください。")
        if not isinstance(item, dict) or set(item) != {"state"} or not isinstance(item["state"], dict):
            raise HTTPException(422, "部屋の保存形式を確認してください。")
        if _json_size(item["state"]) > 64 * 1024:
            raise HTTPException(413, "部屋の状態は64 KiB以内で保存してください。")
        return cls(key, revision, item["state"])

    def apply_locked(self, settings: dict) -> None:
        """Called after UserRepository has locked and read the latest row."""
        rooms = settings.get("companion_rooms", {})
        if not isinstance(rooms, dict):
            raise HTTPException(409, "部屋の保存状態を確認できません。")
        current = rooms.get(self.room_id, {"revision": 0})
        if not isinstance(current, dict) or current.get("revision") != self.revision:
            raise HTTPException(409, "他の端末で部屋が変更されました。再読み込みしてください。")
        updated = {**rooms, self.room_id: {"revision": self.revision + 1, "state": self.state}}
        if _json_size(updated) > 256 * 1024:
            raise HTTPException(413, "部屋全体の保存容量を超えています。")
        settings["companion_rooms"] = updated
