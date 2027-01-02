"""41共有キャラクター正本のowner別immutable保存基盤。

既存Characterテーブルは変更しない。profile.owner='41'とは別に、認証済み
user IDを保存する。consumer adoption/local snapshotは対象外。
Validated using a disposable synthetic PostgreSQL database.
Production application remains a separate deployment step.
"""

from alembic import op

revision = "20261107_0001_shared_chars"
down_revision = "20261107_0002_notif_proj_null"
branch_labels = None
depends_on = None

# Frozen DDL; do not import mutable application models from migrations.
_DDL = (
    "CREATE TABLE shared_character_identities (\n\towner_user_id VARCHAR(255) NOT NULL, \n\tshared_id UUID NOT NULL, \n\tkind VARCHAR(16) NOT NULL, \n\thead_revision_id UUID NOT NULL, \n\thead_revision BIGINT NOT NULL, \n\thead_checksum VARCHAR(64) NOT NULL, \n\tupdated_at VARCHAR(27) NOT NULL, \n\twithdrawn BOOLEAN DEFAULT false NOT NULL, \n\tPRIMARY KEY (owner_user_id, shared_id), \n\tCONSTRAINT uq_sc_identity_kind UNIQUE (owner_user_id, shared_id, kind), \n\tCONSTRAINT ck_sc_identity_kind CHECK (kind IN ('general', 'u1')), \n\tCONSTRAINT ck_sc_head_number CHECK (head_revision BETWEEN 1 AND 9007199254740991)\n)",
    "CREATE TABLE shared_character_revisions (\n\towner_user_id VARCHAR(255) NOT NULL, \n\trevision_id UUID NOT NULL, \n\tshared_id UUID NOT NULL, \n\tkind VARCHAR(16) NOT NULL, \n\trevision BIGINT NOT NULL, \n\tprevious_revision_id UUID, \n\tprevious_revision BIGINT, \n\tcanonical_checksum VARCHAR(64) NOT NULL, \n\tprofile JSONB NOT NULL, \n\tcreated_at VARCHAR(27) NOT NULL, \n\tPRIMARY KEY (owner_user_id, revision_id), \n\tCONSTRAINT uq_sc_revision_number UNIQUE (owner_user_id, shared_id, revision), \n\tCONSTRAINT uq_sc_revision_link UNIQUE (owner_user_id, shared_id, revision_id, revision), \n\tCONSTRAINT uq_sc_revision_head UNIQUE (owner_user_id, shared_id, revision_id, revision, canonical_checksum), \n\tCONSTRAINT ck_sc_revision_number CHECK (revision BETWEEN 1 AND 9007199254740991), \n\tCONSTRAINT ck_sc_revision_previous CHECK ((revision = 1 AND previous_revision_id IS NULL AND previous_revision IS NULL) OR (revision > 1 AND previous_revision_id IS NOT NULL AND previous_revision IS NOT NULL AND previous_revision = revision - 1)), \n\tCONSTRAINT fk_sc_revision_identity FOREIGN KEY(owner_user_id, shared_id, kind) REFERENCES shared_character_identities (owner_user_id, shared_id, kind) ON DELETE RESTRICT, \n\tCONSTRAINT fk_sc_revision_previous FOREIGN KEY(owner_user_id, shared_id, previous_revision_id, previous_revision) REFERENCES shared_character_revisions (owner_user_id, shared_id, revision_id, revision) ON DELETE RESTRICT\n)",
    "CREATE TABLE shared_character_operations (\n\towner_user_id VARCHAR(255) NOT NULL, \n\toperation_key VARCHAR(200) NOT NULL, \n\tkind VARCHAR(16) NOT NULL, \n\tfingerprint VARCHAR(64) NOT NULL, \n\tresult_id UUID NOT NULL, \n\tPRIMARY KEY (owner_user_id, operation_key), \n\tCONSTRAINT ck_sc_operation_kind CHECK (kind = 'register'), \n\tCONSTRAINT fk_sc_operation_result FOREIGN KEY(owner_user_id, result_id) REFERENCES shared_character_revisions (owner_user_id, revision_id) ON DELETE RESTRICT\n)",
    "ALTER TABLE shared_character_identities ADD CONSTRAINT fk_sc_identity_head FOREIGN KEY(owner_user_id, shared_id, head_revision_id, head_revision, head_checksum) REFERENCES shared_character_revisions (owner_user_id, shared_id, revision_id, revision, canonical_checksum) DEFERRABLE INITIALLY DEFERRED",
    "ALTER TABLE shared_character_identities ADD CONSTRAINT ck_sc_owner_nonempty CHECK (length(btrim(owner_user_id)) > 0)",
    "ALTER TABLE shared_character_identities ADD CONSTRAINT ck_sc_head_checksum CHECK (head_checksum ~ '^[0-9a-f]{64}$')",
    "ALTER TABLE shared_character_revisions ADD CONSTRAINT ck_sc_checksum CHECK (canonical_checksum ~ '^[0-9a-f]{64}$')",
    "ALTER TABLE shared_character_operations ADD CONSTRAINT ck_sc_operation_fingerprint CHECK (fingerprint ~ '^[0-9a-f]{64}$')",
    "ALTER TABLE shared_character_operations ADD CONSTRAINT ck_sc_operation_key CHECK (length(btrim(operation_key)) > 0)",
    "ALTER TABLE shared_character_revisions ADD CONSTRAINT ck_sc_profile_shape CHECK (\n    jsonb_typeof(profile) = 'object'\n    AND profile ?& ARRAY['shared_id', 'kind', 'base_shared_id', 'management_name', 'name', 'aliases', 'description', 'personality_summary', 'tone', 'example_messages', 'appearance', 'representative_asset', 'owner']\n    AND profile - ARRAY['shared_id', 'kind', 'base_shared_id', 'management_name', 'name', 'aliases', 'description', 'personality_summary', 'tone', 'example_messages', 'appearance', 'representative_asset', 'owner']::text[] = '{}'::jsonb\n    AND profile->>'owner' IS NOT DISTINCT FROM '41'\n    AND profile->>'kind' IS NOT DISTINCT FROM kind\n    AND profile->>'shared_id' IS NOT DISTINCT FROM shared_id::text\n)",
    "CREATE FUNCTION shared_character_reject_mutation() RETURNS trigger LANGUAGE plpgsql AS $$\nBEGIN\n    RAISE EXCEPTION 'shared character revisions and operations are immutable' USING ERRCODE = '23514';\nEND;\n$$",
    "CREATE TRIGGER sc_revision_immutable BEFORE UPDATE OR DELETE ON shared_character_revisions\nFOR EACH ROW EXECUTE FUNCTION shared_character_reject_mutation()",
    "CREATE TRIGGER sc_operation_immutable BEFORE UPDATE OR DELETE ON shared_character_operations\nFOR EACH ROW EXECUTE FUNCTION shared_character_reject_mutation()",
    "CREATE FUNCTION shared_character_guard_identity() RETURNS trigger LANGUAGE plpgsql AS $$\nBEGIN\n    IF TG_OP = 'DELETE' THEN\n        RAISE EXCEPTION 'shared character identity cannot be deleted' USING ERRCODE = '23514';\n    END IF;\n    IF (NEW.owner_user_id, NEW.shared_id, NEW.kind) IS DISTINCT FROM (OLD.owner_user_id, OLD.shared_id, OLD.kind) THEN\n        RAISE EXCEPTION 'shared character identity and kind are immutable' USING ERRCODE = '23514';\n    END IF;\n    IF OLD.withdrawn AND NOT NEW.withdrawn THEN\n        RAISE EXCEPTION 'withdrawn shared character cannot be restored' USING ERRCODE = '23514';\n    END IF;\n    IF (NEW.head_revision_id, NEW.head_revision, NEW.head_checksum) IS DISTINCT FROM (OLD.head_revision_id, OLD.head_revision, OLD.head_checksum) THEN\n        IF OLD.withdrawn OR NEW.head_revision != OLD.head_revision + 1 THEN\n            RAISE EXCEPTION 'shared character head must advance exactly one revision' USING ERRCODE = '23514';\n        END IF;\n    END IF;\n    RETURN NEW;\nEND;\n$$",
    "CREATE TRIGGER sc_identity_guard BEFORE UPDATE OR DELETE ON shared_character_identities\nFOR EACH ROW EXECUTE FUNCTION shared_character_guard_identity()",
)


def upgrade() -> None:
    for statement in _DDL:
        op.execute(statement)


def downgrade() -> None:
    # Explicit schema rollback only. No downgrade is run by the adapter.
    op.execute("DROP TRIGGER sc_identity_guard ON shared_character_identities")
    op.execute("DROP TRIGGER sc_operation_immutable ON shared_character_operations")
    op.execute("DROP TRIGGER sc_revision_immutable ON shared_character_revisions")
    op.execute("DROP FUNCTION shared_character_guard_identity()")
    op.execute("DROP FUNCTION shared_character_reject_mutation()")
    op.drop_constraint(
        "fk_sc_identity_head", "shared_character_identities", type_="foreignkey"
    )
    op.drop_table("shared_character_operations")
    op.drop_table("shared_character_revisions")
    op.drop_table("shared_character_identities")
