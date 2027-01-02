"""AoiDots model preferences. Admission, billing and hold checks precede ordering."""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
from math import inf
from functools import lru_cache

from .harness_routes import JOB_SCOPE_HARNESSES, job_scope_harness

SETTING_KEY = "agent_jobs.model_selection"
ASTRA, NEON = "gpt-6.3-astra", "gemini-4-neon"
OPUS, SONNET = "claude-opus-5-6", "claude-sonnet-5-6"
# Saved settings and frozen plans may still name the replaced Opus; it is
# rewritten to the current Opus on read and is never a selection candidate.
LEGACY_MODEL_IDS = {"claude-opus-5-5": OPUS, "claude-sonnet-5-5": SONNET}
#: The score a model needs for work it is given. How hard the work is decides, never what it is for.
FLOORS = {"light": 60, "standard": 70, "hard": 80}
#: A score beyond this is for hard work. The rest goes to a lighter model first.
AMPLE_SCORE = 85
#: What an assignee does. Its use only says which tools it needs.
WORK_ROLES = frozenset({"coding", "research", "worker", "review"})
SONNET_HIGH = WORK_ROLES | {"secretary", "librarian"}
#: The others each have a score of their own in the settings.
MINIMUM = {"desk": 80, "design": 80, "secretary": 75, "librarian": 75}
DEFAULT_ORDER = {role: [[model] for model in models] for role, models in {
    "desk": (ASTRA, NEON, OPUS),
    "design": (ASTRA, NEON, OPUS),
    "coding": (), "research": (), "worker": (), "review": (), "secretary": (SONNET,), "librarian": (SONNET,),
}.items()}
FREE = {"free_daily", "free_first", "free_fallback"}
#: A reservation keeps a route for the card that holds a whole request, which plans it. ``aoidots_choice`` keeps
#: it out of the parts and of easy requests.
RESERVED_ROLES = frozenset({"design"})
#: Saved settings may still name roles that no longer exist.
RETIRED_ROLES = frozenset({"supervisor", "team_lead", "verify"})
#: Kept for hard work alone. Claude Duet's allowance is the one the owner talks to Claude with.
HARD_ONLY = frozenset({
    # edition:personal begin personal-ai
    "claude_duet",
    # edition:personal end personal-ai
})
#: ``release`` of :func:`metadata`: the owner named the route, which is never automatic selection.
NOMINATED = "nominated"


def model_family(model):
    ident = str(model or "").strip().casefold().rsplit("/", 1)[-1]
    ident = LEGACY_MODEL_IDS.get(ident, ident)
    return next((base for base in (NEON, OPUS, SONNET)
                 if ident == base or ident.startswith(base + "-")), ident)


@lru_cache(maxsize=512)
def scope_model_for_route(model, executor=None, provider=None):
    """Return the selectable model ID behind a registered wire alias."""
    family = model_family(model)
    if family in (NEON, OPUS, SONNET):
        return family
    if executor == "claude_code" and provider in (None, "claude-cli"):
        alias = {"opus": OPUS, "sonnet": SONNET}.get(family)
        if alias:
            return alias
    ident = str(model or "")
    if provider:
        from .model_ledger import DEFAULT_LEDGER
        known = {row.model_id for row in DEFAULT_LEDGER
                 if row.route.get("provider") == provider and row.route.get("model") == ident}
        if len(known) == 1:
            return known.pop()
    return ident


def job_model_scope(model, policy=None):
    return (policy or {}).get("job_model_scope", {}).get(model) or "all_jobs"


def route_role_banned(model, use, policy=None, *, executor=None, provider=None,
                      source_model=None, difficulty=None):
    """Preserve bans except the disclosed, exact allowance/role/hard Neon overlap."""
    banned = (policy or {}).get("roles", {}).get(use, {}).get("banned", ())
    if not banned:
        return False
    from . import purpose_selection
    purpose = purpose_selection.match(policy, executor, provider, model)
    # Do not remove the saved model-family ban: other routes, roles, difficulty,
    # a concrete wire ban, and reverting this allowance to legacy all retain it.
    if purpose_selection.permits_hard_neon_overlap(
            purpose, model, use, difficulty, executor=executor, provider=provider):
        banned = tuple(item for item in banned if item != NEON)
    return any(item and (item in banned or scope_model_for_route(item, executor, provider) in banned)
               for item in (model, source_model))


def reservation(model, policy=None, *, executor=None, provider=None):
    """Why this route is kept for the leading card, or None."""
    policy = policy or {}
    harness = job_scope_harness(executor, provider)
    if policy.get("job_harness_scope", {}).get(harness) == "lead_only":
        return "job_harness_reserved"
    family = model_family(model)
    # An opaque CLI default may choose from these aliases without a model
    # flag. Require a resolvable model when an explicit scope would matter.
    if not family and harness == "claude_code" and any(
            policy.get("job_model_scope", {}).get(item) == "lead_only" for item in (OPUS, SONNET)):
        return "job_model_reserved"
    scope_model = scope_model_for_route(model, executor, provider)
    if not family and executor in {
        # edition:personal begin personal-ai
        "gemini_web",
        # edition:personal end personal-ai
        "antigravity",
    }:
        scope_model = NEON  # preserve the restriction for a saved unqualified Neon entry
    return "job_model_reserved" if job_model_scope(scope_model, policy) == "lead_only" else None


def dispatch_block_reason(model, use, policy=None, *, executor=None, provider=None,
                          source_model=None, already_started=False, difficulty=None, config=None, release=None):
    """Apply current eligibility to sends, never to an already-started attempt's receipt.

    A reservation keeps a route for planning. The owner's own naming of it (``NOMINATED``)
    passes the reservation, and nothing else: bans, minimums and allowances still count.
    """
    if already_started:
        # The editable scope and the per-role recheck control only new sends.
        policy = {key: value for key, value in (policy or {}).items()
                  if key not in {"job_model_scope", "job_harness_scope", "purpose_allowance_policy", "roles"}}
    from . import purpose_selection
    purpose = purpose_selection.match(policy, executor, provider, model)
    if (executor in HARD_ONLY and not already_started and release != NOMINATED
            and not (use in WORK_ROLES and difficulty == "hard")):
        return "purpose_hard_only"
    if use not in RESERVED_ROLES and release != NOMINATED:
        if reason := reservation(model, policy, executor=executor, provider=provider):
            return reason
    if route_role_banned(model, use, policy, executor=executor, provider=provider,
                         source_model=source_model, difficulty=difficulty):
        return "role_banned"
    return purpose_selection.rejection(purpose, model, use, difficulty, policy, config)


def _defaults(role):
    efforts = {m: "high" for group in DEFAULT_ORDER[role] for m in group}
    if role == "desk":
        efforts[ASTRA] = "medium"
    if OPUS in efforts:
        efforts[OPUS] = "medium"
    if role in SONNET_HIGH:
        efforts[SONNET] = "high"
    return {**({"minimum": MINIMUM[role]} if role in MINIMUM else {}), "efforts": efforts, "banned": [], "reserve": []}


def without_retired(value):
    """Drop the fields that are constants now, so a settings copy saved before that stays valid."""
    if not isinstance(value, Mapping):
        return value
    value = {key: item for key, item in value.items()
             if key not in {"lead_models_only", "input_tokens", "output_tokens", "design_advisor_enabled",
                          "fable_replacement"}}
    for key in ("roles", "role_order"):
        if isinstance(value.get(key), Mapping):
            value[key] = {role: ({name: part for name, part in item.items()
                                  if name != "policy" and not (name == "minimum" and role in WORK_ROLES)}
                                 if key == "roles" and isinstance(item, Mapping) else item)
                          for role, item in value[key].items() if role not in RETIRED_ROLES}
    return value


def validate(value, ledger_ids=None):
    """Normalize version 2. Unversioned route preferences are migrated at the store boundary."""
    value = without_retired(value)
    if (not isinstance(value, Mapping) or value.get("version", 2) != 2
            or set(value) - {"version", "roles", "role_order", "job_model_scope", "job_harness_scope",
                             "purpose_allowance_policy", "free_trial_jobs"}):
        raise ValueError("モデル選出設定が不正です")
    # Rewrite replaced model IDs in saved settings (orders, efforts, bans,
    # reserves, scope) to their successor before any catalog check, so an
    # old snapshot stays saveable and the replaced model cannot be selected.
    def _migrated(items):
        seen = []
        for item in items:
            item = LEGACY_MODEL_IDS.get(item, item) if isinstance(item, str) else item
            if item not in seen:
                seen.append(item)
        return seen

    if isinstance(value.get("job_model_scope"), Mapping):
        value = {**value, "job_model_scope": {
            LEGACY_MODEL_IDS.get(k, k): v for k, v in value["job_model_scope"].items()}}
    if isinstance(value.get("role_order"), Mapping):
        value = {**value, "role_order": {
            role: [_migrated(group) if isinstance(group, list) else group
                   for group in groups] if isinstance(groups, list) else groups
            for role, groups in value["role_order"].items()}}
    if isinstance(value.get("roles"), Mapping):
        migrated_roles = {}
        for role, rule in value["roles"].items():
            if isinstance(rule, Mapping):
                rule = dict(rule)
                if isinstance(rule.get("efforts"), Mapping):
                    rule["efforts"] = {LEGACY_MODEL_IDS.get(k, k): v
                                       for k, v in rule["efforts"].items()}
                for field in ("banned", "reserve"):
                    if isinstance(rule.get(field), list):
                        rule[field] = _migrated(rule[field])
            migrated_roles[role] = rule
        value = {**value, "roles": migrated_roles}
    result = {"version": 2, "roles": {}, "role_order": {}}
    if "free_trial_jobs" in value:
        count = value["free_trial_jobs"]
        if type(count) is not int or not 0 <= count <= 100:
            raise ValueError("無料経路の初期仕事数は0〜100の整数で指定してください")
        result["free_trial_jobs"] = count
    scope = value.get("job_model_scope", {})
    if (not isinstance(scope, Mapping) or len(scope) > 500
            or any(not isinstance(model, str) or not model or len(model) > 200
                   or (ledger_ids is not None and model not in ledger_ids)
                   or choice not in ("lead_only", "all_jobs") for model, choice in scope.items())):
        raise ValueError("モデルの温存設定が不正です")
    # Do not populate or store an override for prior installations automatically.
    if "job_model_scope" in value:
        result["job_model_scope"] = dict(scope)
    harnesses = value.get("job_harness_scope", {})
    if (not isinstance(harnesses, Mapping)
            or any(ident not in JOB_SCOPE_HARNESSES or choice not in ("lead_only", "all_jobs")
                   for ident, choice in harnesses.items())):
        raise ValueError("プロバイダーの温存設定が不正です")
    if "job_harness_scope" in value:
        result["job_harness_scope"] = dict(harnesses)
    if "purpose_allowance_policy" in value:
        from . import purpose_selection
        result["purpose_allowance_policy"] = purpose_selection.validate(value["purpose_allowance_policy"])
    roles, orders = value.get("roles", {}), value.get("role_order", {})
    if any(not isinstance(d, Mapping) or set(d) - DEFAULT_ORDER.keys() for d in (roles, orders)):
        raise ValueError("役割が不正です")

    def ids(items):
        if (not isinstance(items, list) or len(items) > 500
                or any(not isinstance(i, str) or not i or len(i) > 200 or
                       (ledger_ids is not None and i not in ledger_ids) for i in items)
                or len(set(items)) != len(items)):
            raise ValueError("モデルIDが不正または重複しています")
        return list(items)

    for role, default_order in DEFAULT_ORDER.items():
        groups = orders.get(role, default_order)
        if not isinstance(groups, list) or any(not isinstance(g, list) or not g for g in groups):
            raise ValueError("優先グループが不正です")
        ids([i for group in groups for i in group])
        result["role_order"][role] = [list(g) for g in groups]
        defaults, custom = _defaults(role), roles.get(role, {})
        if not isinstance(custom, Mapping) or set(custom) - defaults.keys():
            raise ValueError("役割設定が不正です")
        rule = {**defaults, **custom}
        if role in MINIMUM and (type(rule["minimum"]) is not int or not 0 <= rule["minimum"] <= 100):
            raise ValueError("必要性能が不正です")
        efforts = rule["efforts"]
        if not isinstance(efforts, Mapping) or any(
                v not in ("minimal", "low", "medium", "high", "xhigh", "max", "ultra", "persistent") for v in efforts.values()):
            raise ValueError("推論強度が不正です")
        rule["efforts"] = {k: efforts[k] for k in ids(list(efforts))}
        rule["banned"], rule["reserve"] = ids(rule["banned"]), ids(rule["reserve"])
        if set(rule["reserve"]).intersection(rule["banned"]):
            raise ValueError("禁止と予備は同時に指定できません")
        result["roles"][role] = rule
    return result


def settings(config):
    from .team_composition import setting
    raw = setting(config, SETTING_KEY, {})
    if not isinstance(raw, Mapping) or raw.get("version") != 2:
        return validate({})
    # Older snapshots can contain the retired declaration list. It is not a selection input.
    return validate({key: value for key, value in raw.items() if key != "ethics_filter_models"})


def metadata(config, row, route, use, *, policy=None, release=None, difficulty=None):
    """Facts of one model for one role.

    ``release``: ``"nominated"`` for a route the owner pinned. It never lifts a ban, a minimum
    score, a disabled row, an allowance or a hold, which stay with their own checks.
    """
    policy = policy if policy is not None else settings(config)
    role = use if use in DEFAULT_ORDER else "worker"
    rule = policy["roles"][role]
    groups = policy["role_order"][role]
    model = row.model_id
    rank = next((i + 1 for i, g in enumerate(groups) if model in g), None)
    reserve = model in rule["reserve"]
    effort = rule["efforts"].get(model)
    wire = route.get("model") or model
    from . import purpose_selection
    provider = route.get("provider")
    blocked = dispatch_block_reason(wire, role, policy, executor=row.executor, provider=provider,
                                    source_model=model, difficulty=difficulty, config=config, release=release)
    purpose = purpose_selection.match(policy, row.executor, provider, wire)
    rank_group = purpose[0]["id"] if purpose and release != NOMINATED else None
    return {"selection_role": role, "model_id": model, "owner_rank": rank, "explicit": rank is not None,
            "minimum": floor(role, difficulty) if role in WORK_ROLES else rule["minimum"],
            "effort": effort, "banned": bool(blocked),
            **({"scope_block": blocked} if blocked and (blocked.startswith("purpose_")
                or blocked in {"job_model_reserved", "job_harness_reserved"}) else {}),
            **({"purpose_rank_group": rank_group} if rank_group else {}),
            "reserve": reserve,
            **({"duet_observed_model": row.observed_model_id} if getattr(row, "observed_model_id", None) else {})}


def floor(role, difficulty=None):
    """The score below which a model is only a reserve, when the settings name none. Unrated work counts as ordinary."""
    return MINIMUM[role] if role in MINIMUM else FLOORS.get(difficulty, FLOORS["standard"])


def prefer_free(role, *, easy):
    """Easy work goes to the renewable free routes first, whatever it is for."""
    return easy and role in WORK_ROLES


def sparing(role, difficulty):
    """Work that a lighter model does well enough: all but what is hard. What it is for does not count."""
    return role in WORK_ROLES and difficulty in ("light", "standard")


def _deadline(value):
    """Epoch seconds of a still-future expiry. Past, naive or unreadable values give no priority."""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
        except ValueError:
            return inf
    if not isinstance(value, datetime) or value.tzinfo is None:
        return inf
    stamp = value.timestamp()
    return stamp if stamp > datetime.now(timezone.utc).timestamp() else inf


def _key(route, difficulty, priorities, allow_free_priority):
    m, easy = route["ledger"], difficulty == "light"
    role = m.get("selection_role") or m.get("use")
    model = m.get("model_id") or route.get("model") or m["id"]
    score = m.get("score")
    performance = -score if score is not None else inf
    tier = m.get("billing_cost") or m.get("cost_tier")
    free = tier in FREE
    priority_key = (m["id"], role)
    direction = priorities.get(priority_key) if priorities is not None else m.get("priority")
    if role == "desk":
        direction = None
    reserve = m.get("reserve") or score is None or score < m.get("minimum", floor(role, difficulty))
    stage = int(reserve or direction == "avoid")
    m["stage"] = "reserve" if stage else "main"
    # Of one model that is free here and paid for there, the free one goes first.
    paid = {"prepaid", "purchased_credit", "metered", "paid"}
    costs = tier in paid or route.get("billing") in paid
    if stage:
        m["selection_reason"] = "reserve"
        return stage, performance, model, costs, m["id"]
    temporary = direction == "prefer"
    rank = getattr(priorities, "ranks", {}).get(priority_key) or m.get("priority_order") or 1
    explicit = m.get("owner_rank") or inf
    promote = allow_free_priority and free and prefer_free(role, easy=easy) and explicit == inf and not temporary
    expiry = None if costs else m.get("surplus_reset")
    deadline = _deadline(expiry)
    # Routes that lose allowance soon go first, in date order. Performance only breaks a tie.
    surplus = (deadline, performance) if deadline != inf else (inf, inf)
    # Who leads is the owner's choice before it is a way to use up an allowance.
    ranked = role == "design" and explicit != inf
    slow = False
    # edition:personal begin personal-ai
    # Each answer takes minutes. It stands behind those that answer at once, unless the owner puts it elsewhere.
    slow = m.get("executor") == "gpt_dots"
    # edition:personal end personal-ai
    spares = sparing(role, difficulty)
    # Beyond this week's pace: behind everyone for what is not hard, and only a tie-break for hard work.
    ahead, ample = bool(m.get("ahead_of_week")), score > AMPLE_SCORE
    m["selection_reason"] = ("temporary" if temporary else "surplus" if deadline != inf and not ranked
                             else "explicit" if explicit != inf
                             else "easy_free" if promote else "sparing" if spares else "automatic")
    return (0, rank if temporary else inf, explicit if role == "design" else 0, surplus, explicit, not promote, slow,
            spares and ahead, spares and ample, performance, ahead, model, costs, m["id"])


def explicit_pair(first, second):
    return bool(first.get("explicit") and second.get("explicit") and
                first.get("model_id") !=
                second.get("model_id")
                and first.get("stage") == second.get("stage") == "main")


def one_per_allowance(routes, policy=None, priorities=None):
    """Split routes into those worth a place and those a better model makes pointless.

    Models that share one allowance run out together, so a weaker one is no fallback for the better one and only uses it
    up for less. It has a place only while the better one cannot work: held after a failure, banned, kept for leading or
    avoided. A balance is left alone, because there each model has its own price. ``routes`` are those that may start now.
    """
    def said(route):
        m = route["ledger"]
        found = priorities.get((m["id"], m.get("selection_role") or m.get("use"))) if priorities is not None else None
        return found or m.get("priority")

    def pool(route):
        m = route["ledger"]
        return None if m.get("billing_cost") == "metered" or m.get("score") is None else tuple(
            sorted(m.get("allowance_ids") or ())) or None
    best = {}
    for route in routes:
        m, key = route["ledger"], pool(route)
        if key and not m.get("banned") and said(route) != "avoid" and not reservation(
                route.get("model"), policy, executor=m.get("executor"), provider=route.get("provider")):
            best[key] = max(best.get(key, 0), m["score"])
    kept, pointless = [], []
    for route in routes:
        weaker = route["ledger"].get("score") is not None and route["ledger"]["score"] < best.get(pool(route), 0)
        (pointless if weaker and said(route) != "prefer" and not route["ledger"].get("owner_rank") else kept).append(route)
    return kept, pointless


def order(routes, *, easy=False, tier=None, priorities=None, allow_free_priority=True):
    """Retain alternatives for re-selection. Each call recomputes representatives from eligible routes.

    ``tier``: how hard the work is. Without it the order goes by performance alone.
    """
    tier = "light" if easy else tier
    candidates = [r for r in routes if not r["ledger"].get("banned")]
    candidates.sort(key=lambda r: _key(r, r.get("tier", tier), priorities, allow_free_priority))
    group_positions = {}
    for index, route in enumerate(candidates):
        if group := route["ledger"].get("purpose_rank_group"):
            group_positions.setdefault(group, []).append(index)
    for positions in group_positions.values():
        # Only replace this allowance's own slots. Existing order between
        # different allowances, fees, and tie-breaking remain unchanged.
        ranked = sorted((candidates[i] for i in positions), key=lambda route: (
            -route["ledger"]["score"] if route["ledger"].get("score") is not None else inf))
        for index, route in zip(positions, ranked):
            candidates[index] = route
    representatives = {}
    result = []
    seen = set()
    for route in candidates:
        m = route["ledger"]
        if m["id"] in seen:
            continue
        seen.add(m["id"])
        pools = m.get("allowance_ids") or ()
        m["alternative"] = any(
            not explicit_pair(m, peer)
            for pool in pools for peer in representatives.get(pool, ())
        )
        if not m["alternative"]:
            for pool in pools:
                representatives.setdefault(pool, []).append(m)
        result.append(route)
    return result
