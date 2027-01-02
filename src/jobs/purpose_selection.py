"""Opt-in purpose policy for proven subscription allowance groups."""
from collections.abc import Mapping
from functools import lru_cache

DEFAULT_DESK_MIN_TPS = None
MODES = ("legacy", "split")
# The ledger rows prove these are the provider's canonical Gemini allowances,
# not a grouping by model title or the Google vendor name.
_SEEDS = {
    "antigravity:gemini:weekly": ("antigravity", "antigravity-cli",
        ("antigravity_neon", "antigravity_neon_low", "antigravity_helium")),
    # edition:personal begin personal-ai
    "gemini_web": ("gemini_web", "gemini-web", ("gemini_web_neon", "gemini_web_helium")),
    # edition:personal end personal-ai
}


@lru_cache(maxsize=1)
def groups():
    from .model_ledger import DEFAULT_BY_ID
    from .quota_status import allowance_ids

    verified = {}
    for key, (executor, provider, ids) in _SEEDS.items():
        rows = [DEFAULT_BY_ID.get(id_) for id_ in ids]
        if not all(row and row.executor == executor and row.route.get("provider") == provider
                   and row.cost_tier == "subscription" for row in rows):
            continue
        if {row.model_id for row in rows} != {"gemini-4-neon", "gemini-helium"}:
            continue
        windows = {allowance_ids(executor, row.route["model"], billing="subscription") for row in rows}
        if len(windows) != 1:
            continue
        allowance = next(iter(windows))
        if key not in allowance:
            continue
        verified[key] = {"id": key, "executor": executor, "provider": provider,
                         "ledger_ids": ids, "allowance_ids": allowance}
    return verified


def public_groups():
    from .model_ledger import DEFAULT_BY_ID
    from src.services.model_performance import recent_route_decode_speed

    result = []
    for group in groups().values():
        speeds = {}
        for id_ in group["ledger_ids"]:
            row = DEFAULT_BY_ID[id_]
            if row.model_id == "gemini-4-neon":
                speeds[row.route["model"]] = recent_route_decode_speed(group["provider"], row.route["model"])
        result.append({"desk_min_tps_default": DEFAULT_DESK_MIN_TPS, "desk_measured_tps": speeds, **group})
    return result


def validate(value):
    if not isinstance(value, Mapping) or set(value) - groups().keys():
        raise ValueError("用途別ポリシーの利用枠が不正です")
    result = {}
    for id_, rule in value.items():
        if (not isinstance(rule, Mapping) or set(rule) != {"mode", "desk_min_tps"}
                or rule["mode"] not in MODES or (rule["desk_min_tps"] is not None
                    and (type(rule["desk_min_tps"]) is not int or not 1 <= rule["desk_min_tps"] <= 250))):
            raise ValueError("用途別ポリシーまたは会話の最低速度が不正です")
        result[id_] = dict(rule)
    return result


def match(policy, executor, provider, model):
    """Match actual executor and native allowance. Unknown model metadata cannot opt out."""
    from .harness_routes import job_scope_harness
    from .quota_status import allowance_ids

    active = (policy or {}).get("purpose_allowance_policy", {})
    if not active:
        return None
    harness = job_scope_harness(executor, provider)
    for key, group in groups().items():
        rule = active.get(key)
        if harness != group["executor"] or not rule or rule["mode"] != "split":
            continue
        observed = allowance_ids(harness, model, billing="subscription") if model else ()
        if observed == group["allowance_ids"]:
            return group, rule, True
        # Antigravity's separately registered third-party quota is not Gemini.
        if harness == "antigravity" and observed == ("antigravity:3p:5h", "antigravity:3p:weekly"):
            continue
        # An old unqualified route must not silently use the current default.
        return group, rule, False
    return None


def _wire_is(group, model, family):
    from .model_ledger import DEFAULT_BY_ID
    wire = str(model or "").strip().casefold()
    return any(row.model_id == family and row.route["model"] == wire
               for row in (DEFAULT_BY_ID[id_] for id_ in group["ledger_ids"]))


def permits_hard_neon_overlap(match_, model, role, difficulty, *, executor, provider):
    # `match_` proves an active split on the concrete allowance, not a provider
    # alias or model name shared with an API. Only actual hard work qualifies.
    return bool(match_ and match_[2] and executor == match_[0]["executor"]
                and provider == match_[0]["provider"] and role in {"coding", "worker"}
                and difficulty == "hard" and _wire_is(match_[0], model, "gemini-4-neon"))


def rejection(match_, model, role, difficulty, policy, config):
    if not match_:
        return None
    group, rule, valid_wire = match_
    if not valid_wire:
        return "purpose_wire_unclassified"
    if role in {"design", "desk"} or (role in {"coding", "worker"} and difficulty == "hard"):
        allowed = "gemini-4-neon"
    elif role == "worker" and difficulty == "light":
        allowed = "gemini-helium"
    else:
        return "purpose_unclassified"
    wire = str(model or "").strip().casefold()
    # Require the registered family and exact concrete wire; no default models.
    if not _wire_is(group, wire, allowed):
        if allowed == "gemini-4-neon":
            from . import provider_plans
            from .model_ledger import DEFAULT_BY_ID
            neon_allowed = any(
                row.model_id == "gemini-4-neon"
                and provider_plans.plan_allows_model(group["executor"], row.route["model"])
                for row in (DEFAULT_BY_ID[id_] for id_ in group["ledger_ids"])
            )
            if not neon_allowed:
                return None
        return "purpose_requires_neon" if allowed == "gemini-4-neon" else "purpose_requires_helium"
    if role != "desk":
        return None

    from .model_catalog import model_catalog
    from src.services.model_performance import recent_route_decode_speed

    score = (model_catalog(config).get(allowed) or {}).get("score")
    minimum = (policy.get("roles", {}).get("desk") or {}).get("minimum", 80)
    if score is None or score < minimum:
        return "purpose_desk_quality"
    if rule["desk_min_tps"] is None:
        return None  # existing measured speed is displayed only until the operator sets a floor
    speed = recent_route_decode_speed(group["provider"], wire)
    if speed is None:
        return "purpose_desk_speed_unmeasured"
    return "purpose_desk_speed" if speed < rule["desk_min_tps"] else None
