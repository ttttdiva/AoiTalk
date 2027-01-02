"""Drop what no screen shows and nothing runs.

* A policy revision keeps only the fields that have an effect.
* Tables of the removed automation rules. They were filled only through an API that no client called.
  Personal-only tables of the removed personal features are dropped in their own sections.

Downgrade restores empty columns only; the dropped tables do not come back.
"""

import hashlib
import json
import uuid

import sqlalchemy as sa
from alembic import op

revision = "20261228_tidy_business"
down_revision = "20261227_drop_agent_teams"
branch_labels = None
depends_on = None

# edition:personal begin crowdworks
ACTION_TYPE = "engagement.submit_application"
CONSTRAINT_DEFAULTS = {
    "search_urls": ["https://crowdworks.jp/public/jobs/"],
    "scan_interval_minutes": 180,
    "max_pages_per_scan": 3,
    "min_expected_profit": 0.0,
    "min_profit_per_hour": 0.0,
}
# edition:personal end crowdworks
ACTION_COLUMNS = ("authorization_mode", "action_policy_id", "action_policy_revision_id", "action_policy_hash",
                  "automation_rule_revision_id", "dedupe_key", "source_event_id", "action_position")
POLICY_COLUMNS = ("authorization_mode", "dedupe_window_seconds", "fallback_behavior", "active_from", "active_until",
                  "registry_schema_version", "registry_adapter_key", "registry_adapter_version")
# edition:personal begin sns
PERSONA_COLUMNS = ("niche", "visual_identity", "adult_policy", "monetization_policy", "default_language",
                   "image_production_policy", "video_production_policy", "public_aliases")
ACCOUNT_COLUMNS = ("locale", "timezone", "supported_content_modes", "disclosure_defaults", "rating_defaults")
RECIPE_COLUMNS = ("human_review_policy", "provenance_retention_policy")
# edition:personal end sns
# Children first.
TABLES = (
    "agent_automation_rule_discovery_cursors", "agent_automation_discovery_cursors",
    "agent_automation_rule_actions", "agent_automation_rule_revisions", "agent_automation_rules",
    "integration_credential_audit_events", "integration_credentials",
)
# edition:personal begin sns
# Children first.
TABLES += (
    "media_automation_runs", "media_automation_program_revisions", "media_automation_programs",
    "media_experiment_result_metric_inputs", "media_experiment_results", "media_experiments",
    "media_learning_proposals",
    "media_cost_allocations", "media_revenue_cost_records", "media_cost_entries", "media_revenue_events",
    "media_metric_ingestion_runs", "media_metric_snapshots",
    "media_persona_bulk_draft_slots", "media_persona_bulk_drafts",
)
# edition:personal end sns


def _sha256_json(value):
    return hashlib.sha256(json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _drop_columns(table, columns, checks=(), indexes=()):
    present = {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}
    for index in indexes:
        op.execute(sa.text(f"DROP INDEX IF EXISTS {index}"))
    for check in checks:
        op.execute(sa.text(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {check}"))
    for column in columns:
        if column in present:
            op.drop_column(table, column)


# edition:personal begin crowdworks
def _policies(bind):
    policy = sa.table("agent_action_policies", sa.column("id", sa.Uuid()), sa.column("state"), sa.column("created_at"))
    revision_table = sa.table(
        "agent_action_policy_revisions", sa.column("id", sa.Uuid()), sa.column("policy_id", sa.Uuid()),
        sa.column("version"), sa.column("action_type"), sa.column("connection_id", sa.Uuid()), sa.column("constraints", sa.JSON),
        sa.column("rate_limit", sa.JSON),
        sa.column("content_hash"))
    latest = {}
    for row in bind.execute(sa.select(revision_table).order_by(revision_table.c.version)).mappings():
        latest[row["policy_id"]] = row
    kept, stale = {}, []
    # 動いている方、同じなら新しい方を残す。
    rows = sorted(bind.execute(sa.select(policy)).mappings(),
                  key=lambda row: (row["state"] == "active", str(row["created_at"])), reverse=True)
    for row in rows:
        current = latest.get(row["id"])
        if (row["state"] == "retired" or current is None or current["action_type"] != ACTION_TYPE
                or current["connection_id"] is None):
            stale.append((row["id"], None))
        elif current["connection_id"] in kept:
            stale.append((row["id"], kept[current["connection_id"]]["policy_id"]))
        else:
            kept[current["connection_id"]] = current
    for policy_id, keeper in stale:
        for prefix in ("crowdworks:scan:", "crowdworks:monitor:"):
            _move_runs(bind, prefix + str(policy_id), prefix + str(keeper) if keeper else None)
        bind.execute(sa.delete(revision_table).where(revision_table.c.policy_id == policy_id))
        bind.execute(sa.delete(policy).where(policy.c.id == policy_id))
    for current in kept.values():
        bind.execute(sa.delete(revision_table).where(
            revision_table.c.policy_id == current["policy_id"], revision_table.c.id != current["id"]))
        saved = current["constraints"] or {}
        constraints = {key: saved.get(key, default) for key, default in CONSTRAINT_DEFAULTS.items()}
        constraints["scan_interval_minutes"] = CONSTRAINT_DEFAULTS["scan_interval_minutes"]
        for key in ("min_expected_profit", "min_profit_per_hour"):
            constraints[key] = max(0.0, float(constraints[key] or 0))
        content = {"policy_id": str(current["policy_id"]), "action_type": current["action_type"],
                   "connection_id": str(current["connection_id"]), "constraints": constraints,
                   "rate_limit": current["rate_limit"]}
        bind.execute(sa.update(revision_table).where(revision_table.c.id == current["id"]).values(
            constraints=constraints, content_hash=_sha256_json(content)))


def _move_runs(bind, old_key, new_key):
    """Move the runs of one system automation to another, then delete the empty row."""
    names = [column["name"] for column in sa.inspect(bind).get_columns("automation_definitions")]
    types = {"id": sa.Uuid()}
    definition = sa.table("automation_definitions", *(sa.column(name, types.get(name)) for name in names))
    run = sa.table("automation_runs", sa.column("id", sa.Uuid()), sa.column("definition_id", sa.Uuid()),
                   sa.column("trigger_key"))
    for old in bind.execute(sa.select(definition).where(definition.c.system_key == old_key)).mappings().all():
        if new_key:
            target = bind.scalar(sa.select(definition.c.id).where(
                definition.c.system_key == new_key, definition.c.owner_user_id == old["owner_user_id"]))
            if target is None:
                target = uuid.uuid5(uuid.NAMESPACE_URL, "aoitalk:system:" + new_key)
                bind.execute(sa.text(
                    "INSERT INTO automation_definitions (id, system_key, {0}) SELECT :id, :key, {0} "
                    "FROM automation_definitions WHERE id = :old".format(
                        ", ".join(name for name in names if name not in ("id", "system_key")))
                ).bindparams(sa.bindparam("id", type_=sa.Uuid()), sa.bindparam("old", type_=sa.Uuid())),
                    {"id": target, "key": new_key, "old": old["id"]})
            taken = _trigger_keys(bind, run, target)
            for row in bind.execute(sa.select(run.c.id, run.c.trigger_key).where(
                    run.c.definition_id == old["id"])).all():
                key = row.trigger_key if row.trigger_key not in taken else f"moved:{old['id']}:{row.trigger_key}"[:255]
                bind.execute(sa.update(run).where(run.c.id == row.id).values(definition_id=target, trigger_key=key))
        elif bind.scalar(sa.select(sa.func.count()).select_from(run).where(run.c.definition_id == old["id"])):
            continue  # 引き継ぎ先の無い実行記録は、取り込んだ案件の記録と一緒に残す。
        bind.execute(sa.delete(definition).where(definition.c.id == old["id"]))


def _trigger_keys(bind, run, definition_id):
    return set(bind.scalars(sa.select(run.c.trigger_key).where(run.c.definition_id == definition_id)))
# edition:personal end crowdworks


# edition:personal begin sns
def _account_hashes(bind):
    """The digest is recomputed before publishing, so it follows the fields that remain."""
    names = ("display_name", "publish_capability", "media_capability", "analytics_capability",
             "credential_status", "remote_url", "adapter_ref")
    table = sa.table("media_platform_account_revisions", sa.column("id", sa.Uuid()), sa.column("content_hash"),
                     *(sa.column(name) for name in names))
    for row in bind.execute(sa.select(table)).mappings().all():
        bind.execute(sa.update(table).where(table.c.id == row["id"]).values(
            content_hash=_sha256_json({name: row[name] for name in names})))
# edition:personal end sns


def upgrade():
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())

    _drop_columns("external_actions", ACTION_COLUMNS,
                  checks=("ck_external_actions_authorization_mode", "ck_external_actions_action_position",
                          "ck_external_actions_bounded_provenance"),
                  indexes=("ix_external_actions_dedupe_key", "ix_external_actions_policy_dedupe_created"))
    for name in TABLES:
        if name in tables:
            op.drop_table(name)
    # A revision was frozen because actions referred to it. Nothing does any more, and a removed
    # connection takes its conditions with it.
    for trigger in ("immutable", "no_truncate"):
        op.execute(sa.text(f"DROP TRIGGER IF EXISTS agent_action_policy_revisions_{trigger} "
                           "ON agent_action_policy_revisions"))
    # edition:personal begin sns
    for name in ("media_metric_snapshots", "media_metric_ingestion_runs", "media_revenue_events",
                 "media_experiment_results", "media_experiment_result_metric_inputs"):
        op.execute(sa.text(f"DROP FUNCTION IF EXISTS {name}_immutable()"))
    # edition:personal end sns

    # edition:personal begin crowdworks
    _policies(bind)
    # edition:personal end crowdworks
    _drop_columns("agent_action_policy_revisions", POLICY_COLUMNS, checks=tuple(
        "ck_agent_action_policy_revisions_" + name
        for name in ("authorization_mode", "dedupe_window", "fallback_behavior", "dates")))

    # edition:personal begin sns
    _drop_columns("media_persona_revisions", PERSONA_COLUMNS)
    _drop_columns("media_platform_account_revisions", ACCOUNT_COLUMNS,
                  checks=("ck_media_platform_account_revisions_timezone",))
    _account_hashes(bind)
    _drop_columns("media_creative_recipe_revisions", RECIPE_COLUMNS)
    # edition:personal end sns


def downgrade():
    restored = (
        ("external_actions", (
            sa.Column("authorization_mode", sa.String(24), nullable=False, server_default="human_approval"),
            sa.Column("action_policy_id", sa.Uuid()), sa.Column("action_policy_revision_id", sa.Uuid()),
            sa.Column("action_policy_hash", sa.String(64)), sa.Column("automation_rule_revision_id", sa.Uuid()),
            sa.Column("dedupe_key", sa.String(255)), sa.Column("source_event_id", sa.Uuid()),
            sa.Column("action_position", sa.Integer()))),
        ("agent_action_policy_revisions", (
            sa.Column("authorization_mode", sa.String(24), nullable=False, server_default="human_approval"),
            sa.Column("dedupe_window_seconds", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("fallback_behavior", sa.String(24), nullable=False, server_default="require_approval"),
            sa.Column("active_from", sa.DateTime()), sa.Column("active_until", sa.DateTime()),
            sa.Column("registry_schema_version", sa.String(32), nullable=False, server_default="1"),
            sa.Column("registry_adapter_key", sa.String(128)), sa.Column("registry_adapter_version", sa.String(32)))),
    )
    # edition:personal begin sns
    restored += (
        ("media_persona_revisions", (
            sa.Column("niche", sa.Text()), sa.Column("visual_identity", sa.JSON()),
            sa.Column("adult_policy", sa.String(32)), sa.Column("monetization_policy", sa.JSON()),
            sa.Column("default_language", sa.String(16)), sa.Column("image_production_policy", sa.JSON()),
            sa.Column("video_production_policy", sa.JSON()), sa.Column("public_aliases", sa.JSON()))),
        ("media_platform_account_revisions", (
            sa.Column("locale", sa.String(64)), sa.Column("timezone", sa.String(64)),
            sa.Column("supported_content_modes", sa.JSON()), sa.Column("disclosure_defaults", sa.JSON()),
            sa.Column("rating_defaults", sa.JSON()))),
        ("media_creative_recipe_revisions", (
            sa.Column("human_review_policy", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
            sa.Column("provenance_retention_policy", sa.JSON(), nullable=False, server_default=sa.text("'{}'")))),
    )
    # edition:personal end sns
    for table, columns in restored:
        for column in columns:
            op.add_column(table, column)
