"""Owner and participating-window tools. Only HTTP crosses the Plugin/runtime boundary."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any
from uuid import UUID, uuid4

import httpx

from . import aoitalk, aoitalk_auth

ROOT = "/api/aoidots"
PATH = ROOT + "/chats"
TIMEOUT = httpx.Timeout(40.0, connect=5.0, write=5.0, pool=5.0)
_UNCERTAIN = {"request_timeout", "connection_error", "invalid_response", "server_error"}


def _fields(**values: Any) -> dict[str, Any]:
    return {key: str(value) if isinstance(value, UUID) else value for key, value in values.items() if value is not None}


def _pick(item: dict[str, Any], *keys: str) -> dict[str, Any]:
    return {key: item[key] for key in keys if item.get(key)}


def _line(item: dict[str, Any]) -> dict[str, Any]:
    if item.get("local") is not False or item.get("unavailable"):
        return _pick(item, "id", "status", "local", "unavailable")
    return _pick(item, "id", "title", "status", "line", "task_id", "asks", "updated_at", "error")


def _message(item: dict[str, Any]) -> dict[str, Any]:
    return _pick(item, "id", "at", "by", "handle", "kind", "text", "refs", "reply_to", "attachments", "made", "decision_id")


def _rows(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(row, dict) for row in value)


def _batch(data: dict[str, Any]) -> bool:
    messages = data.get("messages")
    if not isinstance(messages, list) or not isinstance(data.get("more"), bool):
        return False
    if not messages:
        return not data["more"] and data.get("receipt") is None
    try:
        UUID(str(data.get("receipt")))
    except ValueError:
        return False
    return all(isinstance(m, dict) and m.get("id") and m.get("by") and isinstance(m.get("text"), str) for m in messages)


async def _call(method: str, path: str, *, valid: Callable[[dict[str, Any]], bool],
                operation_id: UUID | None = None, base: str = PATH, **kwargs: Any) -> dict[str, Any]:
    submitted = False
    try:
        async with aoitalk_auth.client_for(
            aoitalk.Client, aoitalk.load_settings(), lambda client: client.login(), lambda exc: exc,
            lambda exc: isinstance(exc, aoitalk.ClipError) and exc.http_status == 401,
        ) as client:
            submitted = method == "POST"
            data = await client.request(method, base + path, timeout=TIMEOUT, **kwargs)
        if not valid(data):
            raise aoitalk.ClipError("invalid_response")
        return {"ok": True, **_fields(operation_id=operation_id), **data}
    except aoitalk.ClipError as exc:
        failed = _fields(ok=False, error=exc.code, http_status=exc.http_status, operation_id=operation_id,
                         retry_after_seconds=exc.retry_after, local_cooldown_seconds=exc.local_hold)
        failed["next_step"] = str(exc)
        if submitted and exc.code in _UNCERTAIN:
            failed.update(submission_uncertain=True, next_step="結果は未確定です。同じ番号と引数で呼び直してください。"
                          if operation_id else "結果は未確定です。チャットを読み直して確認してください。")
        elif exc.http_status == 409:
            failed["next_step"] = "チャットの状態と宛先を aoitalk_chats_read で確認してください。"
        elif exc.http_status == 404:
            failed["next_step"] = "aoitalk_chats_list でチャットを確認し、窓からの操作には参加時の window_id を使ってください。"
        return failed


async def aoitalk_chats_start(operation_id: UUID, text: str = "", task_id: UUID | None = None, title: str | None = None,
                              project_id: UUID | None = None, folder: str | None = None, assignee: str | None = None,
                              model: str | None = None, refs: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """本人が依頼した仕事を新しいチャットで始めます。原文と条件を text に、既存タスクなら task_id を指定します。
    短い質問やこの窓で進める作業には使いません。担当指定は本人が望んだときだけ。再送は同じ operation_id と同じ内容で。
    """
    body = _fields(client_message_id=operation_id, text=text, task_id=task_id, title=title, project_id=project_id,
                   folder=folder, assignee=assignee, model=model, refs=refs)
    data = await _call("POST", "", operation_id=operation_id, valid=lambda d: bool(d.get("id")), json=body)
    if not data["ok"]:
        return data
    return {"ok": True, "operation_id": str(operation_id), "chat": _line(data), "next_step": "進み具合は aoitalk_chats_read で読めます。"}


async def aoitalk_chats_list(status: str | None = None, q: str = "", task_id: UUID | None = None, project_id: UUID | None = None,
                             before: str | None = None, limit: int = 20) -> dict[str, Any]:
    """仕事のチャットを探します。q は検索語、status は状態をカンマ区切りで指定できます。通常の会話は含みません。"""
    data = await _call("GET", "", valid=lambda d: _rows(d.get("chats")),
                       params=_fields(status=status, q=q, task_id=task_id, project_id=project_id, before=before, limit=limit))
    if data["ok"]:
        data["chats"] = [_line(item) for item in data["chats"]]
        data["next_step"] = "id を chat に指定して aoitalk_chats_read で読めます。" if data["chats"] else "該当するチャットはありません。"
    return data


async def _detail(chat: UUID) -> dict[str, Any]:
    detail = await _call("GET", f"/{chat}", valid=lambda d: d.get("local") is True or (
        d.get("local") is False and all(_rows(d.get(k)) for k in ("members_full", "decisions", "asks_open"))))
    if not detail["ok"]:
        return detail
    if detail.get("unavailable"):
        return {"ok": False, "error": "unavailable", "next_step": "この会話は開けません。AoiTalkの画面で確認してください。"}
    if detail.get("local"):
        return {"ok": False, "error": "local_only", "next_step": "このPCの中だけで進める仕事はAoiTalkの画面で確認してください。"}
    return detail


async def aoitalk_chats_read(chat: UUID, before: UUID | None = None, after: UUID | None = None, limit: int = 10) -> dict[str, Any]:
    """参加せずに担当、決まったこと、質問と最近の発言を読みます。前後を読むには発言の id を before または after に。"""
    detail = await _detail(chat)
    if not detail["ok"]:
        return detail
    data = await _call("GET", f"/{chat}/messages", valid=lambda d: _rows(d.get("messages")),
                       params=_fields(before=before, after=after, limit=limit))
    if data["ok"]:
        data.update(chat=_line(detail), members=[_pick(m, "id", "handle", "lead", "state", "purpose", "folder")
                                                 for m in detail["members_full"]],
                    decisions=detail["decisions"], asks=detail["asks_open"], messages=[_message(m) for m in data["messages"]],
                    next_step="この窓で一緒に作業するときは aoitalk_chat_join で参加してください。")
    return data


async def aoitalk_chats_say(chat: UUID, operation_id: UUID, text: str, to: list[str] | None = None,
                            reply_to: UUID | None = None, refs: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """本人の指示や返事を本人として伝えます。to は担当の id。終了後も続きます。この窓自身の発言には aoitalk_chat_say を使います。"""
    body = _fields(client_message_id=operation_id, text=text, to=to, reply_to=reply_to, refs=refs)
    data = await _call("POST", f"/{chat}/messages", operation_id=operation_id, valid=lambda d: bool(d.get("id")), json=body)
    if not data["ok"]:
        return data
    return {"ok": True, "operation_id": str(operation_id), "message_id": data["id"], "next_step": "返事は aoitalk_chats_read で読めます。"}


async def aoitalk_chats_stop(chat: UUID, operation_id: UUID) -> dict[str, Any]:
    """本人がチャット全体の停止を求めたときに全員を止めます。この窓だけ抜けるときは aoitalk_chat_leave を使います。"""
    data = await _call("POST", f"/{chat}/stop", operation_id=operation_id, valid=lambda d: bool(d.get("status")),
                       params=_fields(operation_id=operation_id))
    if not data["ok"]:
        return data
    if data["status"] != "cancelled":
        return {"ok": False, "operation_id": str(operation_id), "error": "stop_unconfirmed", "chat": _line(data),
                "next_step": "停止を確認できません。再開済みの可能性があります。aoitalk_chats_read で確認してください。"}
    return {"ok": True, "operation_id": str(operation_id), "chat": _line(data), "next_step": "本人の次の発言で続きます。"}


async def _window(chat: UUID, window_id: UUID, action: str, operation_id: UUID | None, hint: str, **values: Any) -> dict[str, Any]:
    data = await _call("POST", f"/{chat}/windows/{window_id}/{action}", operation_id=operation_id,
                       valid=_batch if action == "wait" else lambda d: d.get("window_id") == str(window_id),
                       json=_fields(operation_id=operation_id, **values))
    if data["ok"]:
        data["next_step"] = hint
    return data


async def aoitalk_chat_join(chat: UUID, name: str, operation_id: UUID, window_id: UUID | None = None) -> dict[str, Any]:
    """このPCで本人が開いた Claude Code や Codex の窓から一緒に作業するときに参加します。読むだけなら aoitalk_chats_read で十分です。
    name は希望の呼び名。初回は window_id を省き、再参加には返された window_id を使います。作業フォルダは変わりません。
    """
    return await _window(chat, window_id or operation_id, "join", operation_id, "window_id を控え、aoitalk_chat_wait で呼びかけを待てます。", name=name)


async def aoitalk_chat_wait(chat: UUID, window_id: UUID, receipt: UUID | None = None, seconds: int = 20) -> dict[str, Any]:
    """参加中のこの窓宛ての発言を最大30秒待ち、未読をまとめて読みます。受け取った receipt を次の wait に渡すとその分だけ既読になります。
    切断時は同じ引数で再送。空なら再び待てます。seconds=0 なら待たずに確認します。
    """
    data = await _window(chat, window_id, "wait", None, "続けて待つには同じ窓で aoitalk_chat_wait を呼んでください。", receipt=receipt, seconds=seconds)
    if data["ok"] and data["messages"]:
        data["messages"] = [_message(m) for m in data["messages"]]
        data["next_step"] = "次の aoitalk_chat_wait に receipt を渡してください。" + ("残りの未読があります。" if data["more"] else "")
    return data


async def aoitalk_chat_say(chat: UUID, window_id: UUID, operation_id: UUID, text: str, to: list[str] | None = None,
                           refs: list[dict[str, Any]] | None = None, reply_to: UUID | None = None) -> dict[str, Any]:
    """参加中の窓として伝えます。to は担当の名前か id。本文の @名前 でも呼べます。refs の例は [{"kind":"file","label":"設定","path":"config.py","line":8}]。"""
    return await _window(chat, window_id, "say", operation_id, "返事は aoitalk_chat_wait で受け取れます。",
                         text=text, to=to, refs=refs, reply_to=reply_to)


async def aoitalk_chat_decide(chat: UUID, window_id: UUID, operation_id: UUID, text: str,
                              refs: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """この窓から合意済みの内容を「決まったこと」に残します。提案や質問には aoitalk_chat_say を使ってください。"""
    return await _window(chat, window_id, "decide", operation_id, "決まったことは aoitalk_chats_read で確認できます。", text=text, refs=refs)


async def aoitalk_chat_leave(chat: UUID, window_id: UUID, operation_id: UUID) -> dict[str, Any]:
    """この窓だけ退出します。ほかの担当の作業は続きます。窓のフォルダや未読は消しません。"""
    return await _window(chat, window_id, "leave", operation_id, "再参加には同じ window_id と新しい operation_id を使ってください。")


def _card(row: dict[str, Any]) -> dict[str, Any]:
    """The public MCP card identity is distinct from the chat it opens."""
    card = {"id": row["card_id"], "chat_id": row["id"], "status": row["status"]}
    if row.get("unavailable"):
        return {**card, "unavailable": True}
    if row.get("local") is not False:
        return {**card, "local": True}
    card.update(_pick(row, "title", "source", "task_id", "project_id", "created_at", "finished_at", "error", "folder", "branch"))
    if row.get("line"):
        card["note"] = row["line"]
    if row.get("members") and _rows(row["members"]):
        card["worker"] = row["members"][0].get("handle")
    if _rows(row.get("members_full")):
        lead: dict[str, Any] = next((m for m in row["members_full"] if m.get("lead")), {})
        card.update(_pick(lead, "model", "purpose", "chosen_by", "started_at"))
        card["doing"] = [m["doing"] for m in row["members_full"] if m.get("doing")]
    return card


def _has_card(row: dict[str, Any]) -> bool:
    return all(row.get(key) for key in ("id", "card_id", "status"))


async def aoitalk_kanban_add(task_id: UUID | None = None, title: str = "", body: str = "", request_id: str = "",
                             project_id: UUID | None = None, folder: str | None = None,
                             assignee: str | None = None) -> dict[str, Any]:
    """タスクの仕事をチャットで始めます。新規は title、本人の依頼と条件を含む body、再送しても変えない request_id を指定します。"""
    key = request_id.strip()
    if not task_id and not (title.strip() and body.strip() and key):
        return {"ok": False, "error": "invalid_input", "next_step": "task_id または title・body・request_id を指定してください。"}
    data = await _call("POST", "", valid=_has_card, json=_fields(
        client_message_id=key or uuid4(), task_id=task_id, title=title or None, text=body, project_id=project_id,
        folder=folder, assignee=assignee))
    return {"ok": True, "card": _card(data)} if data["ok"] else data


async def aoitalk_kanban_list(task_id: UUID | None = None, ended: int = 20) -> dict[str, Any]:
    """進行中と終了した仕事をカンバンに並べます。ended は最近終了した仕事の件数です。"""
    count = max(0, min(200, ended))
    data = await _call("GET", "", valid=lambda d: _rows(d.get("chats")) and all(map(_has_card, d["chats"])),
                       params=_fields(task_id=task_id, limit=max(1, count)))
    if not data["ok"]:
        return data
    settings = await _call("GET", "/kanban", base=ROOT, valid=lambda d: isinstance(d.get("paused"), bool))
    if not settings["ok"]:
        return settings
    board = {key: settings[key] for key in ("can_update", "paused", "max_concurrent", "max_concurrent_limit") if key in settings}
    board["cards"] = [_card(row) for row in data["chats"] if count or row["status"] in ("queued", "running", "blocked")]
    return {"ok": True, "kanban": board}


async def aoitalk_kanban_show(card_id: UUID) -> dict[str, Any]:
    """仕事の依頼、進み具合、質問と結果を読みます。移行前の番号でも開けます。"""
    detail = await _detail(card_id)
    if not detail["ok"]:
        return detail
    if not _has_card(detail):
        return {"ok": False, "error": "invalid_response"}
    card = _card(detail)
    card["asks"] = detail["asks_open"]
    seen = set()
    before = None
    while True:
        page = await _call("GET", f"/{card_id}/messages", valid=lambda d: _rows(d.get("messages"))
                           and all(isinstance(msg.get("text"), str) for msg in d["messages"]),
                           params=_fields(before=before, limit=60))
        if not page["ok"]:
            return page
        for msg in reversed(page["messages"]):
            if msg.get("kind") == "say":
                if msg.get("by") == "owner":
                    card["body"] = msg["text"]
                else:
                    card.setdefault("summary", msg["text"])
        if not page.get("more_before"):
            return {"ok": True, "card": card}
        cursor = page["messages"][0].get("id") if page["messages"] else None
        if not isinstance(cursor, str) or not cursor or cursor in seen:
            return {"ok": False, "error": "invalid_response"}
        seen.add(cursor)
        before = cursor


async def aoitalk_kanban_answer(card_id: UUID, text: str = "", ask_id: UUID | None = None, choice: str | None = None) -> dict[str, Any]:
    """本人の返事を伝えます。複数の質問があるときは ask_id、許可の質問には本人が選んだ choice の番号を指定します。失敗時は再開します。"""
    detail = await _detail(card_id)
    if not detail["ok"]:
        return detail
    if not _has_card(detail):
        return {"ok": False, "error": "invalid_response"}
    if detail["asks_open"] or ask_id or choice:
        asks = [item for item in detail["asks_open"] if not ask_id or item.get("id") == str(ask_id)]
        if len(asks) != 1:
            return {"ok": False, "error": "conflict", "next_step": "aoitalk_kanban_show で質問を確認し、ask_id を指定してください。"}
        ask, = asks
        try:
            target = UUID(str(ask.get("id")))
        except ValueError:
            return {"ok": False, "error": "invalid_response"}
        if not isinstance(ask.get("version"), int):
            return {"ok": False, "error": "invalid_response"}
        result = await _call("POST", f"/asks/{target}/answer", base=ROOT,
                             valid=lambda d: d.get("id") == ask["id"] and d.get("state") == "answered",
                             json=_fields(version=ask["version"], text=text, choice=choice))
    elif detail["status"] in ("failed", "blocked"):
        if text.strip():
            result = await _call("POST", f"/{card_id}/messages", valid=lambda d: bool(d.get("id")),
                                 json=_fields(text=text, client_message_id=uuid4()))
        else:
            result = await _call("POST", f"/{card_id}/again", valid=_has_card)
            return {"ok": True, "card": _card(result)} if result["ok"] else result
    else:
        return {"ok": False, "error": "conflict", "next_step": "このチャットは返事や再開を待っていません。"}
    if not result["ok"]:
        return result
    updated = await _call("GET", f"/{card_id}", valid=_has_card)
    if not updated["ok"]:
        updated["next_step"] = "返事を受け付けました。最新の状態は aoitalk_kanban_show で確認してください。"
        updated["accepted"] = True
        return updated
    return {"ok": True, "card": _card(updated)}


async def aoitalk_kanban_cancel(card_id: UUID) -> dict[str, Any]:
    """仕事のチャットを止めます。完了済みの結果はそのまま残ります。"""
    data = await _call("POST", f"/{card_id}/stop", valid=_has_card)
    return {"ok": True, "card": _card(data)} if data["ok"] else data


TOOLS = [aoitalk_chats_start, aoitalk_chats_list, aoitalk_chats_read, aoitalk_chats_say, aoitalk_chats_stop,
         aoitalk_chat_join, aoitalk_chat_wait, aoitalk_chat_say, aoitalk_chat_decide, aoitalk_chat_leave,
         aoitalk_kanban_add, aoitalk_kanban_list, aoitalk_kanban_show, aoitalk_kanban_answer, aoitalk_kanban_cancel]
READ_ONLY_TOOLS = {aoitalk_chats_list, aoitalk_chats_read, aoitalk_kanban_list, aoitalk_kanban_show}
NON_IDEMPOTENT_TOOLS = {aoitalk_kanban_add, aoitalk_kanban_answer, aoitalk_kanban_cancel}
