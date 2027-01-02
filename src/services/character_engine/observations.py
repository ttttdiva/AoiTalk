"""Read the small helper layouts and hand typed observations to the native engine."""
from __future__ import annotations

import json
from math import isfinite
import re

from ...llm.text_records import log_dropped, read_records, split_columns
from .store import encoded

# Keep required cells first so a model can end a line after the main observation.
CLASSIC = {
    "memory": "category importance confidence text",
    "emotion": "emotion delta",
    "relationship": "target attitude delta",
    "belief": "basis confidence text",
    "goal": "id completed text",
    "reflection": "text",
    "development": "trait_name delta",
}
BASIC = {
    "memories": "source type importance content contradicts emotional_impact confidence entities tags",
    "emotions": "source deltas intensity reason cause tags",
    "relationships": "source target deltas interpretation importance",
}
ADVANCED = {
    "beliefs": "source kind statement subject confidence told_by entities",
    "belief_updates": "source ref confidence_delta evidence new_statement retract",
    "goals": "source kind horizon title priority description completion",
    "goal_updates": "source ref status priority_delta progress_delta note",
}
DEVELOPMENT = {"trait_proposals": "evidence trait delta reason", "development_note": "text"}
REVIEW = {
    "insights": "sources content confidence importance emotional_impact entities",
    "relationship_shifts": "sources target deltas reason",
    "belief_revisions": "sources ref confidence_delta reason new_statement",
    "new_goals": "sources kind horizon title priority",
    "unresolved_conflicts": "sources title",
}
MAINTENANCE = {
    "character_development": DEVELOPMENT,
    "character_reflection": REVIEW | DEVELOPMENT,
    "memory_consolidation": {"merged": "group content"},
}
REACTION = {"reaction": "deltas intensity"}
_REQUIRED = {"insights": 2, "relationship_shifts": 3, "belief_revisions": 2,
             "new_goals": 4, "unresolved_conflicts": 2, "trait_proposals": 3, "merged": 2}


def layout(fields):
    lines = [f"{name}: {' | '.join(columns.split())}" for name, columns in fields.items()]
    return "\nOne line per item. For no change write none: yes.\n" + "\n".join(lines)


def _number(value):
    number = float(value)
    if not isfinite(number):
        raise ValueError
    return number


def _cell(name, value, fields):
    if name in {"completed", "retract", "scene_ended"}:
        return {"true": True, "false": False, "yes": True, "no": False}[value.casefold()]
    if fields is CLASSIC:
        return int(value) if name in {"delta", "importance", "confidence"} else value
    if name in {"source", "sources", "entities", "tags", "contradicts"} or (
            name == "evidence" and fields in (DEVELOPMENT, MAINTENANCE["character_reflection"])):
        return [part.strip(" []［］") for part in re.split("[,，、]", value)]
    if name == "deltas":
        deltas = {}
        for pair in re.split("[,，、]", value):
            key, _, change = pair.replace("＝", "=").partition("=")
            try:
                deltas[key.strip()] = _number(change)
            except ValueError:
                log_dropped("character.deltas", 1)
        if not deltas:
            raise ValueError
        return deltas
    if name in {"delta", "importance", "confidence", "priority", "intensity", "emotional_impact",
                "confidence_delta", "priority_delta", "progress_delta", "story_minutes_elapsed"}:
        return _number(value)
    return value


def _read(answer, fields, *, character=None):
    job = "character.observations"
    result, changes, skipped = {}, [], 0
    empty = False
    selected = character
    names = [*fields, "none"]
    if character:
        names.extend(("character", "scene", "story_minutes_elapsed", "scene_ended"))
    for name, value in read_records(answer, names, job=job):
        try:
            if name == "none":
                empty = value.casefold() in {"yes", "true", "なし"}
                continue
            if name == "character":
                selected = value
                continue
            if selected != character:
                skipped += 1
                continue
            if name not in fields:
                result[name] = _cell(name, value, fields)
                continue
            keys = fields[name].split()
            cells = split_columns(value, len(keys)) if len(keys) > 1 else [value]
            row = {k: _cell(k, v, fields) for k, v in zip(keys, cells) if v}
            if not all(key in row for key in keys[:_REQUIRED.get(name, 0)]):
                raise ValueError
            if fields is CLASSIC:
                changes.append({"kind": name, **row})
            elif name == "development_note":
                result[name] = value
            elif name == "reaction":
                result.setdefault("deltas", {}).update(row["deltas"])
                if "intensity" in row:
                    result["intensity"] = row["intensity"]
            else:
                result.setdefault(name, []).append(row)
        except (KeyError, ValueError):
            skipped += 1
    log_dropped(job, skipped)
    if not (empty or result or changes):
        raise ValueError("no usable character observations")
    return changes if fields is CLASSIC else result


def classic(answer, ticket):
    rows = _read(answer, CLASSIC)
    accepted = json.loads(ticket.valid_changes(encoded(rows)))
    log_dropped("character.classic", len(rows) - len(accepted))
    if rows and not accepted:
        raise ValueError("no valid observations")
    return encoded(accepted)


def for_character(answer, fields, character):
    rows = _read(answer, fields, character=character)
    who = {"name": character, "perceived": True}
    for name in fields:
        if name in rows:
            who[name] = rows.pop(name)
    return {"characters": [who], **rows}


def maintenance(answer, fields):
    return _read(answer, fields)
