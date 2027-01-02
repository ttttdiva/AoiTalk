"""成人向けチームに関する保存済み設定の移行。"""
from __future__ import annotations

from typing import Any

def migrate_specialty_config(jobs: dict) -> None:
    """廃止した構成員の指定と、一般の仕事に使う上限（``general_share``）を消す。"""
    teams = jobs.get("specialty_teams")
    nsfw = teams.get("nsfw") if isinstance(teams, dict) else None
    if not isinstance(nsfw, dict):
        return
    nsfw.pop("members", None)
    nsfw.pop("general_share", None)
