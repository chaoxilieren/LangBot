"""Store admin session remarks for bot session candidates."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = '0075_bot_session_remarks'
down_revision = '0074_bot_credentials'
branch_labels = None
depends_on = None

_TABLE = 'bot_session_remarks'


def upgrade() -> None:
    conn = op.get_bind()
    tables = set(sa.inspect(conn).get_table_names())
    if not {'bots', 'workspaces'} <= tables:
        return
    if _TABLE not in tables:
        op.create_table(
            _TABLE,
            sa.Column(
                'workspace_uuid', sa.String(36), sa.ForeignKey('workspaces.uuid', ondelete='CASCADE'), primary_key=True
            ),
            sa.Column('bot_uuid', sa.String(255), primary_key=True),
            sa.Column('target_type', sa.String(32), primary_key=True),
            sa.Column('target_id', sa.String(255), primary_key=True),
            sa.Column('remark', sa.String(255), nullable=False),
            sa.Column('created_at', sa.DateTime, nullable=False, server_default=sa.func.now()),
            sa.Column('updated_at', sa.DateTime, nullable=False, server_default=sa.func.now()),
            sa.ForeignKeyConstraint(
                ['workspace_uuid', 'bot_uuid'],
                ['bots.workspace_uuid', 'bots.uuid'],
                name='fk_bot_session_remarks_workspace_bot',
                ondelete='CASCADE',
            ),
            sa.CheckConstraint("target_type IN ('person', 'group')", name='ck_bot_session_remarks_target_type'),
        )
        op.create_index('ix_bot_session_remarks_workspace_bot', _TABLE, ['workspace_uuid', 'bot_uuid'])
    if conn.dialect.name != 'postgresql':
        return
    op.execute(f'ALTER TABLE {_TABLE} ENABLE ROW LEVEL SECURITY')
    op.execute(f'ALTER TABLE {_TABLE} FORCE ROW LEVEL SECURITY')
    op.execute(f'DROP POLICY IF EXISTS langbot_workspace_isolation ON {_TABLE}')
    op.execute(
        f"""CREATE POLICY langbot_workspace_isolation ON {_TABLE}
        USING (workspace_uuid::text = NULLIF(current_setting('langbot.workspace_uuid', true), ''))
        WITH CHECK (workspace_uuid::text = NULLIF(current_setting('langbot.workspace_uuid', true), ''))"""
    )


def downgrade() -> None:
    conn = op.get_bind()
    if not sa.inspect(conn).has_table(_TABLE):
        return
    if conn.dialect.name == 'postgresql':
        op.execute(f'DROP POLICY IF EXISTS langbot_workspace_isolation ON {_TABLE}')
        op.execute(f'ALTER TABLE {_TABLE} NO FORCE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE {_TABLE} DISABLE ROW LEVEL SECURITY')
    op.drop_table(_TABLE)
