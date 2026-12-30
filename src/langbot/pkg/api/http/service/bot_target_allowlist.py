from __future__ import annotations

import typing

import sqlalchemy

from ....entity.persistence import bot as persistence_bot
from ....entity.persistence import bot_target_allowlist
from ....workspace.errors import WorkspaceNotFoundError
from .tenant import TenantContext, require_workspace_uuid, scope_statement

if typing.TYPE_CHECKING:
    from ....core.app import Application

TARGET_TYPES = frozenset({'person', 'group'})
_CANDIDATE_SCAN_PAGE = 200


class BotTargetAllowlistService:
    """Admin-maintained send-target allowlist and one-click open switch."""

    def __init__(self, ap: Application) -> None:
        self.ap = ap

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

    async def _all_candidates(self, context: TenantContext, bot_uuid: str) -> list[dict[str, typing.Any]]:
        offset = 0
        rows: list[dict[str, typing.Any]] = []
        while True:
            page = await self.ap.monitoring_service.get_session_candidates(
                context,
                bot_ids=[bot_uuid],
                q='',
                types=[],
                limit=_CANDIDATE_SCAN_PAGE,
                offset=offset,
            )
            rows.extend(page['candidates'])
            offset += _CANDIDATE_SCAN_PAGE
            if offset >= page['total']:
                return rows

    async def _entries_for_bot(self, context: TenantContext, bot_uuid: str) -> list[dict[str, str]]:
        result = await self.ap.persistence_mgr.execute_async(
            scope_statement(
                sqlalchemy.select(bot_target_allowlist.BotTargetAllowlistEntry)
                .where(bot_target_allowlist.BotTargetAllowlistEntry.bot_uuid == bot_uuid)
                .order_by(
                    bot_target_allowlist.BotTargetAllowlistEntry.target_type,
                    bot_target_allowlist.BotTargetAllowlistEntry.target_id,
                ),
                bot_target_allowlist.BotTargetAllowlistEntry,
                context,
            )
        )
        return [{'type': row.target_type, 'id': row.target_id} for row in result.all()]

    async def _open_all(self, context: TenantContext, bot_uuid: str) -> bool:
        result = await self.ap.persistence_mgr.execute_async(
            scope_statement(
                sqlalchemy.select(bot_target_allowlist.BotTargetPolicy.open_all).where(
                    bot_target_allowlist.BotTargetPolicy.bot_uuid == bot_uuid
                ),
                bot_target_allowlist.BotTargetPolicy,
                context,
            )
        )
        value = result.scalar_one_or_none()
        return bool(value)

    def _allowed_targets(
        self,
        candidates: list[dict[str, typing.Any]],
        entries: list[dict[str, str]],
        open_all: bool,
    ) -> list[dict[str, str]]:
        candidate_ids = {(row['type'], row['id']) for row in candidates}
        if open_all:
            allowed = candidate_ids
        else:
            allowed = {(row['type'], row['id']) for row in entries} & candidate_ids
        return [{'type': target_type, 'id': target_id} for target_type, target_id in sorted(allowed)]

    async def get_policy(self, context: TenantContext, bot_uuid: str) -> dict[str, typing.Any]:
        await self._require_bot(context, bot_uuid)
        entries = await self._entries_for_bot(context, bot_uuid)
        open_all = await self._open_all(context, bot_uuid)
        candidates = await self._all_candidates(context, bot_uuid)
        return {
            'entries': entries,
            'open_all': open_all,
            'allowed': self._allowed_targets(candidates, entries, open_all),
        }

    def _normalize_entries(self, entries: typing.Any) -> list[tuple[str, str]]:
        if not isinstance(entries, list):
            raise ValueError('Expected target allowlist entries')
        normalized: list[tuple[str, str]] = []
        seen: set[tuple[str, str]] = set()
        for item in entries:
            if not isinstance(item, dict):
                raise ValueError('Expected target allowlist entry')
            target_type = item.get('type')
            target_id = item.get('id')
            if target_type not in TARGET_TYPES:
                raise ValueError('Expected person or group type')
            if not isinstance(target_id, str) or not target_id.strip():
                raise ValueError('Expected session candidate id')
            identity = (target_type, target_id.strip())
            if identity in seen:
                continue
            seen.add(identity)
            normalized.append(identity)
        return normalized

    async def save_policy(
        self,
        context: TenantContext,
        bot_uuid: str,
        entries: typing.Any,
        open_all: typing.Any,
    ) -> dict[str, typing.Any]:
        workspace_uuid = require_workspace_uuid(context)
        await self._require_bot(context, bot_uuid)
        if entries is None and open_all is None:
            raise ValueError('Expected entries or open_all')
        if open_all is not None and not isinstance(open_all, bool):
            raise ValueError('Expected open_all boolean')

        normalized: list[tuple[str, str]] | None = None
        if entries is not None:
            normalized = self._normalize_entries(entries)
            candidates = {(row['type'], row['id']) for row in await self._all_candidates(context, bot_uuid)}
            missing = [identity for identity in normalized if identity not in candidates]
            if missing:
                raise WorkspaceNotFoundError('Session candidate not found')

        async with self.ap.persistence_mgr.tenant_uow(workspace_uuid):
            if normalized is not None:
                await self.ap.persistence_mgr.execute_async(
                    scope_statement(
                        sqlalchemy.delete(bot_target_allowlist.BotTargetAllowlistEntry).where(
                            bot_target_allowlist.BotTargetAllowlistEntry.bot_uuid == bot_uuid
                        ),
                        bot_target_allowlist.BotTargetAllowlistEntry,
                        context,
                    )
                )
                for target_type, target_id in normalized:
                    await self.ap.persistence_mgr.execute_async(
                        sqlalchemy.insert(bot_target_allowlist.BotTargetAllowlistEntry).values(
                            workspace_uuid=workspace_uuid,
                            bot_uuid=bot_uuid,
                            target_type=target_type,
                            target_id=target_id,
                        )
                    )

            if open_all is not None:
                existing = await self.ap.persistence_mgr.execute_async(
                    scope_statement(
                        sqlalchemy.select(bot_target_allowlist.BotTargetPolicy.bot_uuid).where(
                            bot_target_allowlist.BotTargetPolicy.bot_uuid == bot_uuid
                        ),
                        bot_target_allowlist.BotTargetPolicy,
                        context,
                    )
                )
                if existing.first() is None:
                    await self.ap.persistence_mgr.execute_async(
                        sqlalchemy.insert(bot_target_allowlist.BotTargetPolicy).values(
                            workspace_uuid=workspace_uuid,
                            bot_uuid=bot_uuid,
                            open_all=open_all,
                        )
                    )
                else:
                    await self.ap.persistence_mgr.execute_async(
                        scope_statement(
                            sqlalchemy.update(bot_target_allowlist.BotTargetPolicy)
                            .where(bot_target_allowlist.BotTargetPolicy.bot_uuid == bot_uuid)
                            .values(open_all=open_all),
                            bot_target_allowlist.BotTargetPolicy,
                            context,
                        )
                    )
        return await self.get_policy(context, bot_uuid)
