"""Preview, create and manage send-message schedules for a bot credential."""

from __future__ import annotations

import datetime as dt
import typing

from ....schedule.parser import ScheduleSpec
from ....utils.outbound_url import UnsafeOutboundUrlError, assert_safe_outbound_url
from ....workspace.errors import WorkspaceNotFoundError
from ...application.contracts import ApplicationAPIError, ApplicationAPIException
from ...context import PrincipalType
from .bot_credential import BotCredentialMismatchError
from .tenant import TenantContext, require_workspace_uuid

if typing.TYPE_CHECKING:
    from ....core.app import Application

OWNER_TYPE = 'bot'
PAUSE_REASON_MANUAL = 'manual'
MAX_UNARCHIVED_TASKS = 50
MAX_RUN_RECORDS = 200
MAX_TEXT_LENGTH = 2000
MAX_IMAGE_URLS = 9
TARGET_TYPES = frozenset({'person', 'group'})
PREVIEW_FIELDS = frozenset(
    {
        'name',
        'schedule_type',
        'cron_expression',
        'interval_seconds',
        'run_at',
        'timezone',
        'bot_uuid',
    }
)
CREATE_FIELDS = PREVIEW_FIELDS | frozenset(
    {
        'description',
        'enabled',
        'target_type',
        'target_id',
        'text',
        'image_urls',
    }
)


def _invalid(message: str) -> ApplicationAPIException:
    return ApplicationAPIException(ApplicationAPIError('invalid_input', message, 400))


def _target_unavailable() -> ApplicationAPIException:
    return ApplicationAPIException(ApplicationAPIError('target_unavailable', 'Target is unavailable', 409))


def _task_limit() -> ApplicationAPIException:
    return ApplicationAPIException(ApplicationAPIError('task_limit_reached', 'Third-party task limit reached', 409))


def dump_third_party_schedule(row: dict[str, typing.Any]) -> dict[str, typing.Any]:
    data = dict(row)
    data['pause_reason'] = PAUSE_REASON_MANUAL if data.get('manual_paused') else None
    return data


class BotThirdPartyScheduleService:
    """Third-party schedule preview, create and manage, bound to one bot credential."""

    def __init__(self, ap: Application) -> None:
        self.ap = ap

    def _bound_bot_uuid(self, context: TenantContext, requested_bot_uuid: str | None) -> str:
        principal = getattr(context, 'principal', None)
        if getattr(principal, 'principal_type', None) is not PrincipalType.BOT_CREDENTIAL:
            raise ApplicationAPIException(
                ApplicationAPIError('invalid_authentication', 'Bot credential is required', 401)
            )
        bot_uuid = getattr(principal, 'bot_uuid', None)
        if not bot_uuid:
            raise ApplicationAPIException(
                ApplicationAPIError('invalid_authentication', 'Bot credential is required', 401)
            )
        if requested_bot_uuid and requested_bot_uuid != bot_uuid:
            raise BotCredentialMismatchError()
        return bot_uuid

    def _reject_unknown(self, data: dict[str, typing.Any], allowed: frozenset[str]) -> None:
        unknown = sorted(key for key in data if key not in allowed)
        if unknown:
            raise _invalid(f'unsupported schedule fields: {", ".join(unknown)}')

    async def _timezone(self, workspace_uuid: str, requested: typing.Any) -> str:
        if requested is None or requested == '':
            from ....i18n.workspace import get_workspace_timezone

            return await get_workspace_timezone(self.ap, workspace_uuid)
        if not isinstance(requested, str) or not requested.strip():
            raise _invalid('timezone must be an IANA name')
        return requested.strip()

    def _schedule_spec(self, data: dict[str, typing.Any], timezone: str) -> ScheduleSpec:
        schedule_type = data.get('schedule_type')
        if schedule_type not in {'cron', 'interval', 'once'}:
            raise _invalid('schedule_type must be cron, interval or once')
        run_at = data.get('run_at')
        if isinstance(run_at, str):
            try:
                run_at = dt.datetime.fromisoformat(run_at.replace('Z', '+00:00'))
            except ValueError as exc:
                raise _invalid('run_at must be an ISO datetime') from exc
        try:
            spec = ScheduleSpec(
                schedule_type=schedule_type,
                cron_expression=data.get('cron_expression'),
                interval_seconds=data.get('interval_seconds'),
                run_at=run_at,
                timezone=timezone,
            )
        except ValueError as exc:
            raise _invalid(str(exc)) from exc
        if spec.schedule_type == 'once':
            due = spec.run_at
            if due is None:
                raise _invalid('run_at is required for once schedules')
            now = dt.datetime.now(dt.timezone.utc)
            aware = due if due.tzinfo is not None else due.replace(tzinfo=dt.timezone.utc)
            if aware <= now:
                raise _invalid('run_at must be in the future')
        return spec

    def _text(self, value: typing.Any) -> str:
        if value is None:
            return ''
        if not isinstance(value, str):
            raise _invalid('text must be a string')
        if len(value) > MAX_TEXT_LENGTH:
            raise _invalid('text must be at most 2000 characters')
        return value

    def _image_urls(self, value: typing.Any) -> list[str]:
        if value is None:
            return []
        if not isinstance(value, list):
            raise _invalid('image_urls must be a list')
        if len(value) > MAX_IMAGE_URLS:
            raise _invalid('image_urls must contain at most 9 addresses')
        urls: list[str] = []
        for item in value:
            if not isinstance(item, str) or not item.strip():
                raise _invalid('image_urls must be public HTTP(S) addresses')
            url = item.strip()
            try:
                assert_safe_outbound_url(url)
            except UnsafeOutboundUrlError as exc:
                raise _invalid('image_urls must be public HTTP(S) addresses') from exc
            urls.append(url)
        return urls

    def _message_chain(self, text: str, image_urls: list[str]) -> list[dict[str, str]]:
        if not text.strip() and not image_urls:
            raise _invalid('text and image_urls cannot both be empty')
        chain: list[dict[str, str]] = []
        if text.strip():
            chain.append({'type': 'Plain', 'text': text})
        chain.extend({'type': 'Image', 'url': url} for url in image_urls)
        return chain

    async def _require_available_target(
        self,
        context: TenantContext,
        bot_uuid: str,
        target_type: typing.Any,
        target_id: typing.Any,
    ) -> tuple[str, str]:
        if target_type not in TARGET_TYPES or not isinstance(target_id, str) or not target_id.strip():
            raise _target_unavailable()
        normalized_id = target_id.strip()
        policy = await self.ap.bot_target_allowlist_service.get_policy(context, bot_uuid)
        allowed = {(row['type'], row['id']) for row in policy['allowed']}
        if (target_type, normalized_id) not in allowed:
            raise _target_unavailable()
        return target_type, normalized_id

    async def _unarchived_count(self, context: TenantContext, bot_uuid: str) -> int:
        rows = await self.list_schedules(context, include_archived=False)
        return sum(1 for row in rows if row.get('owner_type') == OWNER_TYPE and row.get('owner_ref') == bot_uuid)

    def _is_owned(self, row: dict[str, typing.Any] | None, bot_uuid: str) -> bool:
        return bool(row) and row.get('owner_type') == OWNER_TYPE and row.get('owner_ref') == bot_uuid

    async def require_visible_schedule(self, context: TenantContext, schedule_uuid: str) -> dict[str, typing.Any]:
        from .schedule import _dump

        bot_uuid = self._bound_bot_uuid(context, None)
        stored = await self.ap.schedule_service.repository.get_task(require_workspace_uuid(context), schedule_uuid)
        if stored is None:
            raise WorkspaceNotFoundError('Resource not found')
        row = _dump(stored)
        if not self._is_owned(row, bot_uuid):
            raise WorkspaceNotFoundError('Resource not found')
        return dump_third_party_schedule(row)

    def require_run_limit(self, limit: int) -> int:
        if not isinstance(limit, int) or limit < 1 or limit > MAX_RUN_RECORDS:
            raise _invalid(f'limit must be between 1 and {MAX_RUN_RECORDS}')
        return limit

    def reject_resume_run_at(self, run_at: typing.Any) -> None:
        if run_at is not None:
            raise _invalid('run_at cannot be changed; delete and recreate the task')

    async def list_schedules(
        self,
        context: TenantContext,
        status: str | None = None,
        owner_type: str | None = None,
        action_type: str | None = None,
        include_archived: bool = False,
    ) -> list[dict[str, typing.Any]]:
        bot_uuid = self._bound_bot_uuid(context, None)
        rows = await self.ap.schedule_service.repository.list_tasks(
            require_workspace_uuid(context), include_archived=include_archived
        )
        from .schedule import _dump, _value

        listed: list[dict[str, typing.Any]] = []
        for raw in rows:
            row = _dump(raw)
            if not self._is_owned(row, bot_uuid):
                continue
            if status is not None and row.get('status') != status:
                continue
            if owner_type is not None and row.get('owner_type') != owner_type:
                continue
            if action_type is not None and _value(raw, 'action_type') != action_type:
                continue
            listed.append(dump_third_party_schedule(row))
        return listed

    async def get_schedule(self, context: TenantContext, schedule_uuid: str) -> dict[str, typing.Any] | None:
        try:
            return await self.require_visible_schedule(context, schedule_uuid)
        except WorkspaceNotFoundError:
            return None

    async def preview_schedule(
        self,
        context: TenantContext,
        schedule_data: dict,
        count: int = 5,
    ) -> dict[str, typing.Any]:
        data = dict(schedule_data or {})
        self._bound_bot_uuid(context, data.get('bot_uuid'))
        self._reject_unknown(data, PREVIEW_FIELDS)
        if not isinstance(count, int) or count < 1:
            raise _invalid('count must be a positive integer')
        timezone = await self._timezone(require_workspace_uuid(context), data.get('timezone'))
        spec = self._schedule_spec(data, timezone)
        now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
        return {
            'next_runs': [item.isoformat() for item in spec.preview_next_runs(count, now=now)],
            'warning': spec.last_calculation_warning,
        }

    async def create_schedule(self, context: TenantContext, schedule_data: dict) -> dict[str, typing.Any]:
        workspace_uuid = require_workspace_uuid(context)
        data = dict(schedule_data or {})
        bot_uuid = self._bound_bot_uuid(context, data.get('bot_uuid'))
        self._reject_unknown(data, CREATE_FIELDS)

        name = data.get('name')
        if not isinstance(name, str) or not name.strip():
            raise _invalid('name is required')
        description = data.get('description', '')
        if description is None:
            description = ''
        if not isinstance(description, str):
            raise _invalid('description must be a string')
        enabled = data.get('enabled', True)
        if not isinstance(enabled, bool):
            raise _invalid('enabled must be a boolean')

        bot = await self.ap.bot_service.get_bot(context, bot_uuid, include_secret=False)
        if bot is None or not bot.get('enable', True):
            raise ApplicationAPIException(ApplicationAPIError('bot_not_running', 'Bot is not running', 409))

        timezone = await self._timezone(workspace_uuid, data.get('timezone'))
        spec = self._schedule_spec(data, timezone)
        text = self._text(data.get('text'))
        image_urls = self._image_urls(data.get('image_urls'))
        message_chain = self._message_chain(text, image_urls)
        target_type, target_id = await self._require_available_target(
            context, bot_uuid, data.get('target_type'), data.get('target_id')
        )
        if await self._unarchived_count(context, bot_uuid) >= MAX_UNARCHIVED_TASKS:
            raise _task_limit()

        try:
            values = self.ap.schedule_service._schedule_values(
                {
                    'name': name.strip(),
                    'description': description,
                    'enabled': enabled,
                    'schedule_type': spec.schedule_type,
                    'cron_expression': spec.cron_expression,
                    'interval_seconds': spec.interval_seconds,
                    'run_at': spec.run_at,
                    'timezone': spec.timezone,
                    'action_spec': {
                        'type': 'bot_message',
                        'bot_uuid': bot_uuid,
                        'target': {'target_type': target_type, 'target_id': target_id},
                        'message_chain': message_chain,
                    },
                }
            )
        except ValueError as exc:
            raise _invalid(str(exc)) from exc
        values['owner_type'] = OWNER_TYPE
        values['owner_ref'] = bot_uuid
        row = await self.ap.schedule_service.repository.create_task(workspace_uuid, values)
        stored = await self.ap.schedule_service.get_schedule(context, row.uuid)
        if stored is None:
            raise RuntimeError('Created third-party schedule could not be loaded')
        return stored
