"""HTTP acceptance for previewing and creating third-party schedules."""

from __future__ import annotations

import datetime
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import sqlalchemy as sa
from quart import Quart

from langbot.pkg.api.application.api import ApplicationAPI
from langbot.pkg.api.http.controller.groups.operations import OperationsRouterGroup
from langbot.pkg.api.http.controller.groups.platform.bots import BotsRouterGroup
from langbot.pkg.api.http.controller.groups.schedules import SchedulesRouterGroup
from langbot.pkg.api.http.controller.groups.user import UserRouterGroup
from langbot.pkg.api.http.controller.groups.workspaces import WorkspacesRouterGroup
from langbot.pkg.api.http.service.apikey import ApiKeyService
from langbot.pkg.api.http.service.bot import BotService
from langbot.pkg.api.http.service.monitoring import MonitoringService
from langbot.pkg.api.http.service.schedule import ScheduleService
from langbot.pkg.api.http.service.user import UserService
from langbot.pkg.entity.persistence.bot import Bot
from langbot.pkg.entity.persistence.monitoring import MonitoringSession
from langbot.pkg.entity.persistence.schedule import ScheduledTaskRun
from langbot.pkg.persistence.mgr import PersistenceManager
from langbot.pkg.utils import constants
from langbot.pkg.workspace.collaboration import WorkspaceCollaborationService
from langbot.pkg.workspace.service import WorkspaceService


pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

BOT_A = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
BOT_B = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb'
PUBLIC_IMAGE = 'https://1.1.1.1/notice.png'
GROUP_ID = 'room_a'
PERSON_ID = 'user_a'


def _auth(token: str, workspace_uuid: str | None = None) -> dict[str, str]:
    headers = {'Authorization': f'Bearer {token}'}
    if workspace_uuid is not None:
        headers['X-Workspace-Id'] = workspace_uuid
    return headers


def _credential_headers(secret: str) -> dict[str, str]:
    return {'X-Bot-Credential': secret}


async def _json(response):
    payload = await response.get_json()
    return response.status_code, payload


async def _insert_bot(persistence, workspace_uuid: str, bot_uuid: str, name: str) -> None:
    async with persistence.tenant_scope(workspace_uuid):
        await persistence.execute_async(
            sa.insert(Bot).values(
                uuid=bot_uuid,
                workspace_uuid=workspace_uuid,
                name=name,
                description='',
                adapter='gwpad',
                adapter_config={'wxid': f'wxid_{bot_uuid[:4]}', 'token': 'adapter-secret'},
                enable=True,
            )
        )


async def _insert_session(
    persistence,
    workspace_uuid: str,
    bot_uuid: str,
    session_id: str,
    *,
    user_id: str,
    user_name: str,
    bot_name: str,
) -> None:
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    async with persistence.tenant_scope(workspace_uuid):
        await persistence.execute_async(
            sa.insert(MonitoringSession).values(
                workspace_uuid=workspace_uuid,
                bot_id=bot_uuid,
                session_id=session_id,
                bot_name=bot_name,
                pipeline_id='pipeline-1',
                pipeline_name='Chat',
                message_count=1,
                start_time=now,
                last_activity=now,
                is_active=True,
                platform='gwpad',
                user_id=user_id,
                user_name=user_name,
            )
        )


async def _issue_secret(app, bot_uuid: str, name: str) -> str:
    issued = await app.client.post(
        f'/api/v1/platform/bots/{bot_uuid}/credentials',
        headers=app.admin,
        json={'name': name},
    )
    assert issued.status_code == 200
    return (await issued.get_json())['data']['credential']['secret']


async def _prepare_allowed_group(app) -> str:
    await _insert_session(
        app.persistence,
        app.workspace_uuid,
        BOT_A,
        f'group_{GROUP_ID}',
        user_id='member-a',
        user_name='群里的人',
        bot_name='灵灵助手',
    )
    saved = await app.client.put(
        f'/api/v1/platform/bots/{BOT_A}/target-allowlist',
        headers=app.admin,
        json={'entries': [{'type': 'group', 'id': GROUP_ID}], 'open_all': False},
    )
    assert saved.status_code == 200
    return await _issue_secret(app, BOT_A, 'sender')


def _create_payload(**overrides):
    data = {
        'name': '每日早报',
        'description': '工作日发送',
        'enabled': True,
        'schedule_type': 'interval',
        'interval_seconds': 3600,
        'target_type': 'group',
        'target_id': GROUP_ID,
        'text': '早上好',
        'image_urls': [PUBLIC_IMAGE],
    }
    data.update(overrides)
    return {'schedule_data': {key: value for key, value in data.items() if value is not None}}


async def _console_schedules(app) -> list[dict]:
    listed = await app.client.get('/api/v1/schedules', headers=app.admin)
    status, payload = await _json(listed)
    assert status == 200
    return payload['data']['schedules']


@pytest.fixture
async def schedule_app(tmp_path, monkeypatch):
    instance_uuid = 'bot-third-party-schedule-http-journey'
    monkeypatch.setattr(constants, 'instance_id', instance_uuid)

    application = SimpleNamespace(
        logger=logging.getLogger('bot-third-party-schedule-http-journey'),
        instance_config=SimpleNamespace(
            data={
                'database': {
                    'use': 'sqlite',
                    'sqlite': {'path': str(tmp_path / 'langbot.db')},
                },
                'system': {
                    'jwt': {'secret': 'bot-third-party-schedule-http-secret', 'expire': 3600},
                    'allow_modify_login_info': True,
                    'limitation': {},
                    'outbound_ips': [],
                },
                'api': {'global_api_key': ''},
                'plugin': {'enable_marketplace': True},
                'space': {
                    'url': 'https://space.langbot.app',
                    'models_gateway_api_url': 'https://api.langbot.cloud/v1',
                    'disable_models_service': False,
                },
                'mcp': {'stdio': {'enabled': True}},
            }
        ),
        platform_mgr=SimpleNamespace(get_bot_by_uuid=AsyncMock(return_value=None)),
        discover=SimpleNamespace(get_components_by_kind=lambda _kind: []),
    )
    persistence = PersistenceManager(application)
    application.persistence_mgr = persistence
    await persistence.initialize()
    try:
        application.workspace_service = WorkspaceService(application, instance_uuid=instance_uuid)
        application.workspace_collaboration_service = WorkspaceCollaborationService(
            application,
            application.workspace_service,
        )
        application.user_service = UserService(application)
        application.bot_service = BotService(application)
        application.apikey_service = ApiKeyService(application)
        application.monitoring_service = MonitoringService(application)
        application.schedule_service = ScheduleService(application)
        from langbot.pkg.api.http.service.bot_credential import BotCredentialService
        from langbot.pkg.api.http.service.bot_session_candidate import BotSessionCandidateService
        from langbot.pkg.api.http.service.bot_target_allowlist import BotTargetAllowlistService

        application.bot_credential_service = BotCredentialService(application)
        application.bot_session_candidate_service = BotSessionCandidateService(application)
        application.bot_target_allowlist_service = BotTargetAllowlistService(application)
        application.application_api = ApplicationAPI(application)

        quart_app = Quart(__name__)
        await UserRouterGroup(application, quart_app).initialize()
        await WorkspacesRouterGroup(application, quart_app).initialize()
        await BotsRouterGroup(application, quart_app).initialize()
        await OperationsRouterGroup(application, quart_app).initialize()
        await SchedulesRouterGroup(application, quart_app).initialize()
        from langbot.pkg.api.http.controller.groups.bot_credentials import BotCredentialsRouterGroup

        await BotCredentialsRouterGroup(application, quart_app).initialize()
        from langbot.pkg.api.http.controller.groups.bot_session_remarks import BotSessionRemarksRouterGroup

        await BotSessionRemarksRouterGroup(application, quart_app).initialize()
        from langbot.pkg.api.http.controller.groups.bot_target_allowlist import BotTargetAllowlistRouterGroup

        await BotTargetAllowlistRouterGroup(application, quart_app).initialize()
        client = quart_app.test_client()

        initialized = await client.post(
            '/api/v1/user/init',
            json={'user': 'owner@example.com', 'password': 'owner-password'},
        )
        assert initialized.status_code == 200
        authenticated = await client.post(
            '/api/v1/user/auth',
            json={'user': 'owner@example.com', 'password': 'owner-password'},
        )
        token = (await authenticated.get_json())['data']['token']
        bootstrap = await client.get('/api/v1/workspaces/bootstrap', headers=_auth(token))
        workspace_uuid = (await bootstrap.get_json())['data']['workspaces'][0]['workspace']['uuid']
        await _insert_bot(persistence, workspace_uuid, BOT_A, '灵灵助手')
        await _insert_bot(persistence, workspace_uuid, BOT_B, '另一台机器人')
        yield SimpleNamespace(
            client=client,
            token=token,
            workspace_uuid=workspace_uuid,
            persistence=persistence,
            admin=_auth(token, workspace_uuid),
        )
    finally:
        await persistence.shutdown()


async def test_preview_cron_interval_once_does_not_create_task(schedule_app):
    secret = await _issue_secret(schedule_app, BOT_A, 'previewer')
    before = await _console_schedules(schedule_app)
    run_at = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=2)).replace(
        microsecond=0, tzinfo=None
    )

    cases = [
        {'name': 'preview', 'schedule_type': 'cron', 'cron_expression': '0 9 * * 1-5', 'timezone': 'Asia/Shanghai'},
        {'name': 'preview', 'schedule_type': 'interval', 'interval_seconds': 3600, 'timezone': 'UTC'},
        {'name': 'preview', 'schedule_type': 'once', 'run_at': run_at.isoformat(), 'timezone': 'UTC'},
    ]
    for schedule_data in cases:
        previewed = await schedule_app.client.post(
            '/api/v1/operations/schedule.preview',
            headers=_credential_headers(secret),
            json={'schedule_data': schedule_data, 'count': 3},
        )
        status, payload = await _json(previewed)
        assert status == 200
        assert payload['code'] == 0
        assert len(payload['data']['next_runs']) >= 1

    after = await _console_schedules(schedule_app)
    assert [row['uuid'] for row in after] == [row['uuid'] for row in before]


async def test_preview_without_timezone_uses_workspace_timezone(schedule_app):
    secret = await _issue_secret(schedule_app, BOT_A, 'previewer')
    updated = await schedule_app.client.put(
        '/api/v1/workspaces/current/timezone',
        headers=schedule_app.admin,
        json={'timezone': 'Asia/Shanghai'},
    )
    assert updated.status_code == 200

    previewed = await schedule_app.client.post(
        '/api/v1/operations/schedule.preview',
        headers=_credential_headers(secret),
        json={'schedule_data': {'schedule_type': 'cron', 'cron_expression': '0 9 * * *'}, 'count': 1},
    )
    status, payload = await _json(previewed)
    assert status == 200
    next_run = payload['data']['next_runs'][0]
    parsed = datetime.datetime.fromisoformat(next_run)
    shanghai = parsed.replace(tzinfo=datetime.timezone.utc).astimezone(datetime.timezone(datetime.timedelta(hours=8)))
    assert shanghai.hour == 9
    assert shanghai.minute == 0


async def test_create_send_message_task_returns_uuid_and_binds_credential_bot(schedule_app):
    secret = await _prepare_allowed_group(schedule_app)
    created = await schedule_app.client.post(
        '/api/v1/operations/schedule.create',
        headers=_credential_headers(secret),
        json=_create_payload(),
    )
    status, payload = await _json(created)
    assert status == 200
    assert payload['code'] == 0
    schedule_uuid = payload['data']['uuid']
    assert schedule_uuid

    stored = next(row for row in await _console_schedules(schedule_app) if row['uuid'] == schedule_uuid)
    assert stored['owner_type'] == 'bot'
    assert stored['owner_ref'] == BOT_A
    assert stored['action_type'] == 'bot_message'
    assert stored['action_spec']['bot_uuid'] == BOT_A
    assert stored['action_spec']['target'] == {'target_type': 'group', 'target_id': GROUP_ID}
    assert stored['action_spec']['message_chain'][0] == {'type': 'Plain', 'text': '早上好'}
    assert stored['action_spec']['message_chain'][1] == {'type': 'Image', 'url': PUBLIC_IMAGE}


async def test_create_without_timezone_uses_workspace_timezone(schedule_app):
    secret = await _prepare_allowed_group(schedule_app)
    updated = await schedule_app.client.put(
        '/api/v1/workspaces/current/timezone',
        headers=schedule_app.admin,
        json={'timezone': 'Asia/Shanghai'},
    )
    assert updated.status_code == 200

    created = await schedule_app.client.post(
        '/api/v1/operations/schedule.create',
        headers=_credential_headers(secret),
        json=_create_payload(schedule_type='cron', cron_expression='0 9 * * 1-5', interval_seconds=None),
    )
    status, payload = await _json(created)
    assert status == 200
    stored = next(row for row in await _console_schedules(schedule_app) if row['uuid'] == payload['data']['uuid'])
    assert stored['timezone'] == 'Asia/Shanghai'


async def test_mismatched_bot_uuid_is_rejected(schedule_app):
    secret = await _prepare_allowed_group(schedule_app)
    created = await schedule_app.client.post(
        '/api/v1/operations/schedule.create',
        headers=_credential_headers(secret),
        json=_create_payload(bot_uuid=BOT_B),
    )
    status, payload = await _json(created)
    assert status == 403
    assert payload['code'] == 'bot_credential_mismatch'


async def test_invalid_content_and_non_send_action_are_rejected(schedule_app):
    secret = await _prepare_allowed_group(schedule_app)
    cases = [
        _create_payload(text='字' * 2001, image_urls=[]),
        _create_payload(text='', image_urls=[PUBLIC_IMAGE] * 10),
        _create_payload(text='', image_urls=['http://127.0.0.1/private.png']),
        _create_payload(text='', image_urls=[]),
        _create_payload(action_spec={'type': 'conversation'}),
        _create_payload(schedule_type='interval', interval_seconds=30),
    ]
    for body in cases:
        created = await schedule_app.client.post(
            '/api/v1/operations/schedule.create',
            headers=_credential_headers(secret),
            json=body,
        )
        status, payload = await _json(created)
        assert status == 400
        assert payload['code'] == 'invalid_input'


async def test_empty_allowlist_without_open_all_rejects_create(schedule_app):
    await _insert_session(
        schedule_app.persistence,
        schedule_app.workspace_uuid,
        BOT_A,
        f'group_{GROUP_ID}',
        user_id='member-a',
        user_name='群里的人',
        bot_name='灵灵助手',
    )
    secret = await _issue_secret(schedule_app, BOT_A, 'sender')
    created = await schedule_app.client.post(
        '/api/v1/operations/schedule.create',
        headers=_credential_headers(secret),
        json=_create_payload(),
    )
    status, payload = await _json(created)
    assert status == 409
    assert payload['code'] == 'target_unavailable'


async def test_unavailable_targets_share_one_error(schedule_app):
    secret = await _prepare_allowed_group(schedule_app)
    await _insert_session(
        schedule_app.persistence,
        schedule_app.workspace_uuid,
        BOT_A,
        f'person_{PERSON_ID}',
        user_id=PERSON_ID,
        user_name='张三',
        bot_name='灵灵助手',
    )

    missing = await schedule_app.client.post(
        '/api/v1/operations/schedule.create',
        headers=_credential_headers(secret),
        json=_create_payload(target_id='not-a-candidate'),
    )
    status, payload = await _json(missing)
    assert status == 409
    assert payload['code'] == 'target_unavailable'

    blocked = await schedule_app.client.post(
        '/api/v1/operations/schedule.create',
        headers=_credential_headers(secret),
        json=_create_payload(target_type='person', target_id=PERSON_ID),
    )
    status, payload = await _json(blocked)
    assert status == 409
    assert payload['code'] == 'target_unavailable'


async def test_open_all_allows_current_session_candidates(schedule_app):
    await _insert_session(
        schedule_app.persistence,
        schedule_app.workspace_uuid,
        BOT_A,
        f'group_{GROUP_ID}',
        user_id='member-a',
        user_name='群里的人',
        bot_name='灵灵助手',
    )
    saved = await schedule_app.client.put(
        f'/api/v1/platform/bots/{BOT_A}/target-allowlist',
        headers=schedule_app.admin,
        json={'entries': [], 'open_all': True},
    )
    assert saved.status_code == 200
    secret = await _issue_secret(schedule_app, BOT_A, 'sender')

    created = await schedule_app.client.post(
        '/api/v1/operations/schedule.create',
        headers=_credential_headers(secret),
        json=_create_payload(),
    )
    status, payload = await _json(created)
    assert status == 200
    assert payload['data']['uuid']


async def test_fifty_first_unarchived_third_party_task_is_rejected(schedule_app):
    secret = await _prepare_allowed_group(schedule_app)
    for index in range(50):
        created = await schedule_app.client.post(
            '/api/v1/operations/schedule.create',
            headers=_credential_headers(secret),
            json=_create_payload(name=f'任务{index}'),
        )
        status, payload = await _json(created)
        assert status == 200, payload

    overflow = await schedule_app.client.post(
        '/api/v1/operations/schedule.create',
        headers=_credential_headers(secret),
        json=_create_payload(name='第五十一个'),
    )
    status, payload = await _json(overflow)
    assert status == 409
    assert payload['code'] == 'task_limit_reached'


async def test_created_task_is_third_party_owned_not_console_task(schedule_app):
    secret = await _prepare_allowed_group(schedule_app)
    console = await schedule_app.client.post(
        '/api/v1/schedules',
        headers=schedule_app.admin,
        json={
            'name': 'console-task',
            'schedule_type': 'interval',
            'interval_seconds': 86400,
            'action_spec': {
                'type': 'bot_message',
                'bot_uuid': BOT_A,
                'target': {'target_type': 'group', 'target_id': GROUP_ID},
                'message_chain': [{'type': 'Plain', 'text': 'console'}],
            },
        },
    )
    assert console.status_code == 200
    console_uuid = (await console.get_json())['data']['uuid']

    created = await schedule_app.client.post(
        '/api/v1/operations/schedule.create',
        headers=_credential_headers(secret),
        json=_create_payload(name='第三方早报'),
    )
    status, payload = await _json(created)
    assert status == 200
    third_party_uuid = payload['data']['uuid']

    rows = {row['uuid']: row for row in await _console_schedules(schedule_app)}
    assert rows[console_uuid]['owner_type'] == 'user'
    assert rows[third_party_uuid]['owner_type'] == 'bot'
    assert rows[third_party_uuid]['owner_ref'] == BOT_A


async def _op(app, secret: str, operation: str, body: dict | None = None):
    response = await app.client.post(
        f'/api/v1/operations/{operation}',
        headers=_credential_headers(secret),
        json=body or {},
    )
    return await _json(response)


async def _create_third_party(app, secret: str, **overrides) -> str:
    status, payload = await _op(app, secret, 'schedule.create', _create_payload(**overrides))
    assert status == 200, payload
    return payload['data']['uuid']


async def _create_console_task(app) -> str:
    created = await app.client.post(
        '/api/v1/schedules',
        headers=app.admin,
        json={
            'name': 'console-task',
            'schedule_type': 'interval',
            'interval_seconds': 86400,
            'action_spec': {
                'type': 'bot_message',
                'bot_uuid': BOT_A,
                'target': {'target_type': 'group', 'target_id': GROUP_ID},
                'message_chain': [{'type': 'Plain', 'text': 'console'}],
            },
        },
    )
    assert created.status_code == 200
    return (await created.get_json())['data']['uuid']


async def _insert_runs(app, schedule_uuid: str, count: int) -> None:
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    async with app.persistence.tenant_scope(app.workspace_uuid):
        for index in range(count):
            await app.persistence.execute_async(
                sa.insert(ScheduledTaskRun).values(
                    workspace_uuid=app.workspace_uuid,
                    task_uuid=schedule_uuid,
                    occurrence_key=f'run-{index}',
                    trigger_source='schedule',
                    scheduled_for=now + datetime.timedelta(seconds=index),
                    status='completed',
                    created_at=now + datetime.timedelta(seconds=index),
                )
            )


async def test_list_returns_only_this_bot_third_party_tasks_without_pagination(schedule_app):
    secret = await _prepare_allowed_group(schedule_app)
    first = await _create_third_party(schedule_app, secret, name='任务一')
    second = await _create_third_party(schedule_app, secret, name='任务二')
    console_uuid = await _create_console_task(schedule_app)

    status, payload = await _op(schedule_app, secret, 'schedule.list')
    assert status == 200
    assert payload['code'] == 0
    listed = payload['data']
    assert isinstance(listed, list)
    uuids = {row['uuid'] for row in listed}
    assert uuids == {first, second}
    assert console_uuid not in uuids
    assert all(row['owner_type'] == 'bot' and row['owner_ref'] == BOT_A for row in listed)


async def test_detail_shows_config_status_and_pause_reason(schedule_app):
    secret = await _prepare_allowed_group(schedule_app)
    schedule_uuid = await _create_third_party(schedule_app, secret)

    status, payload = await _op(schedule_app, secret, 'schedule.get', {'schedule_uuid': schedule_uuid})
    assert status == 200
    detail = payload['data']
    assert detail['uuid'] == schedule_uuid
    assert detail['name'] == '每日早报'
    assert detail['status'] == 'active'
    assert detail['pause_reason'] is None
    assert detail['action_spec']['target'] == {'target_type': 'group', 'target_id': GROUP_ID}

    paused = await _op(schedule_app, secret, 'schedule.pause', {'schedule_uuid': schedule_uuid})
    assert paused[0] == 200
    status, payload = await _op(schedule_app, secret, 'schedule.get', {'schedule_uuid': schedule_uuid})
    assert status == 200
    assert payload['data']['status'] == 'paused'
    assert payload['data']['pause_reason'] == 'manual'


async def test_third_party_can_pause_resume_and_delete_visible_task(schedule_app):
    secret = await _prepare_allowed_group(schedule_app)
    schedule_uuid = await _create_third_party(schedule_app, secret)

    status, payload = await _op(schedule_app, secret, 'schedule.pause', {'schedule_uuid': schedule_uuid})
    assert status == 200
    assert payload['data']['status'] == 'paused'

    status, payload = await _op(schedule_app, secret, 'schedule.resume', {'schedule_uuid': schedule_uuid})
    assert status == 200
    assert payload['data']['status'] == 'active'
    assert payload['data']['pause_reason'] is None

    status, payload = await _op(schedule_app, secret, 'schedule.delete', {'schedule_uuid': schedule_uuid})
    assert status == 200
    assert payload['data'] is True


async def test_console_task_is_missing_and_cannot_be_paused_or_deleted(schedule_app):
    secret = await _prepare_allowed_group(schedule_app)
    console_uuid = await _create_console_task(schedule_app)

    for operation, body in (
        ('schedule.get', {'schedule_uuid': console_uuid}),
        ('schedule.pause', {'schedule_uuid': console_uuid}),
        ('schedule.delete', {'schedule_uuid': console_uuid}),
        ('schedule.runs', {'schedule_uuid': console_uuid}),
    ):
        status, payload = await _op(schedule_app, secret, operation, body)
        assert status == 404, (operation, payload)
        assert payload['code'] == 'resource_not_found'

    listed = await schedule_app.client.get(f'/api/v1/schedules/{console_uuid}', headers=schedule_app.admin)
    assert listed.status_code == 200
    assert (await listed.get_json())['data']['uuid'] == console_uuid


async def test_second_credential_on_same_bot_can_manage_third_party_tasks(schedule_app):
    first = await _prepare_allowed_group(schedule_app)
    schedule_uuid = await _create_third_party(schedule_app, first, name='共享任务')
    second = await _issue_secret(schedule_app, BOT_A, 'rotated')

    status, payload = await _op(schedule_app, second, 'schedule.list')
    assert status == 200
    assert schedule_uuid in {row['uuid'] for row in payload['data']}

    status, payload = await _op(schedule_app, second, 'schedule.pause', {'schedule_uuid': schedule_uuid})
    assert status == 200
    assert payload['data']['status'] == 'paused'

    other_bot = await _issue_secret(schedule_app, BOT_B, 'other-bot')
    status, payload = await _op(schedule_app, other_bot, 'schedule.get', {'schedule_uuid': schedule_uuid})
    assert status == 404
    assert payload['code'] == 'resource_not_found'


async def test_runs_default_to_fifty_and_cap_at_two_hundred(schedule_app):
    secret = await _prepare_allowed_group(schedule_app)
    schedule_uuid = await _create_third_party(schedule_app, secret)
    await _insert_runs(schedule_app, schedule_uuid, 60)

    status, payload = await _op(schedule_app, secret, 'schedule.runs', {'schedule_uuid': schedule_uuid})
    assert status == 200
    assert len(payload['data']) == 50

    status, payload = await _op(schedule_app, secret, 'schedule.runs', {'schedule_uuid': schedule_uuid, 'limit': 200})
    assert status == 200
    assert len(payload['data']) == 60

    status, payload = await _op(schedule_app, secret, 'schedule.runs', {'schedule_uuid': schedule_uuid, 'limit': 201})
    assert status == 400
    assert payload['code'] == 'invalid_input'


async def test_deleted_task_detail_and_runs_are_unreadable(schedule_app):
    secret = await _prepare_allowed_group(schedule_app)
    schedule_uuid = await _create_third_party(schedule_app, secret)
    await _insert_runs(schedule_app, schedule_uuid, 2)

    status, payload = await _op(schedule_app, secret, 'schedule.delete', {'schedule_uuid': schedule_uuid})
    assert status == 200

    for operation in ('schedule.get', 'schedule.runs'):
        status, payload = await _op(schedule_app, secret, operation, {'schedule_uuid': schedule_uuid})
        assert status == 404, (operation, payload)
        assert payload['code'] == 'resource_not_found'


async def test_update_and_trigger_are_unavailable_to_third_party(schedule_app):
    secret = await _prepare_allowed_group(schedule_app)
    schedule_uuid = await _create_third_party(schedule_app, secret)

    for operation, body in (
        ('schedule.update', {'schedule_uuid': schedule_uuid, 'schedule_data': {'name': '改名'}}),
        ('schedule.trigger', {'schedule_uuid': schedule_uuid}),
    ):
        status, payload = await _op(schedule_app, secret, operation, body)
        assert status == 403, (operation, payload)
        assert payload['code'] == 'permission_denied'

    paused = await _op(schedule_app, secret, 'schedule.pause', {'schedule_uuid': schedule_uuid})
    assert paused[0] == 200
    run_at = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=3)).replace(
        microsecond=0, tzinfo=None
    )
    status, payload = await _op(
        schedule_app,
        secret,
        'schedule.resume',
        {'schedule_uuid': schedule_uuid, 'run_at': run_at.isoformat()},
    )
    assert status == 400
    assert payload['code'] == 'invalid_input'

    status, payload = await _op(schedule_app, secret, 'schedule.get', {'schedule_uuid': schedule_uuid})
    assert status == 200
    assert payload['data']['name'] == '每日早报'
    assert payload['data']['status'] == 'paused'


async def test_unknown_third_party_task_is_not_found(schedule_app):
    secret = await _prepare_allowed_group(schedule_app)
    missing = 'cccccccc-cccc-4ccc-8ccc-cccccccccccc'
    for operation, body in (
        ('schedule.get', {'schedule_uuid': missing}),
        ('schedule.pause', {'schedule_uuid': missing}),
        ('schedule.resume', {'schedule_uuid': missing}),
        ('schedule.delete', {'schedule_uuid': missing}),
        ('schedule.runs', {'schedule_uuid': missing}),
    ):
        status, payload = await _op(schedule_app, secret, operation, body)
        assert status == 404, (operation, payload)
        assert payload['code'] == 'resource_not_found'
