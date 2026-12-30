import sqlalchemy

from .base import Base


class BotTargetAllowlistEntry(Base):
    """Admin-selected send target for one bot."""

    __tablename__ = 'bot_target_allowlist_entries'

    workspace_uuid = sqlalchemy.Column(
        sqlalchemy.String(36),
        sqlalchemy.ForeignKey('workspaces.uuid', ondelete='CASCADE'),
        primary_key=True,
    )
    bot_uuid = sqlalchemy.Column(sqlalchemy.String(255), primary_key=True)
    target_type = sqlalchemy.Column(sqlalchemy.String(32), primary_key=True)
    target_id = sqlalchemy.Column(sqlalchemy.String(255), primary_key=True)
    created_at = sqlalchemy.Column(sqlalchemy.DateTime, nullable=False, server_default=sqlalchemy.func.now())

    __table_args__ = (
        sqlalchemy.ForeignKeyConstraint(
            ['workspace_uuid', 'bot_uuid'],
            ['bots.workspace_uuid', 'bots.uuid'],
            name='fk_bot_target_allowlist_entries_workspace_bot',
            ondelete='CASCADE',
        ),
        sqlalchemy.CheckConstraint(
            "target_type IN ('person', 'group')",
            name='ck_bot_target_allowlist_entries_target_type',
        ),
        sqlalchemy.Index('ix_bot_target_allowlist_entries_workspace_bot', 'workspace_uuid', 'bot_uuid'),
    )


class BotTargetPolicy(Base):
    """Per-bot switch that opens send targets to all current session candidates."""

    __tablename__ = 'bot_target_policies'

    workspace_uuid = sqlalchemy.Column(
        sqlalchemy.String(36),
        sqlalchemy.ForeignKey('workspaces.uuid', ondelete='CASCADE'),
        primary_key=True,
    )
    bot_uuid = sqlalchemy.Column(sqlalchemy.String(255), primary_key=True)
    open_all = sqlalchemy.Column(sqlalchemy.Boolean, nullable=False, default=False, server_default=sqlalchemy.false())
    created_at = sqlalchemy.Column(sqlalchemy.DateTime, nullable=False, server_default=sqlalchemy.func.now())
    updated_at = sqlalchemy.Column(
        sqlalchemy.DateTime,
        nullable=False,
        server_default=sqlalchemy.func.now(),
        onupdate=sqlalchemy.func.now(),
    )

    __table_args__ = (
        sqlalchemy.ForeignKeyConstraint(
            ['workspace_uuid', 'bot_uuid'],
            ['bots.workspace_uuid', 'bots.uuid'],
            name='fk_bot_target_policies_workspace_bot',
            ondelete='CASCADE',
        ),
    )
