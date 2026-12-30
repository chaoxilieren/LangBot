from __future__ import annotations

import dataclasses
import datetime
import hashlib
import secrets
import typing
import uuid

import sqlalchemy

from ....entity.persistence import bot as persistence_bot
from ....entity.persistence import bot_credential
from ....workspace.errors import WorkspaceNotFoundError
from ...application.contracts import ApplicationAPIError, ApplicationAPIException
from ...authz import Permission
from .tenant import TenantContext, require_workspace_uuid, scope_statement

if typing.TYPE_CHECKING:
    from ....core.app import Application

BOT_CREDENTIAL_PREFIX = 'lbkc_'
MAX_ACTIVE_CREDENTIALS_PER_BOT = 2
BOT_CREDENTIAL_PERMISSIONS = frozenset(
    {
        Permission.SCHEDULE_VIEW.value,
        Permission.SCHEDULE_MANAGE.value,
    }
)
BOT_CREDENTIAL_OPERATIONS = frozenset(
    {
        'bot.me',
        'bot.session_candidates',
        'schedule.preview',
        'schedule.create',
        'schedule.list',
        'schedule.get',
        'schedule.pause',
        'schedule.resume',
        'schedule.delete',
        'schedule.runs',
    }
)


@dataclasses.dataclass(frozen=True, slots=True)
class BotCredentialIdentity:
    """Trusted bot identity derived from a bot credential secret."""

    instance_uuid: str
    workspace_uuid: str
    placement_generation: int
    credential_uuid: str
    bot_uuid: str
    permissions: frozenset[str]
    allowed_operation_ids: frozenset[str]


class BotCredentialMismatchError(ApplicationAPIException):
    def __init__(self) -> None:
        super().__init__(
            ApplicationAPIError(
                'bot_credential_mismatch',
                'Bot credential does not match the requested bot',
                403,
            )
        )


class BotCredentialService:
    """Issue, revoke and authenticate bot-bound credentials."""

    def __init__(self, ap: Application) -> None:
        self.ap = ap

    @staticmethod
    def _hash_secret(secret: str) -> str:
        return hashlib.sha256(secret.encode('utf-8')).hexdigest()

    @staticmethod
    def _utcnow() -> datetime.datetime:
        return datetime.datetime.now(datetime.UTC).replace(tzinfo=None)

    def _serialize(self, row: typing.Any) -> dict[str, typing.Any]:
        value = self.ap.persistence_mgr.serialize_model(bot_credential.BotCredential, row)
        value.pop('key_hash', None)
        value['secret_available'] = False
        return value

    async def _require_bot(self, context: TenantContext, bot_uuid: str) -> None:
        result = await self.ap.persistence_mgr.execute_async(
            scope_statement(
                sqlalchemy.select(persistence_bot.Bot.uuid).where(persistence_bot.Bot.uuid == bot_uuid),
                persistence_bot.Bot,
                context,
            )
        )
        if result.first() is None:
            raise WorkspaceNotFoundError('Bot not found')

    async def list_credentials(self, context: TenantContext, bot_uuid: str) -> list[dict[str, typing.Any]]:
        await self._require_bot(context, bot_uuid)
        result = await self.ap.persistence_mgr.execute_async(
            scope_statement(
                sqlalchemy.select(bot_credential.BotCredential)
                .where(bot_credential.BotCredential.bot_uuid == bot_uuid)
                .order_by(bot_credential.BotCredential.created_at, bot_credential.BotCredential.uuid),
                bot_credential.BotCredential,
                context,
            )
        )
        return [self._serialize(row) for row in result.all()]

    async def create_credential(
        self,
        context: TenantContext,
        bot_uuid: str,
        name: str = '',
    ) -> dict[str, typing.Any]:
        workspace_uuid = require_workspace_uuid(context)
        await self._require_bot(context, bot_uuid)
        normalized_name = (name or '').strip() or 'default'
        existing = await self.list_credentials(context, bot_uuid)
        active_count = sum(
            1 for item in existing if item.get('status') == bot_credential.BotCredentialStatus.ACTIVE.value
        )
        if active_count >= MAX_ACTIVE_CREDENTIALS_PER_BOT:
            raise ValueError('A bot can have at most two active credentials')

        secret = f'{BOT_CREDENTIAL_PREFIX}{secrets.token_urlsafe(32)}'
        credential_uuid = str(uuid.uuid4())
        await self.ap.persistence_mgr.execute_async(
            sqlalchemy.insert(bot_credential.BotCredential).values(
                uuid=credential_uuid,
                workspace_uuid=workspace_uuid,
                bot_uuid=bot_uuid,
                created_by_account_uuid=getattr(context, 'account_uuid', None),
                name=normalized_name,
                key_hash=self._hash_secret(secret),
                status=bot_credential.BotCredentialStatus.ACTIVE.value,
                expires_at=None,
            )
        )
        result = await self.ap.persistence_mgr.execute_async(
            scope_statement(
                sqlalchemy.select(bot_credential.BotCredential).where(
                    bot_credential.BotCredential.uuid == credential_uuid
                ),
                bot_credential.BotCredential,
                workspace_uuid,
            )
        )
        created = result.first()
        if created is None:
            raise RuntimeError('Created bot credential could not be loaded')
        value = self._serialize(created)
        value['secret'] = secret
        value['secret_available'] = True
        return value

    async def revoke_credential(self, context: TenantContext, bot_uuid: str, credential_uuid: str) -> None:
        await self._require_bot(context, bot_uuid)
        result = await self.ap.persistence_mgr.execute_async(
            scope_statement(
                sqlalchemy.update(bot_credential.BotCredential)
                .where(
                    bot_credential.BotCredential.uuid == credential_uuid,
                    bot_credential.BotCredential.bot_uuid == bot_uuid,
                    bot_credential.BotCredential.status == bot_credential.BotCredentialStatus.ACTIVE.value,
                )
                .values(status=bot_credential.BotCredentialStatus.REVOKED.value),
                bot_credential.BotCredential,
                context,
            )
        )
        if result.rowcount == 0:
            raise WorkspaceNotFoundError('Bot credential not found')

    async def authenticate_bot_credential(self, secret: str) -> BotCredentialIdentity | None:
        """Authenticate a secret and derive its Workspace without trusting headers."""

        if not isinstance(secret, str) or not secret.startswith(BOT_CREDENTIAL_PREFIX):
            return None
        secret_hash = self._hash_secret(secret)
        current_session = getattr(self.ap.persistence_mgr, 'current_session', lambda: None)
        discovery_uow = getattr(self.ap.persistence_mgr, 'bot_credential_discovery_uow', None)
        if current_session() is None and callable(discovery_uow):
            async with discovery_uow(secret_hash) as discovery:
                row = await discovery.session.scalar(
                    sqlalchemy.select(bot_credential.BotCredential).where(
                        bot_credential.BotCredential.key_hash == secret_hash
                    )
                )
        else:
            result = await self.ap.persistence_mgr.execute_async(
                sqlalchemy.select(bot_credential.BotCredential).where(
                    bot_credential.BotCredential.key_hash == secret_hash
                )
            )
            row = result.first()
        if row is None:
            return None

        discovered_workspace_uuid = row.workspace_uuid
        discovered_uuid = row.uuid

        async def bind_and_record_use() -> tuple[typing.Any, typing.Any] | None:
            active_session = current_session()
            if active_session is not None:
                scoped = await active_session.scalar(
                    sqlalchemy.select(bot_credential.BotCredential).where(
                        bot_credential.BotCredential.uuid == discovered_uuid,
                        bot_credential.BotCredential.workspace_uuid == discovered_workspace_uuid,
                        bot_credential.BotCredential.key_hash == secret_hash,
                    )
                )
            else:
                scoped_result = await self.ap.persistence_mgr.execute_async(
                    sqlalchemy.select(bot_credential.BotCredential).where(
                        bot_credential.BotCredential.uuid == discovered_uuid,
                        bot_credential.BotCredential.workspace_uuid == discovered_workspace_uuid,
                        bot_credential.BotCredential.key_hash == secret_hash,
                    )
                )
                scoped = scoped_result.first()
            if scoped is None or scoped.status != bot_credential.BotCredentialStatus.ACTIVE.value:
                return None
            if scoped.expires_at is not None and scoped.expires_at <= self._utcnow():
                return None
            binding = await self.ap.workspace_service.get_execution_binding(discovered_workspace_uuid)
            updated = await self.ap.persistence_mgr.execute_async(
                sqlalchemy.update(bot_credential.BotCredential)
                .where(
                    bot_credential.BotCredential.uuid == scoped.uuid,
                    bot_credential.BotCredential.workspace_uuid == discovered_workspace_uuid,
                    bot_credential.BotCredential.key_hash == secret_hash,
                    bot_credential.BotCredential.status == bot_credential.BotCredentialStatus.ACTIVE.value,
                )
                .values(last_used_at=self._utcnow())
                .returning(bot_credential.BotCredential.uuid)
            )
            # Authentication and revocation race on this atomic predicate. If
            # revoke won, no active row is returned and the stale object read
            # above must never become an authenticated identity.
            if updated.scalar_one_or_none() is None:
                return None
            return binding, scoped

        tenant_uow = getattr(self.ap.persistence_mgr, 'tenant_uow', None)
        if current_session() is None and callable(tenant_uow):
            async with tenant_uow(discovered_workspace_uuid):
                bound = await bind_and_record_use()
        else:
            bound = await bind_and_record_use()
        if bound is None:
            return None
        binding, scoped = bound
        return BotCredentialIdentity(
            instance_uuid=binding.instance_uuid,
            workspace_uuid=binding.workspace_uuid,
            placement_generation=binding.placement_generation,
            credential_uuid=scoped.uuid,
            bot_uuid=scoped.bot_uuid,
            permissions=BOT_CREDENTIAL_PERMISSIONS,
            allowed_operation_ids=BOT_CREDENTIAL_OPERATIONS,
        )

    async def get_bound_bot_identity(
        self,
        context: TenantContext,
        requested_bot_uuid: str | None = None,
    ) -> dict[str, typing.Any]:
        principal = getattr(context, 'principal', None)
        bot_uuid = getattr(principal, 'bot_uuid', None)
        if not bot_uuid:
            raise ApplicationAPIException(
                ApplicationAPIError('invalid_authentication', 'Bot credential is required', 401)
            )
        if requested_bot_uuid and requested_bot_uuid != bot_uuid:
            raise BotCredentialMismatchError()
        bot = await self.ap.bot_service.get_bot(context, bot_uuid, include_secret=False)
        if bot is None:
            raise WorkspaceNotFoundError('Bot not found')
        return {
            'uuid': bot['uuid'],
            'name': bot['name'],
            'adapter': bot['adapter'],
            'enabled': bool(bot['enable']),
        }
