"""Store per-bot target allowlist entries and the one-click open switch."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = '0076_bot_target_allowlist'
down_revision = '0075_bot_session_remarks'
branch_labels = None
depends_on = None

_ENTRIES = 'bot_target_allowlist_entries'
_POLICIES = 'bot_target_policies'


def _enable_rls(table: str) -> None:
    op.execute(f'ALTER TABLE {table} ENABLE ROW LEVEL SECURITY')
    op.execute(f'ALTER TABLE {table} FORCE ROW LEVEL SECURITY')
    op.execute(f'DROP POLICY IF EXISTS langbot_workspace_isolation ON {table}')
    op.execute(
        f"""CREATE POLICY langbot_workspace_isolation ON {table}
        USING (workspace_uuid::text = NULLIF(current_setting('langbot.workspace_uuid', true), ''))
        WITH CHECK (workspace_uuid::text = NULLIF(current_setting('langbot.workspace_uuid', true), ''))"""
    )


def _disable_rls(table: str) -> None:
    op.execute(f'DROP POLICY IF EXISTS langbot_workspace_isolation ON {table}')
    op.execute(f'ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY')
    op.execute(f'ALTER TABLE {table} DISABLE ROW LEVEL SECURITY')


def upgrade() -> None:
    conn = op.get_bind()
    tables = set(sa.inspect(conn).get_table_names())
    if not {'bots', 'workspaces'} <= tables:
        return
    if _ENTRIES not in tables:
        op.create_table(
            _ENTRIES,
            sa.Column(
                'workspace_uuid', sa.String(36), sa.ForeignKey('workspaces.uuid', ondelete='CASCADE'), primary_key=True
            ),
            sa.Column('bot_uuid', sa.String(255), primary_key=True),
            sa.Column('target_type', sa.String(32), primary_key=True),
            sa.Column('target_id', sa.String(255), primary_key=True),
            sa.Column('created_at', sa.DateTime, nullable=False, server_default=sa.func.now()),
            sa.ForeignKeyConstraint(
                ['workspace_uuid', 'bot_uuid'],
                ['bots.workspace_uuid', 'bots.uuid'],
                name='fk_bot_target_allowlist_entries_workspace_bot',
                ondelete='CASCADE',
            ),
            sa.CheckConstraint(
                "target_type IN ('person', 'group')",
                name='ck_bot_target_allowlist_entries_target_type',
            ),
        )
        op.create_index('ix_bot_target_allowlist_entries_workspace_bot', _ENTRIES, ['workspace_uuid', 'bot_uuid'])
    if _POLICIES not in tables:
        op.create_table(
            _POLICIES,
            sa.Column(
                'workspace_uuid', sa.String(36), sa.ForeignKey('workspaces.uuid', ondelete='CASCADE'), primary_key=True
            ),
            sa.Column('bot_uuid', sa.String(255), primary_key=True),
            sa.Column('open_all', sa.Boolean, nullable=False, server_default=sa.false()),
            sa.Column('created_at', sa.DateTime, nullable=False, server_default=sa.func.now()),
            sa.Column('updated_at', sa.DateTime, nullable=False, server_default=sa.func.now()),
            sa.ForeignKeyConstraint(
                ['workspace_uuid', 'bot_uuid'],
                ['bots.workspace_uuid', 'bots.uuid'],
                name='fk_bot_target_policies_workspace_bot',
                ondelete='CASCADE',
            ),
        )
    if conn.dialect.name != 'postgresql':
        return
    _enable_rls(_ENTRIES)
    _enable_rls(_POLICIES)


def downgrade() -> None:
    conn = op.get_bind()
    tables = set(sa.inspect(conn).get_table_names())
    postgres = conn.dialect.name == 'postgresql'
    for table in (_POLICIES, _ENTRIES):
        if table not in tables:
            continue
        if postgres:
            _disable_rls(table)
        op.drop_table(table)
