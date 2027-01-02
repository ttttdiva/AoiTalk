"""What came of a chat, its versions, and the changes that went live."""
from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from datetime import datetime
import hashlib
import io
import logging
import mimetypes
from pathlib import Path
import re
import subprocess
from types import SimpleNamespace
from typing import Any
from urllib.parse import quote, unquote, urlsplit
import uuid
from weakref import WeakValueDictionary

import httpx
from sqlalchemy import func, select, tuple_
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.responses import Response

from src.api.schemas import chats as shapes
from src.memory.models import ChatMade, ChatMember, ChatTurn, ConversationMessage, KanbanCard
from .. import card_landing, card_worktree
from ..native_code_bundle_io import MAX_ARTIFACT_BYTES
from . import day, diffs, shape, store
from .store import Chat

logger = logging.getLogger(__name__)


def _tree(chat: Chat, member: ChatMember) -> dict[str, Any]:
    return member.worktree or chat.card.worktree or {}


def _folder(chat: Chat, member: ChatMember) -> Path | None:
    folder = member.folder or _tree(chat, member).get("folder") or chat.card.folder
    return Path(folder).resolve() if folder else None


def _key(chat: Chat, member: ChatMember) -> str:
    return "diff" if _tree(chat, member) == (chat.card.worktree or {}) else f"diff:{member.id}"


async def before_turn(chat: Chat, member: ChatMember) -> dict[str, Any]:
    folder = _folder(chat, member)
    if member.writes is False or not folder or not folder.is_dir():
        return {}
    return await asyncio.to_thread(diffs.snapshot, folder, _tree(chat, member))


def apart(chat: Chat, member: ChatMember) -> bool:
    """Whether this member works in a checkout of their own, which has to come together with the card's."""
    tree = member.worktree or {}
    return bool(chat.card.worktree and tree.get("branch") and tree != chat.card.worktree)


async def join(server: Any, chat: Chat, member: ChatMember, message: ConversationMessage | None = None) -> tuple[str, str]:
    """Bring it together, as this member's change to the chat's one diff."""
    tree, card = member.worktree, chat.card.worktree
    before = await asyncio.to_thread(diffs.snapshot, Path(card["folder"]), card)
    problem = await asyncio.to_thread(card_worktree.join, tree, card)
    if not problem[0]:
        after = await asyncio.to_thread(diffs.snapshot, Path(card["folder"]), card)
        if after["tree"] != before["tree"]:
            await _record_diff(server, chat, SimpleNamespace(id=member.id, worktree=None), message, before, after)
    return problem


async def _last(db, chat, key):
    return await db.scalar(select(ChatMade).where(ChatMade.chat_id == chat.id, ChatMade.key == key)
                           .order_by(ChatMade.version.desc()).limit(1))


async def _lock(db, chat):
    card = await db.scalar(select(KanbanCard).where(KanbanCard.chat_id == chat.id, KanbanCard.owner_id == chat.card.owner_id,
                                                  KanbanCard.folded_into.is_(None)).with_for_update())
    if not card:
        raise LookupError("チャットが見つかりません")
    return card


def _new(db, chat, member, message, kind, key, title, data, last, unsure=""):
    ident = uuid.uuid4()
    if kind == "screen" and "source" in data:
        data = {**data, "url": f"/api/aoidots/made/{ident}/content"}
    row = ChatMade(id=ident, owner_id=chat.card.owner_id, chat_id=chat.id, member_id=member.id,
                   message_id=message.id if message else None, kind=kind, key=key,
                   version=last.version + 1 if last else 1, title=title[:255], data=data, unsure=unsure or None)
    db.add(row)
    return row


def _revision(chat, member, before, after, last):
    repo, tree = after["repository"], after["tree"]
    previous = last.data if last else {}
    base = before.get("base") or after["base"]
    parent = previous.get("head", base)
    original = card_worktree._git(repo, "rev-parse", f"{parent}^{{tree}}")
    if tree == original or tree == before.get("tree"):
        return None
    if last and last.landed:
        landed = last.landed["commits"][1]
        merged = card_worktree._git(repo, "rev-parse", f"{landed}^{{tree}}")
        if tree == merged:
            return None
        if after["checkout"] == landed:
            before = {"tree": merged}
    # A new checkout can start with changes by other people. Do not blame
    # those changes on the first person to write in the new checkout.
    start = before.get("tree", original)
    if start != original:
        parent = diffs.commit(repo, start, parent, "")
    head = diffs.commit(repo, tree, parent, str(member.id))
    authors = dict(previous.get("authors", {}))
    changed = diffs.changes(repo, parent, head)
    for item in changed:
        authors[item.path] = str(member.id)
    files = changed if parent == base else diffs.changes(repo, base, head)
    n = last.version + 1 if last else 1
    prefix = f"refs/aoitalk/made/{chat.id}"
    if _key(chat, member) != "diff":
        prefix += f"/{member.id}"
    card_worktree._git(repo, "update-ref", f"{prefix}/{n}", head)
    return {"repository": repo, "base": base, "head": head, "authors": authors, "files": len(files),
            "added": sum(item.added for item in files), "removed": sum(item.removed for item in files),
            "summary": "、".join(item.path for item in files[:5])}


async def _save(server, db, owner, rows, chat=None):
    """With ``chat``, the message that a row came with is told again, now with that row."""
    await db.flush()
    made = await shape.made(db, rows)
    told = {row.message_id for row in rows if row.message_id} if chat else ()
    told = await shape.messages(db, chat, (await db.scalars(select(ConversationMessage).where(
        ConversationMessage.id.in_(told)))).all()) if told else []
    await db.commit()
    if made:
        await store.publish(server, owner, *(shapes.event("chat.made", chat_id=item.chat_id, made=item) for item in made),
                            *(shapes.event("chat.message", chat_id=str(chat.id), message=item) for item in told))
    return made


async def _record_diff(server, chat, member, message, before, after, *, landing=False):
    key = _key(chat, member)
    async with await server._db_manager.get_session() as db:
        # Serialize versions of this diff without blocking unrelated writes to the chat.
        await db.execute(select(func.pg_advisory_xact_lock(func.hashtext(f"aoitalk.diff:{chat.id}:{key}"))))
        last = await _last(db, chat, key)
        data = await asyncio.to_thread(_revision, chat, member, before, after, last)
        # A filtered snapshot can be unchanged even though Git has a new commit.
        # Keep the visible revision filtered and give the landing its own receipt.
        if landing and not data and (not last or last.landed and last.landed["commits"][1] != after["checkout"]):
            data = dict(last.data) if last else {
                "repository": after["repository"], "base": after["base"], "head": after["base"],
                "authors": {}, "files": 0, "added": 0, "removed": 0, "summary": "",
            }
        await _lock(db, chat)
        if not data:
            if last and message and not last.message_id and last.member_id == member.id:
                last.message_id = message.id
                await _save(server, db, chat.card.owner_id, [last], chat)
            return last
        row = _new(db, chat, member, message, "diff", key, "作業の差分", data, last)
        await _save(server, db, chat.card.owner_id, [row], chat)
        return row


def _attachment(root: Path, owner, body: bytes, name: str) -> dict[str, Any]:
    from ...tools.file_explorer.file_explorer_service import upload_file_stream, workspace_root_context

    if len(body) > MAX_ARTIFACT_BYTES:
        raise ValueError("保存できる大きさを超えています")
    digest = hashlib.sha256(body).hexdigest()
    directory = f"_users/user_{owner}/attachments"
    filename = f"chat-{digest}{Path(name).suffix.lower()}"
    with workspace_root_context(root):
        result = upload_file_stream(directory, filename, io.BytesIO(body), allow_overwrite=False)
        if not result.get("success") and result.get("code") != "already_exists":
            raise ValueError("添付ファイルを保存できませんでした")
    saved = {"saved": filename, "digest": digest, "size": len(body)}
    if not result.get("success"):
        _read(root, owner, saved)
    return saved


def _read(root, owner, data):
    name = data.get("saved", "")
    if not name or Path(name).name != name:
        raise LookupError("保存したファイルがありません")
    file = diffs.local(Path(root).resolve(), f"_users/user_{owner}/attachments/{name}")
    body = file.read_bytes()
    if hashlib.sha256(body).hexdigest() != data["digest"]:
        raise LookupError("保存したファイルが変わっています")
    return body


async def _screen(url: str) -> tuple[bytes, bytes | None]:
    """Fetch only this origin, without credentials, proxy, redirects or a live relay."""
    from ..local_browser.broker import managed_browser_endpoint

    origin = urlsplit(url).netloc
    remaining = MAX_ARTIFACT_BYTES

    async def fetch(target):
        nonlocal remaining
        async with client.stream("GET", target) as response:
            response.raise_for_status()
            body = bytearray()
            async for block in response.aiter_bytes():
                remaining -= len(block)
                if remaining < 0:
                    raise ValueError("画面の保存容量を超えました")
                body.extend(block)
            return bytes(body), response.headers.get("content-type", "")

    async def route_request(route):
        request = route.request
        part = urlsplit(request.url)
        if request.method != "GET" or part.scheme != "http" or part.netloc != origin:
            return await route.abort()
        try:
            data, mime = (html, content_type) if request.url == url else await fetch(request.url)
        except (ValueError, httpx.HTTPError):
            return await route.abort()
        await route.fulfill(body=data, content_type=mime, headers={"Content-Security-Policy":
                            "default-src 'self' data: blob: 'unsafe-inline' 'unsafe-eval'; frame-src 'none'; form-action 'none'"})

    async with httpx.AsyncClient(trust_env=False, timeout=5) as client:
        html, content_type = await fetch(url)
        if "text/html" not in content_type.lower():
            raise ValueError("画面の HTML を取得できませんでした")
        endpoint = managed_browser_endpoint()
        if not endpoint:
            return html, None
        from playwright.async_api import async_playwright, Error
        try:
            async with async_playwright() as driver:
                browser = await driver.chromium.connect(endpoint, timeout=5000)
                try:
                    ctx = await browser.new_context(service_workers="block", accept_downloads=False)
                    await ctx.route("**/*", route_request)
                    await ctx.route_web_socket("**/*", lambda socket: socket.close())
                    page = await ctx.new_page()
                    await page.goto(url, timeout=10000)
                    picture = await page.screenshot(animations="disabled", timeout=5000)
                    return (await page.content()).encode(), picture
                finally:
                    await browser.close()
        except Error:
            return html, None


def _file(folder, path):
    candidate = Path(path)
    if candidate.is_absolute():
        candidate = candidate.relative_to(folder)
    name = candidate.as_posix()
    file = diffs.local(folder, name)
    # An in-place writer can quote a reviewer's file inside its own repository.
    if any(parent.name.startswith("review-") and parent.parent.name in ("kanban-worktrees", "worktrees")
           and (parent / ".git").is_file() for parent in file.parents):
        raise LookupError("確認用の写しは作った物に含められません")
    data = file.read_bytes()
    mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
    info = {"path": name, "mime": mime}
    kind = "screen" if mime == "text/html" else "file"
    if mime.startswith("image/") and mime != "image/svg+xml":
        from PIL import Image
        try:
            with Image.open(io.BytesIO(data)) as image:
                info.update(width=image.width, height=image.height, mime=Image.MIME.get(image.format, mime))
                image.verify()
        except (SyntaxError, Image.DecompressionBombError) as exc:
            raise ValueError("画像を読み込めませんでした") from exc
        kind = "image"
    return kind, info, data


async def _prepare(server, chat, member, *, path=None, node_id=None, url=None):
    owner = chat.card.owner_id
    if node_id:
        from ..docs_acl import can_read_node
        async with await server._db_manager.get_session() as db:
            if not await can_read_node(db, node_id, owner):
                raise LookupError("Docs の項目が見つかりません")
        return "doc", str(node_id), {"node_id": str(node_id)}
    if url:
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None or "\\" in url:
            raise ValueError("このリンクは確認できません")
        if parsed.hostname != "127.0.0.1":
            from ..outbound_privacy_service import PrivacyError
            from ..url_ingest_service import UrlIngestService
            service = UrlIngestService(timeout_seconds=5, max_total_bytes=MAX_ARTIFACT_BYTES)
            try:
                result = await service.fetch_public(url)
                if result.success or 200 <= result.status_code < 300:
                    return "link", url, {"url": url}
                raise LookupError("リンク先が見つかりません")
            except PrivacyError as exc:
                # A download is often kept on another site. That the page sends there shows that it is there.
                if "redirect outside origin" in str(exc):
                    return "link", url, {"url": url}
                raise ValueError("このリンクは確認できません") from exc
            finally:
                service.close()
        if (parsed.scheme != "http" or not parsed.port or parsed.port < 1024 or parsed.port in (3000, 3002)
                or parsed.netloc != f"127.0.0.1:{parsed.port}"):
            raise ValueError("開発用の画面の場所を指定してください")
        html, picture = await _screen(url)
        root = server._resolve_workspace_root()
        page = await asyncio.to_thread(_attachment, root, owner, html, "index.html")
        data = {**page, "mime": "text/html", "source": url, "path": "index.html"}
        if picture:
            image = await asyncio.to_thread(_attachment, root, owner, picture, "screen.png")
            data = {**image, "mime": "image/png", "source": url, "path": "screen.png", "html": page}
        return "screen", url, data
    folder = _folder(chat, member)
    if not path or not folder:
        raise LookupError("ファイルの場所が分かりません")
    kind, info, body = await asyncio.to_thread(_file, folder, path)
    info.update(await asyncio.to_thread(_attachment, server._resolve_workspace_root(), owner, body, info["path"]))
    return kind, info["path"], info


def _source_key(kind, name):
    key = f"{kind}:{name}"
    return key if len(key) <= 512 else f"{kind}:{hashlib.sha256(name.encode()).hexdigest()}"


async def _show(server, chat, member, message, *, title="", unsure="", **source):
    try:
        kind, name, data = await _prepare(server, chat, member, **source)
    except (OSError, httpx.HTTPError) as exc:
        raise ValueError("作った物を取得できませんでした") from exc
    key = _source_key(kind, name)
    async with await server._db_manager.get_session() as db:
        await _lock(db, chat)
        last = await _last(db, chat, key)
        if last and "source" in data:
            data["url"] = last.data["url"]
        if last and last.data == data:
            if title:
                last.title = title[:255]
            if unsure:
                last.unsure = unsure
            if message and not last.message_id and member.id == last.member_id:
                last.message_id = message.id
            if db.is_modified(last):
                await _save(server, db, chat.card.owner_id, [last], chat)
            return last
        row = _new(db, chat, member, message, kind, key, title or name, data, last, unsure)
        await _save(server, db, chat.card.owner_id, [row], chat)
        return row


async def show_owner(server: Any, chat: Chat, member: ChatMember, *, title: str, path: str | None = None, url: str | None = None,
                     node_id: str | None = None, unsure: str = "") -> ChatMade:
    if (member.worktree or {}).get("review"):
        raise ValueError("確認用の写しからは作った物を登録できません。作った担当に頼んでください。")
    return await _show(server, chat, member, None, title=title, path=path, url=url, node_id=node_id, unsure=unsure)


def _sources(text, artifacts):
    for item in artifacts:
        for key in ("node_id", "url", "path"):
            if item.get(key):
                value = str(item[key])
                node = _doc(value)
                yield ("node_id" if node else key), node or value, item.get("title", ""), item.get("unsure", "")
                break
    for match in re.finditer(r"https?://[^\s<>\x60\"'）)、。]+|(?:docs?://|/docs/|node_id=)([0-9a-fA-F-]{36})"
                             r"|!?\[[^\]\n]*\]\(([^)\n]+)\)|\x60([^\x60\n]+)\x60|[^\s<>\[\]()「」（）、。]+\.[a-zA-Z0-9]{1,12}", text):
        value = (match[1] or match[2] or match[3] or match[0]).rstrip(".,;")
        if node := match[1] or _doc(value):
            yield "node_id", node, "", ""
        elif value.startswith(("http://", "https://")):
            yield "url", value, "", ""
        else:
            yield "path", unquote(value), "", ""


def _doc(value):
    match = re.search(r"(?:^docs?://|^/docs/|#/docs\?node_id=|^node_id=)([0-9a-fA-F-]{36})(?:[&#]|$)", value)
    return match[1] if match else None


async def after_turn(server: Any, chat: Chat, member: ChatMember, message: ConversationMessage | None, before: dict[str, Any],
                     artifacts: Sequence[dict[str, Any]] = ()) -> list[ChatMade]:
    if (member.worktree or {}).get("review"):
        return []
    rows = []
    after = await before_turn(chat, member) if before else {}
    if after.get("tree") and before.get("tree") != after["tree"] and not apart(chat, member):
        row = await _record_diff(server, chat, member, message, before, after)
        if row:
            rows.append(row)
    sources = list(_sources(message.content if message else "", artifacts))
    if "files" not in before:  # The folder was a repository, or was not there: nothing to compare.
        after = {}
    if "files" in after:
        deleted = before["files"].keys() - after["files"].keys()
        if deleted:
            removed = []
            async with await server._db_manager.get_session() as db:
                await _lock(db, chat)
                path = ChatMade.data["path"].as_string()
                query = select(ChatMade).where(
                    ChatMade.chat_id == chat.id, ChatMade.owner_id == chat.card.owner_id,
                    ChatMade.data["source"].as_string().is_(None), path.in_(deleted),
                ).distinct(path).order_by(path, ChatMade.created_at.desc(), ChatMade.version.desc())
                previous = {item.data["path"]: item for item in await db.scalars(query)}
                for name in sorted(deleted):
                    last = previous.get(name)
                    if last and last.data.get("deleted"):
                        continue
                    data = {"path": name, "deleted": True, "summary": "削除しました"}
                    removed.append(_new(db, chat, member, message, last.kind if last else "file",
                                        last.key if last else _source_key("file", name), f"{name} を削除", data, last))
                await _save(server, db, chat.card.owner_id, removed, chat)
                rows.extend(removed)
    sources.extend(("path", name, "", "") for name, digest in after.get("files", {}).items()
                   if before.get("files", {}).get(name) != digest)
    seen_sources = set()
    for key, value, title, unsure in sources:
        if (key, value) in seen_sources:
            continue
        seen_sources.add((key, value))
        try:
            row = await _show(server, chat, member, message, title=title, unsure=unsure, **{key: value})
        except (LookupError, ValueError, OSError, httpx.HTTPError):
            continue
        except Exception:  # What cannot be shown never keeps the turn from ending.
            logger.warning("%s could not be shown", value, exc_info=True)
            continue
        if row.id not in {item.id for item in rows}:
            rows.append(row)
    return rows


async def _get(db, owner, made_id, *, lock=False):
    query = select(ChatMade).where(ChatMade.owner_id == owner, ChatMade.id == made_id)
    row = await db.scalar(query.with_for_update() if lock else query)
    if not row:
        raise LookupError("作った物が見つかりません")
    return row


async def makers(db: Any, chat: Chat, refs: Sequence[Mapping[str, Any]]) -> list[uuid.UUID]:
    if not refs:
        return []
    rows = (await db.scalars(select(ChatMade).where(ChatMade.owner_id == chat.card.owner_id, ChatMade.chat_id == chat.id)
                             .order_by(ChatMade.created_at.desc()))).all()
    commits = {r.data["head"]: r.member_id for r in rows if r.kind == "diff"}
    found = []
    for ref in refs:
        name = ref.get("path")
        target = next((r for r in rows if str(r.id) == ref.get("made_id")), None)
        if ref.get("made_id") and not target:
            continue
        for row in rows:
            if target and row.key != target.key:
                continue
            if row.kind == "diff" and name and ref["kind"] in ("diff", "file"):
                authors = row.data["authors"]
                if name not in authors:
                    continue
                who = uuid.UUID(authors[name])
                if ref.get("line") and ref.get("side") != "old":
                    sha = await asyncio.to_thread(diffs.author, row.data, name, ref["line"], ref.get("quote") or "")
                    who = commits.get(sha) or who
            elif target or any(ref.get(k) and row.data.get(k) == ref[k] for k in ("path", "node_id", "url")):
                who = row.member_id
            else:
                continue
            if who and chat.member(who):
                found.append(who)
            break
    return list(dict.fromkeys(found))


async def listed(server: Any, owner: uuid.UUID, *, chat_id: Any = None, kind: str | None = None, words: str = "",
                 before: str | None = None, limit: int = 60) -> shapes.MadeList:
    async with await server._db_manager.get_session() as db:
        latest = select(func.max(ChatMade.version).label("v"), ChatMade.key, ChatMade.chat_id).where(
            ChatMade.owner_id == owner).group_by(ChatMade.chat_id, ChatMade.key).subquery()
        query = select(ChatMade).join(latest, (ChatMade.chat_id == latest.c.chat_id) &
                                     (ChatMade.key == latest.c.key) & (ChatMade.version == latest.c.v))
        if chat_id:
            query = query.where(ChatMade.chat_id == chat_id)
        if kind:
            query = query.where(ChatMade.kind == kind)
        if words:
            query = query.where(ChatMade.title.icontains(words, autoescape=True) |
                                ChatMade.key.icontains(words, autoescape=True) |
                                ChatMade.data["summary"].as_string().icontains(words, autoescape=True))
        if before:
            try:
                cursor = uuid.UUID(before)
            except ValueError:
                query = query.where(ChatMade.created_at < day.cursor_time(before))
            else:
                last = await _get(db, owner, cursor)
                query = query.where(tuple_(ChatMade.created_at, ChatMade.id) < (last.created_at, last.id))
        rows = (await db.scalars(query.order_by(ChatMade.created_at.desc(), ChatMade.id.desc()).limit(limit + 1))).all()
        return shapes.MadeList(made=await shape.made(db, rows[:limit]), more=len(rows) > limit)


async def versions(server: Any, owner: uuid.UUID, made_id: uuid.UUID) -> shapes.MadeList:
    async with await server._db_manager.get_session() as db:
        item = await _get(db, owner, made_id)
        rows = (await db.scalars(select(ChatMade).where(ChatMade.owner_id == owner, ChatMade.chat_id == item.chat_id,
                                ChatMade.key == item.key).order_by(ChatMade.version.desc()))).all()
        return shapes.MadeList(made=await shape.made(db, rows))


async def diff(server: Any, owner: uuid.UUID, made_id: uuid.UUID, *, path: str | None = None, since: int | None = None,
               context: int = 3) -> shapes.Diff:
    async with await server._db_manager.get_session() as db:
        row = await _get(db, owner, made_id)
        if row.kind != "diff":
            raise ValueError("差分の版を指定してください")
        data = row.data
        base = data["base"]
        if since is not None:
            previous = await db.scalar(select(ChatMade).where(ChatMade.owner_id == owner, ChatMade.chat_id == row.chat_id,
                                       ChatMade.key == row.key, ChatMade.version == since, ChatMade.version <= row.version))
            if not previous:
                raise LookupError("比較する版が見つかりません")
            base = previous.data["head"]
        people = {str(key): name for key, name in (await shape.labels(db, row.chat_id)).items()}
    files = await asyncio.to_thread(diffs.changes, data["repository"], base, data["head"], path=path, context=context)
    for file in files:
        file.member_id = data["authors"].get(file.path)
        file.handle = people.get(file.member_id, "")
    return shapes.Diff(made_id=str(made_id), base=base, head=data["head"], files=files)


class _Content(Response):
    async def __call__(self, scope, receive, send):
        from ...api.routes.storage_stream import byte_range

        size = len(self.body)
        try:
            start, end, partial = byte_range(Headers(scope=scope).get("range"), size)
        except HTTPException as exc:
            return await Response(status_code=exc.status_code, headers=exc.headers)(scope, receive, send)
        if partial:
            self.status_code = 206
            self.body = self.body[start:end + 1]
            self.headers["Content-Length"] = str(len(self.body))
            self.headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        await super().__call__(scope, receive, send)


async def content(server: Any, owner: uuid.UUID, made_id: uuid.UUID, *, path: str | None = None, side: str = "new") -> Response:
    async with await server._db_manager.get_session() as db:
        row = await _get(db, owner, made_id)
    data = row.data
    if row.kind == "diff":
        if not path or not diffs.safe(path) or side not in ("old", "new"):
            raise LookupError("ファイルを指定してください")
        files = await asyncio.to_thread(diffs.changes, data["repository"], data["base"], data["head"], path=path)
        if not files:
            raise LookupError("この差分にファイルがありません")
        file = files[0]
        name = (file.old_path or file.path) if side == "old" else file.path
        revision = data["base" if side == "old" else "head"]
        body = await asyncio.to_thread(diffs.blob, data["repository"], revision, name)
        mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
    else:
        if side != "new" or not data.get("saved"):
            raise LookupError("保存したファイルがありません")
        if "html" in data and path == "index.html":
            name, mime, data = "index.html", "text/html", data["html"]
        elif path is None or path == data["path"]:
            name, mime = data["path"], data["mime"]
        else:
            raise LookupError("この版にファイルがありません")
        body = await asyncio.to_thread(_read, server._resolve_workspace_root(), owner, data)
    if mime not in {"image/png", "image/jpeg", "image/gif", "image/webp", "image/avif", "text/plain", "text/html",
                    "audio/mpeg", "audio/wav", "video/mp4", "video/webm"}:
        mime = "application/octet-stream"
    disposition = "attachment" if mime == "application/octet-stream" else "inline"
    return _Content(body, media_type=mime, headers={
        "Content-Security-Policy": "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'; frame-ancestors 'self'",
        "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store", "Accept-Ranges": "bytes",
        "Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(Path(name).name)}",
    })


async def seen(server: Any, owner: uuid.UUID, made_id: uuid.UUID) -> None:
    async with await server._db_manager.get_session() as db:
        row = await _get(db, owner, made_id, lock=True)
        if row.seen_at is None:
            row.seen_at = datetime.utcnow()
            await _save(server, db, owner, [row])


def _receipt(ident):
    return f"refs/aoitalk/landing/{ident}"


def _forget(repo, ident):
    for suffix in ("", "-base"):
        card_worktree._git(repo, "update-ref", "-d", _receipt(ident) + suffix, check=False)


def _outcome(card, result):
    before, head = result["before"], result["commit"]
    value = {"branch": result["branch"], "commits": [before, head], "pushed": result["pushed"]}
    if error := result.get("checkout") or result.get("error"):
        value["error"] = error
    elif result.get("restart"):
        from ..aoidots_update import wish
        card.options = {**card.options, "live": wish(head)}
    else:
        value["live"] = datetime.utcnow().isoformat()
    return value


def left_out(tree: dict[str, Any]) -> str | None:
    """What names the state of the checkout, if something in it is not in the branch it came from."""
    path, head = tree["path"], card_worktree._git(tree["path"], "rev-parse", "HEAD")
    if open_files := card_worktree._git(path, "status", "--porcelain"):
        return hashlib.sha1(f"{head}{open_files}{card_worktree._git(path, 'diff', 'HEAD')}".encode()).hexdigest()
    if head == tree["base"] or not tree.get("from"):
        return None
    known = [name for name in (tree["from"], f"origin/{tree['from']}") if card_worktree._git(path, "rev-parse", "--verify", name, check=False)]
    # "-": the branch has the same change already, whatever its commit is called there.
    return None if any("+" not in card_worktree._git(path, "cherry", name, head)
                       and not card_worktree._git(path, "rev-list", "--merges", f"{name}..{head}") for name in known) else head


async def landed(db, chat: Chat) -> bool:
    tree = chat.card.worktree
    last = await _last(db, chat, "diff")
    return bool(last and last.landed and not last.landed.get("error")
                and last.data["repository"] == tree["repository"] and last.data["base"] == tree["base"]
                and last.landed["branch"] == tree["from"])


# Whoever lands the same revision again waits for the first and then reads what came of it.
_landing: WeakValueDictionary[uuid.UUID, asyncio.Lock] = WeakValueDictionary()


async def land(server: Any, chat: Chat, member: ChatMember, *, automatic: bool = False) -> dict[str, Any]:
    tree = chat.card.worktree
    if not tree:
        raise ValueError("この仕事には、取り込む作業ツリーがありません")
    async with await server._db_manager.get_session() as db:
        running = set(await db.scalars(select(ChatTurn.member_id).where(ChatTurn.chat_id == chat.id, ChatTurn.state != "settled")))
    for other in chat.members:
        if apart(chat, other) and (other.id == member.id or other.id not in running):
            who, problem = await join(server, chat, other)
            if who:
                raise card_landing.NotLanded(f"@{other.handle} の変更をまだ合わせられません。\n{problem}")
    member = SimpleNamespace(id=member.id, worktree=None)
    snapshot = await asyncio.to_thread(diffs.snapshot, Path(tree["path"]), tree)
    if automatic:
        await asyncio.to_thread(card_landing.require_clean, tree["path"])
        if snapshot["checkout"] == tree["base"]:
            return {}
    row = await _record_diff(server, chat, member, None, {}, snapshot, landing=automatic)
    if not row:
        raise ValueError("取り込む変更がありません")
    lock = _landing.setdefault(row.id, asyncio.Lock())
    async with lock:
        async with await server._db_manager.get_session() as db:
            item = await _get(db, chat.card.owner_id, row.id)
            if item.landed and not item.landed.get("error"):
                return {"landed": True, "branch": item.landed["branch"], "commit": item.landed["commits"][1],
                        "pushed": item.landed["pushed"], "live": item.landed.get("live")}
            earlier = [done["commits"][1] for done in await db.scalars(select(ChatMade.landed).where(
                ChatMade.chat_id == chat.id, ChatMade.id != row.id, ChatMade.landed["commits"].as_string().is_not(None)))]
        # This can wait for another landing, the network and the screen. No transaction stays open meanwhile.
        result = await asyncio.to_thread(card_landing.land, tree, receipt=_receipt(row.id), earlier=earlier)
        async with await server._db_manager.get_session() as db:
            item = await _get(db, chat.card.owner_id, row.id, lock=True)
            card = await _lock(db, chat)
            if item.landed:
                result["before"], result["commit"] = item.landed["commits"]
            item.landed = _outcome(card, result)
            shown = await db.scalar(select(ChatMade).where(ChatMade.chat_id == chat.id, ChatMade.unsure.is_not(None),
                                    ChatMade.member_id == member.id).order_by(ChatMade.created_at.desc()).limit(1))
            if shown:
                item.unsure = shown.unsure
            await _save(server, db, chat.card.owner_id, [item])
        await asyncio.to_thread(_forget, tree["repository"], row.id)
    return result


def _revert(repo, branch, operation, ready):
    """Revert one net change, even for a range ending in a merge with the upstream branch."""
    git = card_worktree._git
    if git(repo, "branch", "--show-current") != branch:
        raise ValueError(f"取り込み先の {branch} を開いてください")
    ident = operation["id"]
    tree = card_worktree.create(repo, f"undo-{ident}")
    if not tree:
        raise LookupError("取り込み先が見つかりません")
    path = tree["path"]
    if git(path, "branch", "--show-current") != tree["branch"]:
        raise ValueError("元に戻すための作業フォルダを確認できません")
    try:
        before, head = operation["range"]
        if before == head:
            raise card_landing.NotLanded("この変更は AoiTalk を通さずに取り込まれ、途中にほかの変更も入ったため、自動では戻せません。")
        receipt = _receipt(ident)
        # A crash may have left the private checkout after committing, or
        # after pushing but before persisting the answer.
        prior = git(repo, "rev-parse", "--verify", receipt, check=False)
        if prior:
            card_landing._merge(path, prior)
        elif git(path, "rev-parse", "HEAD") == tree["base"]:
            if git(path, "status", "--porcelain"):
                git(path, "restore", "--source=HEAD", "--staged", "--worktree", "--", ".")
            delta = diffs.commit(repo, git(repo, "rev-parse", f"{head}^{{tree}}"), before, ident)
            try:
                git(path, "revert", "--no-commit", delta)
            except RuntimeError as exc:
                names = git(path, "-c", "core.quotePath=false", "diff", "--name-only", "--diff-filter=U")
                if names:
                    raise card_landing.NotLanded(f"後の変更とぶつかりました。\n{names}") from exc
                raise
            if git(path, "diff", "--cached", "--name-only"):
                verb = "入れ直す" if operation["redo"] else "元に戻す"
                git(path, "commit", "-m", f"{head[:12]} の変更を{verb}")
        return card_landing.land(tree, receipt=receipt, ready=ready)
    finally:
        git(repo, "worktree", "remove", "--force", path)
        git(repo, "branch", "-D", tree["branch"])


class _Change:
    def __init__(self, redo: bool):
        self.redo = redo
        self.cancel = False
        self.pushing = False
        self.task: asyncio.Task

    def ready(self):
        self.pushing = True
        if self.cancel:
            raise _Cancelled()


class _Cancelled(Exception):
    pass


_running: dict[uuid.UUID, _Change] = {}


async def _change(server, owner, ident, change):
    async with await server._db_manager.get_session() as db:
        item = await _get(db, owner, ident, lock=True)
        if not item.landed or not item.landed.get("live") or item.kind != "diff":
            raise ValueError("まだ本番に入っていません")
        last = item.undo or {}
        if item.undo_state == "failed" and last.get("retry") and last["redo"] == change.redo:
            operation = {k: last[k] for k in ("id", "range", "redo")}
            item.undo_state, item.undo = "undoing", operation
            await _save(server, db, owner, [item])
        elif item.undo_state == "undoing":
            if last.get("commits") or last["redo"] != change.redo:
                return (await shape.made(db, [item]))[0]
            operation = last
        else:
            if (item.undo_state == "undone") != change.redo or item.undo_state == "failed":
                return (await shape.made(db, [item]))[0]
            operation = {"id": uuid.uuid4().hex, "range": last.get("commits") or item.landed["commits"], "redo": change.redo}
            item.undo_state, item.undo = "undoing", operation
            await _save(server, db, owner, [item])
        repo, branch = item.data["repository"], item.landed["branch"]
    conflict = error = None
    try:
        result = await asyncio.to_thread(_revert, repo, branch, operation, change.ready)
    except _Cancelled:
        result = None
    except subprocess.TimeoutExpired:
        error = "Git の処理が時間内に終わりませんでした。もう一度試すと取り込み状況を確認します。"
    except card_landing.NotLanded as exc:
        conflict = error = str(exc)
    except (OSError, RuntimeError, ValueError, LookupError) as exc:
        error = str(exc)
    async with await server._db_manager.get_session() as db:
        item = await _get(db, owner, ident, lock=True)
        chat = await store.load(db, owner, item.chat_id, lock=True)
        if error:
            item.undo_state, item.undo = "failed", {**operation, "error": error, "retry": not conflict}
        elif not result:
            item.undo_state = None
            item.undo = {"commits": operation["range"]}
        else:
            outcome = _outcome(chat.card, result)
            item.undo = {**operation, **outcome}
            if outcome.get("live"):
                item.undo_state = None if change.redo else "undone"
            elif outcome.get("error"):
                item.undo_state = "failed"
        if conflict:
            from .owner import _resume

            recipient = chat.recipient(item.member_id) if item.member_id else chat.lead
            if chat.card.status == "done" and recipient.state != "stopped":
                _resume(chat.card)
            verb = "入れ直して" if change.redo else "元に戻して"
            message = await store.write(db, chat, store.NOTE, f"「{item.title}」を{verb}ください。{conflict}",
                                        to=[recipient.id], made=[item.id],
                                        client_message_id=f"undo-{operation['id']}")
            await db.flush()
            notice = (await shape.messages(db, chat, [message]))[0]
        answer = (await _save(server, db, owner, [item]))[0]
        if conflict:
            from .engine import engine
            await store.publish(server, owner, shapes.event("chat.message", chat_id=str(chat.id), message=notice))
            engine(server).wake()
    if not error or conflict:
        await asyncio.to_thread(_forget, repo, operation["id"])
    return answer


async def _start(server, owner, ident, redo):
    async with await server._db_manager.get_session() as db:
        await _get(db, owner, ident)
    change = _running.get(ident)
    if change:
        if redo and not change.redo and not change.pushing:
            change.cancel = True
    else:
        change = _running[ident] = _Change(redo)
        change.task = asyncio.create_task(_change(server, owner, ident, change))
        change.task.add_done_callback(lambda _: _running.pop(ident, None))
    return await asyncio.shield(change.task)


async def undo(server: Any, owner: uuid.UUID, made_id: uuid.UUID) -> shapes.Made:
    return await _start(server, owner, made_id, False)


async def redo(server: Any, owner: uuid.UUID, made_id: uuid.UUID) -> shapes.Made:
    return await _start(server, owner, made_id, True)
