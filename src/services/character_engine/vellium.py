"""Translate a server-authorized snapshot to the native Vellium protocol.

Only normalized helper results are retained. Original dialogue is read from
the active, revision-checked transcript rather than copied into model state.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime

from ...llm.text_records import bounded_lines, log_dropped
from ...native_engine import native
from .inference_lane import running
from .models import utc_now
from .store import EngineError, conflict, encoded
from .vellium_settings import can_analyze, is_active, window_settings
from .vellium_store import load_projection, replace_projection


@dataclass(frozen=True)
class Window:
    request: dict
    visible: list[str]

    def run(self, helper=None):
        try:
            return json.loads(native().vellium_character(encoded({**self.request, "helper": helper})))
        except (ValueError, TypeError):
            raise EngineError(422, "キャラクターの分析内容と出典を確認してください。") from None


def control_scope(visible):
    return hashlib.sha256(encoded(visible).encode()).hexdigest()


def _created(value):
    try:
        return datetime.fromisoformat(str(value).removesuffix("Z"))
    except ValueError:
        return None


def placed_controls(controls, visible, originals):
    """Owner edits are independent manual state (原版 anchorMessageId null).

    On the prefix it was made on, an edit keeps its position. After an older message
    is edited or another variant is selected, it stays in force like the original's
    manual rows: after the messages that existed when it was made, before later ones.
    Returns (edit, position, exact) in the stored order.
    """
    placed = []
    for edit in controls:
        position = edit["position"]
        if position <= len(visible) and edit["scope"] == control_scope(visible[:position]):
            placed.append((edit, position, True))
            continue
        made = _created(edit.get("createdAt"))
        if made is None:
            continue
        earlier = 0
        for key in visible:
            if originals[key].created_at is None or originals[key].created_at > made:
                break
            earlier += 1
        placed.append((edit, min(position, earlier), False))
    return placed


def user_name(data, visible) -> str:
    """The name the dialogue calls the human by (the speaker label of their messages).

    Helpers return people by name, so a placeholder here would drop every
    relationship and emotion that names the human.
    """
    for key in reversed(visible):
        row = data.originals[key]
        if row.role == "user" and row.sender_display_name:
            return row.sender_display_name
    return "User"


def extends(current: Window, latest: Window) -> bool:
    """Whether ``latest`` only appends to the history ``current`` was built from.

    A reply accepted while a helper runs does not change what the helper read.
    An edit, deletion, other branch, changed setting or other analysis does.
    """
    before, after = current.request, latest.request
    size = len(current.visible)
    turns = before["transcript"]["turns"]

    def settings(request):
        transcript = {k: v for k, v in request["transcript"].items() if k not in ("turns", "scope")}
        return {**{k: v for k, v in request.items() if k not in ("batches", "recalls", "controls", "promptMessageIds")},
                "transcript": transcript}

    return (latest.visible[:size] == current.visible
            and after["transcript"]["turns"][:len(turns)] == turns
            and settings(before) == settings(after)
            and all(before[name].get(key) == after[name].get(key)
                    for name in ("batches", "recalls") for key in current.visible)
            and all(edit in after["controls"] for edit in before["controls"]))


def _hours_since(data, visible) -> float:
    """stateFold.ts hoursSinceLastMessage, at most 30 days."""
    at = data.originals[visible[-1]].created_at if visible else None
    return min(720.0, max(0.0, (utc_now() - at).total_seconds() / 3600)) if at else 0.0


def window(data, person, binding, *, prompt=False, latest=""):
    policy = binding.read_policy()
    if (not is_active(policy) or policy.engine != "vellium" or binding.owner_id != person.owner_id
            or binding.session_id != person.session_id or binding.character_id != person.character_id):
        raise conflict()
    visible = data.project()["visible_message_ids"]
    return Window({
        "binding": {"owner": binding.owner_id, "session": str(binding.session_id),
                    "character": str(binding.character_id), "profile": str(binding.character_id)},
        "name": person.name, "userName": user_name(data, visible), "transcript": data.request,
        **window_settings(policy, person.character_id, person.session_id),
        # Everyone in the chat, so a helper's "target" becomes the same person in every state.
        "participants": {row.name: str(row.character_id) for row in data.roster},
        **({"retrievalCreatedAt": timestamp(), "latestUserText": latest, "persona": data.card,
            "present": [row.name for row in data.roster if row.present and row.character_id != person.character_id],
            "realTimeHours": _hours_since(data, visible)} if prompt else {}),
        "controls": [{**edit, "position": position}
                     for edit, position, _ in placed_controls(binding.controls(), visible, data.originals)],
        "batches": data.batches, "recalls": data.recalls, "promptMessageIds": visible[-100:] if prompt else [],
    }, visible)


def analysis_inputs(current, data, person, keys, *, backfill=False):
    if not keys or current.visible[-len(keys):] != keys:
        raise conflict()
    done = {m["id"] for key, batch in data.batches.items() if key in current.visible
            for m in batch["messages"]}
    # Existing classic analyses are immutable user history, not a backfill request.
    baseline = {row["message_id"] for row in data.changes if row["kind"] == "baseline" and not backfill}
    positions = {turn["message_id"]: i for i, turn in enumerate(data.request["turns"])}
    pending = [i for i, key in enumerate(current.visible)
               if key not in baseline and key not in done and not data.request["turns"][positions[key]]["analyses"]]
    if not pending:
        raise conflict()

    def message(key):
        row = data.originals[key]
        speaker = row.sender_display_name or ("User" if row.role == "user" else person.name)
        # The speaker's own request and the final results delivered to it are
        # experiences for memory, emotion and relationship analysis.
        facts = data.extras.get(key, {})
        notes = [f"[依頼した作業] {facts['delegation']['work']}"] if facts.get("delegation") else []
        notes += [f"[依頼した作業の結果] {item['work']}: {item['result']}" for item in facts.get("results", ())]
        return {"speaker": speaker, "content": "\n\n".join([row.content, *notes])}

    # Pool the former 12 x 1600 character allowance across whole messages.
    offset = 0
    while offset < len(pending):
        start = pending[offset]
        messages = []
        left = 19_200
        for position in pending[offset:offset + 12]:
            key = current.visible[position]
            row = message(key)
            size = len(row["content"])
            if size > left and messages:
                break
            if size > left:
                row["content"] = bounded_lines(row["content"].splitlines(), left)
                if not row["content"]:
                    log_dropped("character.source", 1)
                    offset += 1
                    break
                size = len(row["content"])
            messages.append({"ref": f"m{len(messages)+1}", "id": key, "role": data.originals[key].role,
                             "position": position + 1, **row})
            left -= size
        if not messages:
            continue
        offset += len(messages)
        recent = []
        left = 2400
        for key in reversed(current.visible[max(0, start-6):start]):
            if key not in baseline:
                row = message(key)
                if len(row["content"]) <= left:
                    recent.append(row)
                    left -= len(row["content"])
        yield {"messages": messages, "recent": recent[::-1]}


def prefix(current, helper, batches):
    last = helper["messages"][-1]["id"]
    request = current.request
    turns = request["transcript"]["turns"]
    end = next(i for i, row in enumerate(turns) if row["message_id"] == last)
    return Window({**request, "transcript": {**request["transcript"], "turns": turns[:end+1]},
                   "batches": {**request["batches"], **batches}}, current.visible[:current.visible.index(last)+1])


def accepted_batch(current, helper, reply):
    result = current.run({**helper, "reply": reply})
    offered = sum(len(rows) for rows in reply["characters"][0].values() if isinstance(rows, list))
    accepted = sum(len(rows) for who in result["normalized"]["characters"]
                   for rows in who.values() if isinstance(rows, list))
    log_dropped("character.analysis", offered - accepted)
    if offered and not accepted and len(reply) == 1:
        raise ValueError("no usable character observations")
    scope = current.request["transcript"]["scope"]
    messages = [{k: m[k] for k in ("id", "position")} for m in helper["messages"]]
    return {"messages": messages, "analysis": result["normalized"], "branchId": scope["branch_id"],
            "idSeed": messages[-1]["id"], "now": utc_now().isoformat(timespec="milliseconds") + "Z"}


def timestamp():
    return utc_now().isoformat(timespec="milliseconds") + "Z"


async def history(db, binding, data):
    """Carry only the audit entries of the exact, still-authorized transcript."""
    prior = await load_projection(db, binding, data.request["scope"]["branch_id"])
    working = running(binding)
    for run in prior["ce_runs"]:
        if run["status"] == "running" and run["id"] not in working:
            run["status"] = "skipped"
    return {key: prior[key] for key in ("ce_runs", "ce_analysis_log", "ce_retrievals")}


def carry_run(audit, run):
    """Put a helper's own run back as the last entry of an audit that later turns extended."""
    audit["ce_runs"] = [row for row in audit["ce_runs"] if row["id"] != run["id"]] + [dict(run)]
    return audit


def finish_run(audit, status, helpers):
    run = audit["ce_runs"][-1]
    run["status"] = status
    stamp = timestamp()
    log = {row["message_id"]: row for row in audit["ce_analysis_log"]}
    for helper in helpers:
        for source in helper["messages"]:
            key = source["id"]
            item = log.setdefault(key, {"message_id": key, "attempts": 0})
            item.update(status=status, updated_at=stamp, attempts=item.get("attempts", 0) + int(status == "failed"))
    audit["ce_analysis_log"] = list(log.values())


async def save(db, person, binding, data, *, audit=None):
    """Rebuild after edits and branch changes, in the event writer's transaction."""
    if not is_active(binding.read_policy()):
        if audit:
            # Keep the evidence for a later reactivation without dispatching the engine.
            await replace_projection(db, binding, data.request["scope"]["branch_id"], audit)
        return
    current = window(data, person, binding)
    result = current.run()
    records = result["data"]
    branch = data.request["scope"]["branch_id"]
    events = [{**row, "idempotency_key": row["idempotencyKey"]} for row in records["events"]]
    audit = audit or {}
    visible = set(current.visible)
    logs = {row["message_id"]: row for row in audit.get("ce_analysis_log", ()) if row["message_id"] in visible}
    # The baseline is marked on reactivation. Paused speakers create no analysis log.
    if can_analyze(binding.read_policy()):
        for item in data.changes:
            key = item["message_id"]
            if item["kind"] == "baseline" and key in visible and key not in records["done"]:
                logs.setdefault(key, {"message_id": key, "attempts": 0})["status"] = "baseline"
    reflected = set(records.get("reflected", ()))
    for key in records["done"]:
        logs.setdefault(key, {"message_id": key, "attempts": 0}).update(
            status="done", reflected=key in reflected,
        )
    await replace_projection(db, binding, branch, {
        "ce_profiles": [{"config_json": result["profile"]}],
        "ce_sessions": [{"config_json": result["engine"], "session": current.request["session"],
                         "chatMode": current.request["chatMode"]}],
        "ce_events": events, "ce_memories": records["memories"],
        "ce_beliefs": records["beliefs"], "ce_goals": records["goals"],
        "ce_analysis_log": list(logs.values()),
        "ce_runs": [row for row in audit.get("ce_runs", ()) if row["message_id"] in visible][-200:],
        "ce_retrievals": [row for row in audit.get("ce_retrievals", ()) if row["message_id"] in visible],
        "ce_snapshots": [{"state_json": result["state"]}] if current.visible or events else [],
    })
    # pipeline.ts runAnalysisJob: wait until enough unanalyzed replies are queued.
    baseline = {item["message_id"] for item in data.changes if item["kind"] == "baseline"}
    done = set(records["done"])
    pending = sum(1 for key in current.visible if key not in done and key not in baseline
                  and data.originals[key].role == "assistant")
    return pending >= result["cadence"]["analysisEveryTurns"]


async def inspector(db, person, binding, data):
    current = window(data, person, binding)
    result = current.run()
    stored = await load_projection(db, binding, data.request["scope"]["branch_id"])
    # Dispute is a branch-local view, never a durable change to the underlying fact.
    memories = result["data"]["memories"]
    contested = {key for row in memories if row.get("status") in ("active", "contested")
                 for key in row.get("contradicts", [])}
    for row in memories:
        if row.get("status") == "active" and row["id"] in contested:
            row["status"] = "contested"
    result["runs"] = list(reversed(stored["ce_runs"][-30:]))
    result["retrievals"] = [row["trace"] for row in reversed(stored["ce_retrievals"][-20:])]
    # Generation alone cannot detect an in-place edit of the source transcript.
    # Expose only a projection revalidated against the current visible events.
    if stored["ce_snapshots"] and stored["ce_snapshots"][0]["state_json"] == result["state"]:
        result["state"] = stored["ce_snapshots"][0]["state_json"]
    return result
