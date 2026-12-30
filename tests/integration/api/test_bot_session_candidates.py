"""HTTP acceptance for session candidates and session remarks."""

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


@pytest.fixture
async def session_app(tmp_path, monkeypatch):
    instance_uuid = 'bot-session-candidate-http-journey'
    monkeypatch.setattr(constants, 'instance_id', instance_uuid)

    application = SimpleNamespace(
        logger=logging.getLogger('bot-session-candidate-http-journey'),
        instance_config=SimpleNamespace(
            data={
                'database': {
                    'use': 'sqlite',
                    'sqlite': {'path': str(tmp_path / 'langbot.db')},
                },
                'system': {
                    'jwt': {'secret': 'bot-session-candidate-http-secret', 'expire': 3600},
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

        application.bot_credential_service = BotCredentialService(application)
        application.bot_session_candidate_service = BotSessionCandidateService(application)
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


async def test_third_party_lists_bound_bot_group_and_person_candidates(session_app):
    await _insert_session(
        session_app.persistence,
        session_app.workspace_uuid,
        BOT_A,
        'group_room_a',
        user_id='member-a',
        user_name='群里的人',
        bot_name='灵灵助手',
    )
    await _insert_session(
        session_app.persistence,
        session_app.workspace_uuid,
        BOT_A,
        'person_user_a',
        user_id='user_a',
        user_name='张三',
        bot_name='灵灵助手',
    )
    await _insert_session(
        session_app.persistence,
        session_app.workspace_uuid,
        BOT_B,
        'group_room_b',
        user_id='member-b',
        user_name='另一群',
        bot_name='另一台机器人',
    )
    secret = await _issue_secret(session_app, BOT_A, 'candidates')

    response = await session_app.client.post(
        '/api/v1/operations/bot.session_candidates',
        headers=_credential_headers(secret),
        json={},
    )
    status, payload = await _json(response)
    assert status == 200
    assert payload['code'] == 0
    rows = payload['data']['candidates']
    identities = {(row['type'], row['id']) for row in rows}
    assert identities == {('group', 'room_a'), ('person', 'user_a')}
    assert ('group', 'room_b') not in identities
    assert ('person', 'never_talked') not in identities


async def test_session_candidates_default_page_and_reject_out_of_range(session_app):
    for index in range(51):
        await _insert_session(
            session_app.persistence,
            session_app.workspace_uuid,
            BOT_A,
            f'person_user_{index:02d}',
            user_id=f'user_{index:02d}',
            user_name=f'用户{index:02d}',
            bot_name='灵灵助手',
        )
    secret = await _issue_secret(session_app, BOT_A, 'pager')

    default_page = await session_app.client.post(
        '/api/v1/operations/bot.session_candidates',
        headers=_credential_headers(secret),
        json={},
    )
    status, payload = await _json(default_page)
    assert status == 200
    assert payload['data']['limit'] == 50
    assert payload['data']['offset'] == 0
    assert payload['data']['total'] == 51
    assert len(payload['data']['candidates']) == 50

    too_large = await session_app.client.post(
        '/api/v1/operations/bot.session_candidates',
        headers=_credential_headers(secret),
        json={'limit': 201},
    )
    status, payload = await _json(too_large)
    assert status == 400
    assert payload['code'] == 'invalid_input'

    zero_limit = await session_app.client.post(
        '/api/v1/operations/bot.session_candidates',
        headers=_credential_headers(secret),
        json={'limit': 0},
    )
    status, payload = await _json(zero_limit)
    assert status == 400
    assert payload['code'] == 'invalid_input'

    max_page = await session_app.client.post(
        '/api/v1/operations/bot.session_candidates',
        headers=_credential_headers(secret),
        json={'limit': 200},
    )
    status, payload = await _json(max_page)
    assert status == 200
    assert payload['data']['limit'] == 200
    assert len(payload['data']['candidates']) == 51


async def test_session_candidates_filter_by_type_and_search(session_app):
    await _insert_session(
        session_app.persistence,
        session_app.workspace_uuid,
        BOT_A,
        'group_ops_room',
        user_id='member-ops',
        user_name='值班同事',
        bot_name='灵灵助手',
    )
    await _insert_session(
        session_app.persistence,
        session_app.workspace_uuid,
        BOT_A,
        'person_alice',
        user_id='alice',
        user_name='爱丽丝',
        bot_name='灵灵助手',
    )
    secret = await _issue_secret(session_app, BOT_A, 'search')

    groups = await session_app.client.post(
        '/api/v1/operations/bot.session_candidates',
        headers=_credential_headers(secret),
        json={'types': ['group']},
    )
    status, payload = await _json(groups)
    assert status == 200
    assert {(row['type'], row['id']) for row in payload['data']['candidates']} == {('group', 'ops_room')}

    by_id = await session_app.client.post(
        '/api/v1/operations/bot.session_candidates',
        headers=_credential_headers(secret),
        json={'q': 'ops_room'},
    )
    status, payload = await _json(by_id)
    assert status == 200
    assert {(row['type'], row['id']) for row in payload['data']['candidates']} == {('group', 'ops_room')}

    by_name = await session_app.client.post(
        '/api/v1/operations/bot.session_candidates',
        headers=_credential_headers(secret),
        json={'q': '爱丽丝'},
    )
    status, payload = await _json(by_name)
    assert status == 200
    assert {(row['type'], row['id']) for row in payload['data']['candidates']} == {('person', 'alice')}

    by_type_prefix = await session_app.client.post(
        '/api/v1/operations/bot.session_candidates',
        headers=_credential_headers(secret),
        json={'q': 'group'},
    )
    status, payload = await _json(by_type_prefix)
    assert status == 200
    assert payload['data']['candidates'] == []


async def test_admin_saves_session_remark_without_changing_target_id(session_app):
    await _insert_session(
        session_app.persistence,
        session_app.workspace_uuid,
        BOT_A,
        'group_unnamed',
        user_id='member-1',
        user_name='路人',
        bot_name='灵灵助手',
    )
    saved = await session_app.client.put(
        f'/api/v1/platform/bots/{BOT_A}/session-remarks',
        headers=session_app.admin,
        json={'type': 'group', 'id': 'unnamed', 'remark': '财务对接群'},
    )
    status, payload = await _json(saved)
    assert status == 200
    assert payload['data']['remark']['type'] == 'group'
    assert payload['data']['remark']['id'] == 'unnamed'
    assert payload['data']['remark']['remark'] == '财务对接群'

    secret = await _issue_secret(session_app, BOT_A, 'remark')
    listed = await session_app.client.post(
        '/api/v1/operations/bot.session_candidates',
        headers=_credential_headers(secret),
        json={},
    )
    status, payload = await _json(listed)
    assert status == 200
    (row,) = payload['data']['candidates']
    assert row['type'] == 'group'
    assert row['id'] == 'unnamed'
    assert row['remark'] == '财务对接群'

    by_remark = await session_app.client.post(
        '/api/v1/operations/bot.session_candidates',
        headers=_credential_headers(secret),
        json={'q': '财务对接'},
    )
    status, payload = await _json(by_remark)
    assert status == 200
    assert {(item['type'], item['id']) for item in payload['data']['candidates']} == {('group', 'unnamed')}


async def test_session_remark_does_not_reuse_reception_remark(session_app):
    await _insert_session(
        session_app.persistence,
        session_app.workspace_uuid,
        BOT_A,
        'group_unnamed',
        user_id='member-1',
        user_name='路人',
        bot_name='灵灵助手',
    )
    updated = await session_app.client.put(
        f'/api/v1/platform/bots/{BOT_A}',
        headers=session_app.admin,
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

    saved = await session_app.client.put(
        f'/api/v1/platform/bots/{BOT_A}/session-remarks',
        headers=session_app.admin,
        json={'type': 'group', 'id': 'unnamed', 'remark': '会话备注乙'},
    )
    assert saved.status_code == 200

    secret = await _issue_secret(session_app, BOT_A, 'split-notes')
    listed = await session_app.client.post(
        '/api/v1/operations/bot.session_candidates',
        headers=_credential_headers(secret),
        json={},
    )
    status, payload = await _json(listed)
    assert status == 200
    (row,) = payload['data']['candidates']
    assert row['remark'] == '会话备注乙'
    assert '接待备注甲' not in str(payload)

    bot = await session_app.client.get(f'/api/v1/platform/bots/{BOT_A}', headers=session_app.admin)
    status, payload = await _json(bot)
    assert status == 200
    notes = payload['data']['bot']['message_policy']['trigger']['access-control']['whitelist-notes']
    assert notes == [{'entry': 'group_unnamed', 'note': '接待备注甲'}]


async def test_credential_cannot_read_another_bot_session_candidates(session_app):
    await _insert_session(
        session_app.persistence,
        session_app.workspace_uuid,
        BOT_A,
        'person_user_a',
        user_id='user_a',
        user_name='张三',
        bot_name='灵灵助手',
    )
    await _insert_session(
        session_app.persistence,
        session_app.workspace_uuid,
        BOT_B,
        'person_user_b',
        user_id='user_b',
        user_name='李四',
        bot_name='另一台机器人',
    )
    secret_a = await _issue_secret(session_app, BOT_A, 'bot-a')
    listed = await session_app.client.post(
        '/api/v1/operations/bot.session_candidates',
        headers=_credential_headers(secret_a),
        json={},
    )
    status, payload = await _json(listed)
    assert status == 200
    assert {(row['type'], row['id']) for row in payload['data']['candidates']} == {('person', 'user_a')}

    mismatch = await session_app.client.post(
        '/api/v1/operations/bot.session_candidates',
        headers=_credential_headers(secret_a),
        json={'bot_uuid': BOT_B},
    )
    status, payload = await _json(mismatch)
    assert status == 403
    assert payload['code'] == 'bot_credential_mismatch'
