from __future__ import annotations

import typing

import sqlalchemy

from ....entity.persistence import bot as persistence_bot
from ....entity.persistence import bot_session_remark
from ....workspace.errors import WorkspaceNotFoundError
from ...application.contracts import ApplicationAPIError, ApplicationAPIException
from .bot_credential import BotCredentialMismatchError
from .tenant import TenantContext, require_workspace_uuid, scope_statement

if typing.TYPE_CHECKING:
    from ....core.app import Application

DEFAULT_SESSION_CANDIDATE_LIMIT = 50
MAX_SESSION_CANDIDATE_LIMIT = 200
SESSION_CANDIDATE_TYPES = frozenset({'person', 'group'})
MAX_SESSION_REMARK_LENGTH = 255
_CANDIDATE_SCAN_PAGE = 200


class BotSessionCandidateService:
    """Session candidates and remarks for one bot."""

    def __init__(self, ap: Application) -> None:
        self.ap = ap

    def _bound_bot_uuid(self, context: TenantContext, requested_bot_uuid: str | None) -> str:
        principal = getattr(context, 'principal', None)
        bot_uuid = getattr(principal, 'bot_uuid', None)
        if not bot_uuid:
            raise ApplicationAPIException(
                ApplicationAPIError('invalid_authentication', 'Bot credential is required', 401)
            )
        if requested_bot_uuid and requested_bot_uuid != bot_uuid:
            raise BotCredentialMismatchError()
        return bot_uuid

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

    async def _all_candidates(
        self,
        context: TenantContext,
        bot_uuid: str,
        types: list[str],
    ) -> list[dict[str, typing.Any]]:
        offset = 0
        rows: list[dict[str, typing.Any]] = []
        while True:
            page = await self.ap.monitoring_service.get_session_candidates(
                context,
                bot_ids=[bot_uuid],
                q='',
                types=types,
                limit=_CANDIDATE_SCAN_PAGE,
                offset=offset,
            )
            rows.extend(page['candidates'])
            offset += _CANDIDATE_SCAN_PAGE
            if offset >= page['total']:
                return rows

    async def _remarks_for_bot(self, context: TenantContext, bot_uuid: str) -> dict[tuple[str, str], str]:
        result = await self.ap.persistence_mgr.execute_async(
            scope_statement(
                sqlalchemy.select(bot_session_remark.BotSessionRemark).where(
                    bot_session_remark.BotSessionRemark.bot_uuid == bot_uuid
                ),
                bot_session_remark.BotSessionRemark,
                context,
            )
        )
        remarks: dict[tuple[str, str], str] = {}
        for row in result.all():
            remarks[(row.target_type, row.target_id)] = row.remark
        return remarks

    def _matches_query(self, row: dict[str, typing.Any], remark: str | None, needle: str) -> bool:
        if not needle:
            return True
        values = (row.get('id'), row.get('display_name'), remark)
        return any(needle in value.casefold() for value in values if isinstance(value, str) and value)

    async def list_bound_candidates(
        self,
        context: TenantContext,
        *,
        requested_bot_uuid: str | None = None,
        types: list[str] | None = None,
        q: str = '',
        limit: int = DEFAULT_SESSION_CANDIDATE_LIMIT,
        offset: int = 0,
    ) -> dict[str, typing.Any]:
        bot_uuid = self._bound_bot_uuid(context, requested_bot_uuid)
        if not 1 <= limit <= MAX_SESSION_CANDIDATE_LIMIT or offset < 0:
            raise ApplicationAPIException(
                ApplicationAPIError(
                    'invalid_input',
                    'Expected limit between 1 and 200 and non-negative offset',
                    400,
                )
            )
        selected_types = list(types or [])
        if any(kind not in SESSION_CANDIDATE_TYPES for kind in selected_types):
            raise ApplicationAPIException(
                ApplicationAPIError('invalid_input', 'Expected person or group in types', 400)
            )
        remarks = await self._remarks_for_bot(context, bot_uuid)
        needle = q.strip().casefold()
        matched = []
        for row in await self._all_candidates(context, bot_uuid, selected_types):
            remark = remarks.get((row['type'], row['id']))
            if not self._matches_query(row, remark, needle):
                continue
            item = {
                'type': row['type'],
                'id': row['id'],
                'display_name': row.get('display_name'),
            }
            if remark:
                item['remark'] = remark
            matched.append(item)
        page = matched[offset : offset + limit]
        return {'candidates': page, 'total': len(matched), 'limit': limit, 'offset': offset}

    async def save_session_remark(
        self,
        context: TenantContext,
        bot_uuid: str,
        target_type: typing.Any,
        target_id: typing.Any,
        remark: typing.Any,
    ) -> dict[str, typing.Any]:
        workspace_uuid = require_workspace_uuid(context)
        await self._require_bot(context, bot_uuid)
        if target_type not in SESSION_CANDIDATE_TYPES:
            raise ValueError('Expected person or group type')
        if not isinstance(target_id, str) or not target_id.strip():
            raise ValueError('Expected session candidate id')
        if not isinstance(remark, str) or not remark.strip():
            raise ValueError('Expected session remark')
        normalized_id = target_id.strip()
        normalized_remark = remark.strip()
        if len(normalized_remark) > MAX_SESSION_REMARK_LENGTH:
            raise ValueError('Session remark is too long')
        candidates = await self._all_candidates(context, bot_uuid, [target_type])
        if not any(row['type'] == target_type and row['id'] == normalized_id for row in candidates):
            raise WorkspaceNotFoundError('Session candidate not found')

        existing = await self.ap.persistence_mgr.execute_async(
            scope_statement(
                sqlalchemy.select(bot_session_remark.BotSessionRemark).where(
                    bot_session_remark.BotSessionRemark.bot_uuid == bot_uuid,
                    bot_session_remark.BotSessionRemark.target_type == target_type,
                    bot_session_remark.BotSessionRemark.target_id == normalized_id,
                ),
                bot_session_remark.BotSessionRemark,
                context,
            )
        )
        if existing.first() is None:
            await self.ap.persistence_mgr.execute_async(
                sqlalchemy.insert(bot_session_remark.BotSessionRemark).values(
                    workspace_uuid=workspace_uuid,
                    bot_uuid=bot_uuid,
                    target_type=target_type,
                    target_id=normalized_id,
                    remark=normalized_remark,
                )
            )
        else:
            await self.ap.persistence_mgr.execute_async(
                scope_statement(
                    sqlalchemy.update(bot_session_remark.BotSessionRemark)
                    .where(
                        bot_session_remark.BotSessionRemark.bot_uuid == bot_uuid,
                        bot_session_remark.BotSessionRemark.target_type == target_type,
                        bot_session_remark.BotSessionRemark.target_id == normalized_id,
                    )
                    .values(remark=normalized_remark),
                    bot_session_remark.BotSessionRemark,
                    context,
                )
            )
        return {'type': target_type, 'id': normalized_id, 'remark': normalized_remark}
