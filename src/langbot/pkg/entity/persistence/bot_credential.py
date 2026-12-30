import enum
import uuid as uuid_lib

import sqlalchemy

from .base import Base


class BotCredentialStatus(enum.StrEnum):
    ACTIVE = 'active'
    REVOKED = 'revoked'


def _new_uuid() -> str:
    return str(uuid_lib.uuid4())


class BotCredential(Base):
    """Hashed credential bound to one bot for third-party open API access."""

    __tablename__ = 'bot_credentials'

    uuid = sqlalchemy.Column(sqlalchemy.String(36), primary_key=True, default=_new_uuid)
    workspace_uuid = sqlalchemy.Column(
        sqlalchemy.String(36),
        sqlalchemy.ForeignKey('workspaces.uuid', ondelete='CASCADE'),
        nullable=False,
    )
    bot_uuid = sqlalchemy.Column(sqlalchemy.String(255), nullable=False)
    created_by_account_uuid = sqlalchemy.Column(
        sqlalchemy.String(36),
        sqlalchemy.ForeignKey('users.uuid', ondelete='SET NULL'),
        nullable=True,
    )
    name = sqlalchemy.Column(sqlalchemy.String(255), nullable=False)
    key_hash = sqlalchemy.Column(sqlalchemy.String(64), nullable=False)
    status = sqlalchemy.Column(
        sqlalchemy.String(32),
        nullable=False,
        server_default=BotCredentialStatus.ACTIVE.value,
    )
    expires_at = sqlalchemy.Column(sqlalchemy.DateTime, nullable=True)
    last_used_at = sqlalchemy.Column(sqlalchemy.DateTime, nullable=True)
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
            name='fk_bot_credentials_workspace_bot',
            ondelete='CASCADE',
        ),
        sqlalchemy.Index('uq_bot_credentials_key_hash', 'key_hash', unique=True),
        sqlalchemy.Index('ix_bot_credentials_workspace_bot', 'workspace_uuid', 'bot_uuid'),
        sqlalchemy.Index('ix_bot_credentials_workspace_status', 'workspace_uuid', 'status'),
        sqlalchemy.CheckConstraint(
            "status IN ('active', 'revoked')",
            name='ck_bot_credentials_status',
        ),
    )
