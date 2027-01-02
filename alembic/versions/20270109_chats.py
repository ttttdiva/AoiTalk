"""1つの依頼を1つのチャットにする表を作り、カードをチャットに結び付ける。"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20270109_chats"
down_revision = "20270107_companion_lines"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table("chat_requests",
        sa.Column("owner_id", sa.UUID(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("client_message_id", sa.String(200), primary_key=True),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("chat_id", sa.UUID(), sa.ForeignKey("conversation_sessions.id", ondelete="CASCADE"), nullable=False))
    op.create_index("ix_messages_visible_order", "conversation_messages", ["session_id", "created_at", "id"],
                    postgresql_where=sa.text("deleted_at IS NULL"))
    op.create_table('chat_members',
        sa.Column('id', sa.UUID(as_uuid=True), nullable=False),
        sa.Column('chat_id', sa.UUID(as_uuid=True), nullable=False),
        sa.Column('handle', sa.String(length=64), nullable=False),
        sa.Column('kind', sa.String(length=16), nullable=False),
        sa.Column('lead', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('purpose', sa.Text(), server_default=sa.text("''"), nullable=False),
        sa.Column('role', sa.String(length=32), nullable=True),
        sa.Column('difficulty', sa.String(length=16), nullable=True),
        sa.Column('assignee', sa.String(length=32), nullable=True),
        sa.Column('wanted_model', sa.String(length=200), nullable=True),
        sa.Column('route', sa.JSON(), nullable=True),
        sa.Column('choice', sa.JSON(), nullable=True),
        sa.Column('folder', sa.Text(), nullable=True),
        sa.Column('worktree', sa.JSON(), nullable=True),
        sa.Column('writes', sa.Boolean(), server_default=sa.text('true'), nullable=False),
        sa.Column('native_session', sa.JSON(), nullable=True),
        sa.Column('state', sa.String(length=16), server_default=sa.text("'resting'"), nullable=False),
        sa.Column('waits_until', sa.DateTime(), nullable=True),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('turns', sa.Integer(), server_default=sa.text('0'), nullable=False),
        sa.Column('options', sa.JSON(), server_default=sa.text("'{}'"), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['chat_id'], ['conversation_sessions.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('chat_id', 'handle', name='uq_chat_members_handle'),
    )
    op.create_index('ix_chat_members_state', 'chat_members', ['state'], unique=False)
    op.create_index('uq_chat_members_lead', 'chat_members', ['chat_id'], unique=True, postgresql_where=sa.text('lead'))
    op.create_table('chat_turns',
        sa.Column('id', sa.UUID(as_uuid=True), nullable=False),
        sa.Column('chat_id', sa.UUID(as_uuid=True), nullable=False),
        sa.Column('member_id', sa.UUID(as_uuid=True), nullable=False),
        sa.Column('place', sa.String(length=1000), nullable=True),
        sa.Column('state', sa.String(length=16), server_default=sa.text("'starting'"), nullable=False),
        sa.Column('run_id', sa.UUID(as_uuid=True), nullable=True),
        sa.Column('doing', sa.String(length=300), nullable=True),
        sa.Column('stop_at', sa.DateTime(), nullable=True),
        sa.Column('outcome', sa.String(length=16), nullable=True),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('before', sa.JSON(), nullable=True),
        sa.Column('message_id', sa.UUID(as_uuid=True), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('started_at', sa.DateTime(), nullable=True),
        sa.Column('ended_at', sa.DateTime(), nullable=True),
        sa.Column('settled_at', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['chat_id'], ['conversation_sessions.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['member_id'], ['chat_members.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['message_id'], ['conversation_messages.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_chat_turns_chat', 'chat_turns', ['chat_id', 'created_at'], unique=False)
    op.create_index('ix_chat_turns_run', 'chat_turns', ['run_id'], unique=False)
    op.create_index('uq_chat_turns_open', 'chat_turns', ['member_id'], unique=True, postgresql_where=sa.text("state <> 'settled'"))
    op.create_index('uq_chat_turns_place', 'chat_turns', ['place'], unique=True,
                    postgresql_where=sa.text("state <> 'settled' AND place IS NOT NULL"))
    op.create_table('chat_inputs',
        sa.Column('id', sa.UUID(as_uuid=True), nullable=False),
        sa.Column('turn_id', sa.UUID(as_uuid=True), nullable=False),
        sa.Column('run_id', sa.UUID(as_uuid=True), nullable=True),
        sa.Column('kind', sa.String(length=8), nullable=False),
        sa.Column('state', sa.String(length=16), server_default=sa.text("'sending'"), nullable=False),
        sa.Column('receipt', sa.JSON(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('settled_at', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['turn_id'], ['chat_turns.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_chat_inputs_turn_id', 'chat_inputs', ['turn_id'], unique=False)
    op.create_table('chat_deliveries',
        sa.Column('id', sa.UUID(as_uuid=True), nullable=False),
        sa.Column('chat_id', sa.UUID(as_uuid=True), nullable=False),
        sa.Column('message_id', sa.UUID(as_uuid=True), nullable=False),
        sa.Column('member_id', sa.UUID(as_uuid=True), nullable=False),
        sa.Column('now', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('first', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('held', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('state', sa.String(length=16), server_default=sa.text("'pending'"), nullable=False),
        sa.Column('input_id', sa.UUID(as_uuid=True), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('heard_at', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['chat_id'], ['conversation_sessions.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['input_id'], ['chat_inputs.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['member_id'], ['chat_members.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['message_id'], ['conversation_messages.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('message_id', 'member_id', name='uq_chat_deliveries_once'),
    )
    op.create_index('ix_chat_deliveries_chat', 'chat_deliveries', ['chat_id'], unique=False)
    op.create_index('ix_chat_deliveries_input_id', 'chat_deliveries', ['input_id'], unique=False)
    op.create_index('ix_chat_deliveries_member', 'chat_deliveries', ['member_id', 'state'], unique=False)
    op.create_table('chat_decisions',
        sa.Column('id', sa.UUID(as_uuid=True), nullable=False),
        sa.Column('chat_id', sa.UUID(as_uuid=True), nullable=False),
        sa.Column('text', sa.Text(), nullable=False),
        sa.Column('refs', sa.JSON(), nullable=True),
        sa.Column('member_id', sa.UUID(as_uuid=True), nullable=True),
        sa.Column('replaced_by', sa.UUID(as_uuid=True), nullable=True),
        sa.Column('withdrawn_at', sa.DateTime(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['chat_id'], ['conversation_sessions.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['member_id'], ['chat_members.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['replaced_by'], ['chat_decisions.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_chat_decisions_chat', 'chat_decisions', ['chat_id', 'created_at'], unique=False)
    op.create_table('chat_asks',
        sa.Column('id', sa.UUID(as_uuid=True), nullable=False),
        sa.Column('owner_id', sa.UUID(as_uuid=True), nullable=False),
        sa.Column('chat_id', sa.UUID(as_uuid=True), nullable=False),
        sa.Column('member_id', sa.UUID(as_uuid=True), nullable=True),
        sa.Column('key', sa.String(length=255), nullable=False),
        sa.Column('kind', sa.String(length=16), nullable=False),
        sa.Column('question', sa.Text(), nullable=False),
        sa.Column('about', sa.Text(), nullable=False),
        sa.Column('choices', sa.JSON(), nullable=True),
        sa.Column('target', sa.JSON(), nullable=True),
        sa.Column('refs', sa.JSON(), nullable=True),
        sa.Column('state', sa.String(length=16), server_default=sa.text("'open'"), nullable=False),
        sa.Column('version', sa.Integer(), server_default=sa.text('1'), nullable=False),
        sa.Column('answer', sa.Text(), nullable=True),
        sa.Column('choice', sa.String(length=64), nullable=True),
        sa.Column('message_id', sa.UUID(as_uuid=True), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('answered_at', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['chat_id'], ['conversation_sessions.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['member_id'], ['chat_members.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['message_id'], ['conversation_messages.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['owner_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('chat_id', 'key', name='uq_chat_asks_key'),
    )
    op.create_index('ix_chat_asks_owner', 'chat_asks', ['owner_id', 'state', 'created_at'], unique=False)
    op.create_table('chat_made',
        sa.Column('id', sa.UUID(as_uuid=True), nullable=False),
        sa.Column('owner_id', sa.UUID(as_uuid=True), nullable=False),
        sa.Column('chat_id', sa.UUID(as_uuid=True), nullable=False),
        sa.Column('member_id', sa.UUID(as_uuid=True), nullable=True),
        sa.Column('message_id', sa.UUID(as_uuid=True), nullable=True),
        sa.Column('kind', sa.String(length=16), nullable=False),
        sa.Column('key', sa.String(length=512), nullable=False),
        sa.Column('version', sa.Integer(), server_default=sa.text('1'), nullable=False),
        sa.Column('title', sa.String(length=255), nullable=False),
        sa.Column('data', sa.JSON(), nullable=False),
        sa.Column('unsure', sa.Text(), nullable=True),
        sa.Column('landed', sa.JSON(), nullable=True),
        sa.Column('undo_state', sa.String(length=16), nullable=True),
        sa.Column('undo', sa.JSON(), nullable=True),
        sa.Column('seen_at', sa.DateTime(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['chat_id'], ['conversation_sessions.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['member_id'], ['chat_members.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['message_id'], ['conversation_messages.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['owner_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('chat_id', 'key', 'version', name='uq_chat_made_version'),
    )
    op.create_index('ix_chat_made_owner', 'chat_made', ['owner_id', 'created_at'], unique=False)
    op.create_table('day_entries',
        sa.Column('id', sa.UUID(as_uuid=True), nullable=False),
        sa.Column('owner_id', sa.UUID(as_uuid=True), nullable=False),
        sa.Column('key', sa.String(length=255), nullable=False),
        sa.Column('kind', sa.String(length=16), nullable=False),
        sa.Column('state', sa.String(length=16), server_default=sa.text("'doing'"), nullable=False),
        sa.Column('text', sa.Text(), nullable=False),
        sa.Column('refs', sa.JSON(), nullable=True),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('at', sa.DateTime(), nullable=False),
        sa.Column('ended_at', sa.DateTime(), nullable=True),
        sa.Column('undone_at', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['owner_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('owner_id', 'key', name='uq_day_entries_key'),
    )
    op.create_index('ix_day_entries_owner_at', 'day_entries', ['owner_id', 'at'], unique=False)
    op.create_table('day_effects',
        sa.Column('id', sa.UUID(as_uuid=True), nullable=False),
        sa.Column('entry_id', sa.UUID(as_uuid=True), nullable=False),
        sa.Column('target', sa.String(length=16), nullable=False),
        sa.Column('target_id', sa.String(length=255), nullable=False),
        sa.Column('label', sa.String(length=255), server_default=sa.text("''"), nullable=False),
        sa.Column('before', sa.Text(), nullable=True),
        sa.Column('after', sa.Text(), nullable=True),
        sa.Column('undo_state', sa.String(length=16), nullable=True),
        sa.ForeignKeyConstraint(['entry_id'], ['day_entries.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_day_effects_entry', 'day_effects', ['entry_id'], unique=False)
    for name in ("chat_id", "folded_into"):
        op.add_column("kanban_cards", sa.Column(name, sa.UUID(as_uuid=True), nullable=True))
        op.create_foreign_key(f"fk_kanban_cards_{name}", "kanban_cards", "conversation_sessions", [name], ["id"], ondelete="SET NULL")
    op.create_unique_constraint("uq_kanban_cards_chat", "kanban_cards", ["chat_id"])
    op.create_index("ix_kanban_cards_folded_into", "kanban_cards", ["folded_into"])
    op.drop_column("kanban_cards", "steps")
    op.add_column("kanban_cards", sa.Column("round", sa.Integer(), nullable=False, server_default=sa.text("1")))
    op.add_column("agent_runs", sa.Column("chat_member_id", sa.UUID(as_uuid=True), nullable=True))
    op.create_foreign_key("fk_agent_runs_chat_member", "agent_runs", "chat_members", ["chat_member_id"], ["id"], ondelete="SET NULL")
    op.create_index("ix_agent_runs_chat_member_id", "agent_runs", ["chat_member_id"])


def downgrade() -> None:
    # The old schema cannot represent a chat's recipients, turns or diary.
    db = op.get_bind()
    if db.scalar(sa.text("""
        SELECT EXISTS (SELECT FROM conversation_sessions WHERE context->>'surface' = 'chat')
            OR EXISTS (SELECT FROM chat_asks) OR EXISTS (SELECT FROM day_entries)
    """)):
        raise RuntimeError("チャット・質問・日記の記録があります。旧版に戻すには移行前のバックアップを復元してください。")
    if sa.inspect(db).has_table("app_config_settings"):
        db.execute(sa.text("DELETE FROM app_config_settings WHERE key = 'chat.cards_moved'"))
    op.drop_table("chat_requests")
    op.drop_index("ix_messages_visible_order", "conversation_messages")
    op.drop_index("ix_agent_runs_chat_member_id", "agent_runs")
    op.drop_constraint("fk_agent_runs_chat_member", "agent_runs")
    op.drop_column("agent_runs", "chat_member_id")
    op.drop_index("ix_kanban_cards_folded_into", "kanban_cards")
    op.drop_constraint("uq_kanban_cards_chat", "kanban_cards")
    for name in ("chat_id", "folded_into"):
        op.drop_constraint(f"fk_kanban_cards_{name}", "kanban_cards")
        op.drop_column("kanban_cards", name)
    op.drop_column("kanban_cards", "round")
    op.add_column("kanban_cards", sa.Column("steps", sa.JSON()))
    for table in ("day_effects", "day_entries", "chat_made", "chat_asks", "chat_decisions", "chat_deliveries", "chat_inputs",
                  "chat_turns", "chat_members"):
        op.drop_table(table)
