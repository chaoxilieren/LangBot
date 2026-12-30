"""HTTP acceptance for target allowlist and one-click open."""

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
from langbot.pkg.api.http.controller.groups.user import UserRouterGroup
from langbot.pkg.api.http.controller.groups.workspaces import WorkspacesRouterGroup
from langbot.pkg.api.http.service.apikey import ApiKeyService
from langbot.pkg.api.http.service.bot import BotService
from langbot.pkg.api.http.service.monitoring import MonitoringService
from langbot.pkg.api.http.service.user import UserService
from langbot.pkg.entity.persistence.bot import Bot
from langbot.pkg.entity.persistence.monitoring import MonitoringSession
from langbot.pkg.persistence.mgr import PersistenceManager
from langbot.pkg.utils import constants
from langbot.pkg.workspace.collaboration import WorkspaceCollaborationService
from langbot.pkg.workspace.service import WorkspaceService


pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

BOT_A = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
BOT_B = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb'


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


def _identities(entries: list[dict]) -> set[tuple[str, str]]:
    return {(row['type'], row['id']) for row in entries}


@pytest.fixture
async def allowlist_app(tmp_path, monkeypatch):
    instance_uuid = 'bot-target-allowlist-http-journey'
    monkeypatch.setattr(constants, 'instance_id', instance_uuid)

    application = SimpleNamespace(
        logger=logging.getLogger('bot-target-allowlist-http-journey'),
        instance_config=SimpleNamespace(
            data={
                'database': {
                    'use': 'sqlite',
                    'sqlite': {'path': str(tmp_path / 'langbot.db')},
                },
                'system': {
                    'jwt': {'secret': 'bot-target-allowlist-http-secret', 'expire': 3600},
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


async def test_new_bot_target_allowlist_is_empty_and_open_all_is_off(allowlist_app):
    response = await allowlist_app.client.get(
        f'/api/v1/platform/bots/{BOT_A}/target-allowlist',
        headers=allowlist_app.admin,
    )
    status, payload = await _json(response)
    assert status == 200
    assert payload['code'] == 0
    policy = payload['data']['target_allowlist']
    assert policy['entries'] == []
    assert policy['open_all'] is False
    assert policy['allowed'] == []


async def test_admin_saves_target_allowlist_from_session_candidates(allowlist_app):
    await _insert_session(
        allowlist_app.persistence,
        allowlist_app.workspace_uuid,
        BOT_A,
        'group_room_a',
        user_id='member-a',
        user_name='群里的人',
        bot_name='灵灵助手',
    )
    await _insert_session(
        allowlist_app.persistence,
        allowlist_app.workspace_uuid,
        BOT_A,
        'person_user_a',
        user_id='user_a',
        user_name='张三',
        bot_name='灵灵助手',
    )

    saved = await allowlist_app.client.put(
        f'/api/v1/platform/bots/{BOT_A}/target-allowlist',
        headers=allowlist_app.admin,
        json={
            'entries': [
                {'type': 'group', 'id': 'room_a'},
                {'type': 'person', 'id': 'user_a'},
            ],
            'open_all': False,
        },
    )
    status, payload = await _json(saved)
    assert status == 200
    policy = payload['data']['target_allowlist']
    assert _identities(policy['entries']) == {('group', 'room_a'), ('person', 'user_a')}
    assert policy['open_all'] is False

    loaded = await allowlist_app.client.get(
        f'/api/v1/platform/bots/{BOT_A}/target-allowlist',
        headers=allowlist_app.admin,
    )
    status, payload = await _json(loaded)
    assert status == 200
    assert _identities(payload['data']['target_allowlist']['entries']) == {
        ('group', 'room_a'),
        ('person', 'user_a'),
    }

    rejected = await allowlist_app.client.put(
        f'/api/v1/platform/bots/{BOT_A}/target-allowlist',
        headers=allowlist_app.admin,
        json={'entries': [{'type': 'group', 'id': 'never_talked'}], 'open_all': False},
    )
    status, payload = await _json(rejected)
    assert status == 404
    assert payload['code'] == 'resource_not_found'


async def test_admin_can_toggle_open_all(allowlist_app):
    await _insert_session(
        allowlist_app.persistence,
        allowlist_app.workspace_uuid,
        BOT_A,
        'group_room_a',
        user_id='member-a',
        user_name='群里的人',
        bot_name='灵灵助手',
    )
    await allowlist_app.client.put(
        f'/api/v1/platform/bots/{BOT_A}/target-allowlist',
        headers=allowlist_app.admin,
        json={'entries': [{'type': 'group', 'id': 'room_a'}], 'open_all': False},
    )

    opened = await allowlist_app.client.put(
        f'/api/v1/platform/bots/{BOT_A}/target-allowlist',
        headers=allowlist_app.admin,
        json={'open_all': True},
    )
    status, payload = await _json(opened)
    assert status == 200
    assert payload['data']['target_allowlist']['open_all'] is True
    assert _identities(payload['data']['target_allowlist']['entries']) == {('group', 'room_a')}

    closed = await allowlist_app.client.put(
        f'/api/v1/platform/bots/{BOT_A}/target-allowlist',
        headers=allowlist_app.admin,
        json={'open_all': False},
    )
    status, payload = await _json(closed)
    assert status == 200
    assert payload['data']['target_allowlist']['open_all'] is False
    assert _identities(payload['data']['target_allowlist']['entries']) == {('group', 'room_a')}


async def test_empty_allowlist_denies_and_open_all_allows_current_candidates(allowlist_app):
    await _insert_session(
        allowlist_app.persistence,
        allowlist_app.workspace_uuid,
        BOT_A,
        'group_room_a',
        user_id='member-a',
        user_name='群里的人',
        bot_name='灵灵助手',
    )
    await _insert_session(
        allowlist_app.persistence,
        allowlist_app.workspace_uuid,
        BOT_A,
        'person_user_a',
        user_id='user_a',
        user_name='张三',
        bot_name='灵灵助手',
    )

    empty = await allowlist_app.client.get(
        f'/api/v1/platform/bots/{BOT_A}/target-allowlist',
        headers=allowlist_app.admin,
    )
    status, payload = await _json(empty)
    assert status == 200
    assert payload['data']['target_allowlist']['allowed'] == []

    saved = await allowlist_app.client.put(
        f'/api/v1/platform/bots/{BOT_A}/target-allowlist',
        headers=allowlist_app.admin,
        json={'entries': [{'type': 'group', 'id': 'room_a'}], 'open_all': False},
    )
    status, payload = await _json(saved)
    assert status == 200
    assert _identities(payload['data']['target_allowlist']['allowed']) == {('group', 'room_a')}

    opened = await allowlist_app.client.put(
        f'/api/v1/platform/bots/{BOT_A}/target-allowlist',
        headers=allowlist_app.admin,
        json={'open_all': True},
    )
    status, payload = await _json(opened)
    assert status == 200
    assert _identities(payload['data']['target_allowlist']['allowed']) == {
        ('group', 'room_a'),
        ('person', 'user_a'),
    }

    closed = await allowlist_app.client.put(
        f'/api/v1/platform/bots/{BOT_A}/target-allowlist',
        headers=allowlist_app.admin,
        json={'open_all': False},
    )
    status, payload = await _json(closed)
    assert status == 200
    assert _identities(payload['data']['target_allowlist']['allowed']) == {('group', 'room_a')}


async def test_credential_cannot_modify_target_allowlist_or_open_all(allowlist_app):
    await _insert_session(
        allowlist_app.persistence,
        allowlist_app.workspace_uuid,
        BOT_A,
        'group_room_a',
        user_id='member-a',
        user_name='群里的人',
        bot_name='灵灵助手',
    )
    secret = await _issue_secret(allowlist_app, BOT_A, 'allowlist')
    headers = _credential_headers(secret)

    denied_get = await allowlist_app.client.get(
        f'/api/v1/platform/bots/{BOT_A}/target-allowlist',
        headers=headers,
    )
    assert denied_get.status_code in {401, 403}

    denied_put = await allowlist_app.client.put(
        f'/api/v1/platform/bots/{BOT_A}/target-allowlist',
        headers=headers,
        json={'entries': [{'type': 'group', 'id': 'room_a'}], 'open_all': True},
    )
    assert denied_put.status_code in {401, 403}

    loaded = await allowlist_app.client.get(
        f'/api/v1/platform/bots/{BOT_A}/target-allowlist',
        headers=allowlist_app.admin,
    )
    status, payload = await _json(loaded)
    assert status == 200
    assert payload['data']['target_allowlist']['entries'] == []
    assert payload['data']['target_allowlist']['open_all'] is False


async def test_target_allowlist_is_independent_from_reception_list(allowlist_app):
    await _insert_session(
        allowlist_app.persistence,
        allowlist_app.workspace_uuid,
        BOT_A,
        'group_unnamed',
        user_id='member-1',
        user_name='路人',
        bot_name='灵灵助手',
    )
    updated = await allowlist_app.client.put(
        f'/api/v1/platform/bots/{BOT_A}',
        headers=allowlist_app.admin,
        json={
            'message_policy': {
                'trigger': {
                    'access-control': {
                        'mode': 'whitelist',
                        'whitelist': ['group_unnamed'],
                        'blacklist': [],
                        'whitelist-notes': [{'entry': 'group_unnamed', 'note': '接待备注甲'}],
                        'blacklist-notes': [],
                    }
                }
            }
        },
    )
    assert updated.status_code == 200

    loaded = await allowlist_app.client.get(
        f'/api/v1/platform/bots/{BOT_A}/target-allowlist',
        headers=allowlist_app.admin,
    )
    status, payload = await _json(loaded)
    assert status == 200
    assert payload['data']['target_allowlist']['entries'] == []
    assert payload['data']['target_allowlist']['open_all'] is False

    saved = await allowlist_app.client.put(
        f'/api/v1/platform/bots/{BOT_A}/target-allowlist',
        headers=allowlist_app.admin,
        json={'entries': [{'type': 'group', 'id': 'unnamed'}], 'open_all': False},
    )
    assert saved.status_code == 200

    bot = await allowlist_app.client.get(f'/api/v1/platform/bots/{BOT_A}', headers=allowlist_app.admin)
    status, payload = await _json(bot)
    assert status == 200
    access = payload['data']['bot']['message_policy']['trigger']['access-control']
    assert access['mode'] == 'whitelist'
    assert access['whitelist'] == ['group_unnamed']
    assert access['whitelist-notes'] == [{'entry': 'group_unnamed', 'note': '接待备注甲'}]
