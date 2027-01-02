"""Canonical, non-secret physical VM identifiers and read-only catalogue state."""

import hashlib
import json
from collections.abc import Mapping
from src.jobs.team_composition import setting

_ALIASES = {
    # edition:personal begin personal-ai
    "gpt-dots": "gpt_dots",
    "gpt_dots": "gpt_dots",
    "muse-remote": "muse",
    "muse-chat": "muse",
    "muse": "muse",
    "grok-bot": "grok_bot",
    "grok_bot": "grok_bot",
    # edition:personal end personal-ai
    "pickle": "pickle",
    "cue": "cue",
    # edition:personal begin personal-ai
    "claude-duet": "claude_duet",
    "claude_duet": "claude_duet",
    # edition:personal end personal-ai
}

# Operator estimates, independent of CPU count and parent-session concurrency.
VM_SUBAGENT_SLOTS = {
    # edition:personal begin personal-ai
    "claude_duet": 8, "gpt_dots": 6, "grok_bot": 5,
    "muse": 10, "pickle": 5, "cue": 5,
    # edition:personal end personal-ai
}


def vm_subagent_slots(adapter):
    adapter = _ALIASES.get(str(adapter).lower())
    if not adapter:
        raise ValueError("unknown VM adapter")
    return VM_SUBAGENT_SLOTS[adapter]


def resolve_vm_target(adapter, config=None):
    """Return the stable ledger ID for a physical VM.

    Identifiers are hashed before entering the public resource catalogue.
    """
    adapter = _ALIASES.get(str(adapter).lower())
    if not adapter:
        raise ValueError("unknown VM adapter")
    physical = None
    # edition:personal begin personal-ai
    physical = setting(config, "remote_targets.muse.vm_id") if adapter == "muse" else None
    # edition:personal end personal-ai
    physical = physical or "default:" + adapter
    digest = hashlib.sha256(physical.strip().encode("utf-8")).hexdigest()
    return "vm:" + digest


def conversation_target(adapter, config=None):
    """Internal evidence and exclusion scope. No physical allocation."""
    adapter = _ALIASES[adapter]
    # edition:personal begin personal-ai
    if adapter == "muse":
        # Authentication belongs to the Muse destination, independently
        # of optional aliases for physical equipment.
        target = setting(config, "remote_targets.muse.vm_id") or "default:muse"
        return "conversation:muse:" + hashlib.sha256(target.strip().encode()).hexdigest()
    # edition:personal end personal-ai
    return "conversation:" + adapter


def held_target(needs, adapter, config=None):
    """Resume only a matching current or pre-separation receipt."""
    if len(needs) != 1:
        return None
    rid = needs[0].get("resource_id")
    if rid and rid in (conversation_target(adapter, config), resolve_vm_target(adapter, config)):
        return rid
    return None


def vm_slots(adapter, config=None):
    """Capacity of explicitly requested equipment only."""
    from src.jobs.model_ledger import concurrency_of

    adapter = _ALIASES.get(str(adapter).lower())
    if not adapter:
        raise ValueError("unknown VM adapter")
    # Each connector is bound to a single persistent conversation.
    if adapter in {
        "pickle",
        "cue",
        # edition:personal begin personal-ai
        "claude_duet",
        # edition:personal end personal-ai
    }:
        return 1
    return concurrency_of(config, adapter)


def vm_mode(slots):
    return "capacity" if slots > 1 else "exclusive"


def vm_rows(config=None):
    # edition:personal begin personal-ai
    from src.jobs.team_detection import gpt_dots_readiness
    from src.services.muse_sign_in_service import _state_path

    ready, reason, _ = gpt_dots_readiness(config)
    muse = setting(config, "remote_targets.muse", {})
    muse = muse if isinstance(muse, Mapping) else {}
    try:
        status = json.loads(_state_path().read_text(encoding="utf-8")).get("status")
    except (OSError, ValueError, TypeError, AttributeError):
        status = "unknown"
    configured = bool(
        muse.get("enabled") and muse.get("vm_id") and muse.get("state_root")
    )
    from src.services.grok_bot_chat_service import resolve_grok_bot_chat_settings

    from src.services.cue_transport import cue_ready
    from src.services.pickle_transport import pickle_ready
    from src.services import claude_duet_transport as duet

    grok_settings, _ = resolve_grok_bot_chat_settings(config)
    states = {
        "grok_bot": (grok_settings is not None, "ready" if grok_settings is not None else "unconfigured"),
        "gpt_dots": (
            ready,
            "ready"
            if ready
            else ("unconfigured" if reason == "not_configured" else "offline"),
        ),
        "muse": (
            configured and status == "ok",
            "unconfigured"
            if not configured
            else (
                "ready"
                if status == "ok"
                else "signin_required"
                if status == "sign_in_required"
                else "offline"
            ),
        ),
    }
    for adapter, configured in (("pickle", pickle_ready(config)), ("cue", cue_ready(config))):
        states[adapter] = (configured, "ready" if configured else "unconfigured")
    duet_online = duet.transport_ready(config)
    duet_ready = duet_online and duet.ready(config)
    states["claude_duet"] = (
        duet_online, "ready" if duet_ready else "allowance" if duet_online else "offline"
    )
    rows = {}
    slots = {adapter: vm_slots(adapter, config) for adapter in states}
    for adapter, name, kind in [
        ("gpt_dots", "GPT dots VM", "gpt_dots_vm"),
        ("muse", "Muse VM", "muse_vm"),
        ("grok_bot", "Grok Bot VM", "grok_bot_vm"),
        ("pickle", "Pickle VM", "pickle_vm"),
        ("cue", "Cue VM", "cue_vm"),
        ("claude_duet", "Claude Duet VM", "claude_duet_vm"),
    ]:
        rid = resolve_vm_target(adapter, config)
        online, label = states[adapter]
        rows[rid] = dict(
            id=rid,
            kind="vm",
            name=name,
            mode=vm_mode(slots[adapter]),
            slots=slots[adapter],
            vram_mb=0,
            details={"public_kind": kind, "subagent_slots": vm_subagent_slots(adapter)},
            snapshot={
                **({"duet_ready": duet_ready} if adapter == "claude_duet" else {}),
                "offline": not online,
                "requires_signin": label == "signin_required",
                "status": label,
            },
        )
    return list(rows.values())
    # edition:personal end personal-ai
    return []
