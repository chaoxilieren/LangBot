"""Add hashed bot credentials bound to a single bot."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = '0074_bot_credentials'
down_revision = '0073_message_conversion'
branch_labels = None
depends_on = None

_TABLE = 'bot_credentials'
_DISCOVERY_POLICY = 'langbot_bot_credential_discovery'


def upgrade() -> None:
    conn = op.get_bind()
    tables = set(sa.inspect(conn).get_table_names())
    if not {'bots', 'workspaces'} <= tables:
        return
    if _TABLE not in tables:
        op.create_table(
            _TABLE,
            sa.Column('uuid', sa.String(36), primary_key=True),
            sa.Column(
                'workspace_uuid', sa.String(36), sa.ForeignKey('workspaces.uuid', ondelete='CASCADE'), nullable=False
            ),
            sa.Column('bot_uuid', sa.String(255), nullable=False),
            sa.Column(
                'created_by_account_uuid',
                sa.String(36),
                sa.ForeignKey('users.uuid', ondelete='SET NULL'),
                nullable=True,
            ),
            sa.Column('name', sa.String(255), nullable=False),
            sa.Column('key_hash', sa.String(64), nullable=False),
            sa.Column('status', sa.String(32), nullable=False, server_default='active'),
            sa.Column('expires_at', sa.DateTime, nullable=True),
            sa.Column('last_used_at', sa.DateTime, nullable=True),
            sa.Column('created_at', sa.DateTime, nullable=False, server_default=sa.func.now()),
            sa.Column('updated_at', sa.DateTime, nullable=False, server_default=sa.func.now()),
            sa.ForeignKeyConstraint(
                ['workspace_uuid', 'bot_uuid'],
                ['bots.workspace_uuid', 'bots.uuid'],
                name='fk_bot_credentials_workspace_bot',
                ondelete='CASCADE',
            ),
            sa.CheckConstraint("status IN ('active', 'revoked')", name='ck_bot_credentials_status'),
        )
        op.create_index('uq_bot_credentials_key_hash', _TABLE, ['key_hash'], unique=True)
        op.create_index('ix_bot_credentials_workspace_bot', _TABLE, ['workspace_uuid', 'bot_uuid'])
        op.create_index('ix_bot_credentials_workspace_status', _TABLE, ['workspace_uuid', 'status'])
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
    op.execute(f'DROP POLICY IF EXISTS {_DISCOVERY_POLICY} ON {_TABLE}')
    op.execute(
        f"""CREATE POLICY {_DISCOVERY_POLICY} ON {_TABLE} FOR SELECT
        USING (
            key_hash::text = NULLIF(current_setting('langbot.bot_credential_hash', true), '')
            AND status = 'active'
            AND (expires_at IS NULL OR expires_at > CURRENT_TIMESTAMP)
        )"""
    )


def downgrade() -> None:
    conn = op.get_bind()
    if not sa.inspect(conn).has_table(_TABLE):
        return
    if conn.dialect.name == 'postgresql':
        op.execute(f'DROP POLICY IF EXISTS {_DISCOVERY_POLICY} ON {_TABLE}')
        op.execute(f'DROP POLICY IF EXISTS langbot_workspace_isolation ON {_TABLE}')
        op.execute(f'ALTER TABLE {_TABLE} NO FORCE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE {_TABLE} DISABLE ROW LEVEL SECURITY')
    op.drop_table(_TABLE)
