import sqlalchemy

from .base import Base


class BotSessionRemark(Base):
    """Admin-maintained display remark for one bot session candidate."""

    __tablename__ = 'bot_session_remarks'

    workspace_uuid = sqlalchemy.Column(
        sqlalchemy.String(36),
        sqlalchemy.ForeignKey('workspaces.uuid', ondelete='CASCADE'),
        primary_key=True,
    )
    bot_uuid = sqlalchemy.Column(sqlalchemy.String(255), primary_key=True)
    target_type = sqlalchemy.Column(sqlalchemy.String(32), primary_key=True)
    target_id = sqlalchemy.Column(sqlalchemy.String(255), primary_key=True)
    remark = sqlalchemy.Column(sqlalchemy.String(255), nullable=False)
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
            name='fk_bot_session_remarks_workspace_bot',
            ondelete='CASCADE',
        ),
        sqlalchemy.CheckConstraint(
            "target_type IN ('person', 'group')",
            name='ck_bot_session_remarks_target_type',
        ),
        sqlalchemy.Index('ix_bot_session_remarks_workspace_bot', 'workspace_uuid', 'bot_uuid'),
    )
