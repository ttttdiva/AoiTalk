"""Who reads a message at once, and who reads it with the next thing that starts them.

Only the delivery is decided here. What a message means, who should do what and whether the work is good are never
guessed from its words. The Web and the phone show the same answer while the owner types: the cases in
``tests/fixtures/chat_rules.json`` hold for all three.
"""
from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
import re
from typing import Any, Literal

#: As the owner, not a member.
OWNER = "owner"
#: Written by the owner only: everybody reads it at once.
ALL = "全員"
#: This many times there and back between the same two, and whoever leads hears of it.
ROUNDS = 3

_CODE = re.compile(r"^([ \t]*)(`{3,}|~{3,}).*?(?:^[ \t]*\2[`~]*[ \t]*$|\Z)", re.MULTILINE | re.DOTALL)
_INLINE = re.compile(r"(`+)(?!`).*?(?<!`)\1(?!`)", re.DOTALL)
_QUOTE = re.compile(r"^[ \t]*>.*$", re.MULTILINE)
_AT = re.compile(r"(?<![A-Za-z0-9_@./:+-])[@＠]")


@dataclass(frozen=True)
class Who:
    id: str
    handle: str
    lead: bool = False
    #: Stopped by the owner. Only the owner starts it again.
    stopped: bool = False


@dataclass(frozen=True)
class Reading:
    """``now`` starts these members. ``later`` reads it with the next thing that does. ``unknown``: names nobody has."""

    now: tuple[str, ...] = ()
    later: tuple[str, ...] = ()
    unknown: tuple[str, ...] = ()


def _plain(text: str) -> str:
    """The text without code and quotations, where a name addresses nobody."""
    for part in (_CODE, _INLINE, _QUOTE):
        text = part.sub(lambda found: " " * len(found[0]), text)
    return text


def mentions(text: str, handles: Iterable[str]) -> tuple[list[str], list[str]]:
    """The handles a text addresses, in its order, and the names after an @ that belong to nobody."""
    known = sorted({handle for handle in handles if handle}, key=len, reverse=True)
    found: list[str] = []
    unknown: list[str] = []
    plain = _plain(text or "")
    for at in _AT.finditer(plain):
        rest = plain[at.end():]
        for handle in known:
            after = rest[len(handle):len(handle) + 1]
            # Codex2 is not Codex. A Japanese particle right after a name is.
            if rest[:len(handle)].casefold() == handle.casefold() and not re.match(r"[A-Za-z0-9_]", after):
                if handle not in found:
                    found.append(handle)
                break
        else:
            name = re.match(r"[A-Za-z0-9_-]{2,64}", rest)
            if name and name[0] not in unknown:
                unknown.append(name[0])
    return found, unknown


def readers(sender: str, text: str, members: Sequence[Who], *, to: Iterable[str] = (), reply_to: str | None = None,
            makers: Iterable[str] = ()) -> Reading:
    """``sender``, ``to``, ``reply_to`` (the author of the message answered) and ``makers`` (of the things pointed at) are ids."""
    people = {who.id: who for who in members}
    named, unknown = mentions(text, [*(who.handle for who in members), ALL])
    chosen = [who.id for handle in named for who in members if who.handle == handle]
    if sender == OWNER and ALL in named:
        chosen += people
    chosen += [ident for ident in (*to, reply_to) if ident in people]
    if not chosen and sender == OWNER:
        chosen = [ident for ident in makers if ident in people] or [who.id for who in members if who.lead]
    now = [ident for ident in dict.fromkeys(chosen) if ident != sender and (sender == OWNER or not people[ident].stopped)]
    return Reading(tuple(now), tuple(who.id for who in members if who.id not in now and who.id != sender), tuple(unknown))


def decided(members: Sequence[Who], running: Iterable[str], *, by: str = OWNER) -> Reading:
    """A decision reaches who works right now, and everyone else before anything else."""
    now = tuple(ident for ident in running if ident != by)
    return Reading(now, tuple(who.id for who in members if who.id not in now and who.id != by))


def rounds(senders: Sequence[tuple[str, Sequence[str]]], leads: Iterable[str] = ()) -> tuple[str, str] | None:
    """The two who have just gone there and back for another ``ROUNDS`` times, with nobody else in between.

    ``senders`` are the latest messages, oldest first: who wrote and who it was for. It is told, never stopped.
    """
    if not senders:
        return None
    last, to = senders[-1]
    if last == OWNER or len(to) != 1 or to[0] == OWNER:
        return None
    pair, count, leads = {last, to[0]}, 0, set(leads)
    if pair & leads:
        return None
    expected = last
    for sender, sent_to in reversed(senders):
        if sender != expected or len(sent_to) != 1 or {sender, sent_to[0]} != pair:
            break
        count, expected = count + 1, sent_to[0]
    return (last, to[0]) if count and count % (ROUNDS * 2) == 0 else None


@dataclass(frozen=True)
class Standing:
    """How the chat stands. ``unread``: somebody present has something to read at once."""

    lead: str
    last_speaker: str | None
    running: bool = False
    unread: bool = False
    waiting: bool = False
    asked: bool = False
    nudged: bool = False
    stopped: bool = False


def standing(now: Standing) -> Literal["running", "queued", "blocked", "done", "nudge", "stopped"]:
    """What the chat is once a turn is over. ``nudge``: wake the lead once, because nobody has closed the work."""
    if now.stopped:
        return "stopped"
    if now.running:
        return "running"
    if now.waiting or now.unread:
        return "queued"
    if now.asked:
        return "blocked"
    if now.last_speaker == now.lead or now.nudged:
        return "done"
    return "nudge"


def handle_for(name: str, taken: Iterable[str]) -> str:
    """A name without spaces that nobody in the chat has yet: Codex, Codex2 …"""
    base = re.sub(r"[\s@＠]+", "", name)[:56] or "担当"
    used = {item.casefold() for item in (*taken, ALL)}
    return next(name for name in (base, *(f"{base}{number}" for number in range(2, 1000))) if name.casefold() not in used)


def payload(reading: Reading) -> dict[str, Any]:
    return {"now": list(reading.now), "later": list(reading.later), "unknown": list(reading.unknown)}
