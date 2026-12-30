"""HTTP acceptance for bot credentials and bot.me identity confirmation."""

from __future__ import annotations

import json
import logging
from types import SimpleNamespace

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
from langbot.pkg.api.http.service.schedule import ScheduleService
from langbot.pkg.api.http.service.user import UserService
from langbot.pkg.entity.persistence.bot import Bot
from langbot.pkg.persistence.mgr import PersistenceManager
from langbot.pkg.utils import constants
from langbot.pkg.workspace.collaboration import WorkspaceCollaborationService
from langbot.pkg.workspace.service import WorkspaceService


pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

BOT_A = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
BOT_B = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb'
WXID_A = 'wxid_should_never_leak_a'
WXID_B = 'wxid_should_never_leak_b'


def _auth(token: str, workspace_uuid: str | None = None) -> dict[str, str]:
    headers = {'Authorization': f'Bearer {token}'}
    if workspace_uuid is not None:
        headers['X-Workspace-Id'] = workspace_uuid
    return headers


def _credential_headers(secret: str, *, bearer: bool = False) -> dict[str, str]:
    if bearer:
        return {'Authorization': f'Bearer {secret}'}
    return {'X-Bot-Credential': secret}


async def _json(response):
    payload = await response.get_json()
    return response.status_code, payload


async def _insert_bot(persistence, workspace_uuid: str, bot_uuid: str, name: str, adapter: str, wxid: str) -> None:
    async with persistence.tenant_scope(workspace_uuid):
        await persistence.execute_async(
            sa.insert(Bot).values(
                uuid=bot_uuid,
                workspace_uuid=workspace_uuid,
                name=name,
                description='',
                adapter=adapter,
                adapter_config={'wxid': wxid, 'token': 'adapter-secret'},
                enable=True,
            )
        )


@pytest.fixture
async def credential_app(tmp_path, monkeypatch):
    instance_uuid = 'bot-credential-http-journey'
    monkeypatch.setattr(constants, 'instance_id', instance_uuid)

    application = SimpleNamespace(
        logger=logging.getLogger('bot-credential-http-journey'),
        instance_config=SimpleNamespace(
            data={
                'database': {
                    'use': 'sqlite',
                    'sqlite': {'path': str(tmp_path / 'langbot.db')},
                },
                'system': {
                    'jwt': {'secret': 'bot-credential-http-secret', 'expire': 3600},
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
        application.schedule_service = ScheduleService(application)
        from langbot.pkg.api.http.service.bot_credential import BotCredentialService

        application.bot_credential_service = BotCredentialService(application)
        application.application_api = ApplicationAPI(application)

        quart_app = Quart(__name__)
        await UserRouterGroup(application, quart_app).initialize()
        await WorkspacesRouterGroup(application, quart_app).initialize()
        await BotsRouterGroup(application, quart_app).initialize()
        await OperationsRouterGroup(application, quart_app).initialize()
        await SchedulesRouterGroup(application, quart_app).initialize()
        from langbot.pkg.api.http.controller.groups.bot_credentials import BotCredentialsRouterGroup

        await BotCredentialsRouterGroup(application, quart_app).initialize()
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
        await _insert_bot(persistence, workspace_uuid, BOT_A, '灵灵助手', 'gwpad', WXID_A)
        await _insert_bot(persistence, workspace_uuid, BOT_B, '另一台机器人', 'gwpad', WXID_B)
        yield SimpleNamespace(
            client=client,
            token=token,
            workspace_uuid=workspace_uuid,
            admin=_auth(token, workspace_uuid),
        )
    finally:
        await persistence.shutdown()


async def test_admin_issues_bot_credential_plaintext_once(credential_app):
    issued = await credential_app.client.post(
        f'/api/v1/platform/bots/{BOT_A}/credentials',
        headers=credential_app.admin,
        json={'name': 'primary'},
    )
    status, payload = await _json(issued)
    assert status == 200
    credential = payload['data']['credential']
    secret = credential['secret']
    assert secret.startswith('lbkc_')
    assert credential['bot_uuid'] == BOT_A
    assert credential.get('expires_at') in (None, '')

    listed = await credential_app.client.get(
        f'/api/v1/platform/bots/{BOT_A}/credentials',
        headers=credential_app.admin,
    )
    status, payload = await _json(listed)
    assert status == 200
    rows = payload['data']['credentials']
    assert len(rows) == 1
    assert 'secret' not in rows[0]
    assert secret not in json.dumps(payload)


async def test_two_credentials_survive_revoking_one(credential_app):
    first = await credential_app.client.post(
        f'/api/v1/platform/bots/{BOT_A}/credentials',
        headers=credential_app.admin,
        json={'name': 'old'},
    )
    second = await credential_app.client.post(
        f'/api/v1/platform/bots/{BOT_A}/credentials',
        headers=credential_app.admin,
        json={'name': 'new'},
    )
    first_body = (await first.get_json())['data']['credential']
    second_body = (await second.get_json())['data']['credential']

    revoked = await credential_app.client.delete(
        f'/api/v1/platform/bots/{BOT_A}/credentials/{first_body["uuid"]}',
        headers=credential_app.admin,
    )
    assert revoked.status_code == 200

    still_valid = await credential_app.client.post(
        '/api/v1/operations/bot.me',
        headers=_credential_headers(second_body['secret']),
        json={},
    )
    status, payload = await _json(still_valid)
    assert status == 200
    assert payload['data']['uuid'] == BOT_A

    revoked_call = await credential_app.client.post(
        '/api/v1/operations/bot.me',
        headers=_credential_headers(first_body['secret']),
        json={},
    )
    assert revoked_call.status_code == 401


async def test_bot_me_returns_bound_bot_without_wechat_id(credential_app):
    issued = await credential_app.client.post(
        f'/api/v1/platform/bots/{BOT_A}/credentials',
        headers=credential_app.admin,
        json={'name': 'identity'},
    )
    secret = (await issued.get_json())['data']['credential']['secret']

    for headers in (_credential_headers(secret), _credential_headers(secret, bearer=True)):
        response = await credential_app.client.post(
            '/api/v1/operations/bot.me',
            headers=headers,
            json={},
        )
        status, payload = await _json(response)
        assert status == 200
        assert payload['code'] == 0
        data = payload['data']
        assert data == {
            'uuid': BOT_A,
            'name': '灵灵助手',
            'adapter': 'gwpad',
            'enabled': True,
        }
        serialized = json.dumps(payload)
        assert WXID_A not in serialized
        assert 'wxid' not in serialized
        assert 'account_id' not in serialized


async def test_credential_cannot_impersonate_another_bot_or_manage_workspace(credential_app):
    issued_a = await credential_app.client.post(
        f'/api/v1/platform/bots/{BOT_A}/credentials',
        headers=credential_app.admin,
        json={'name': 'bot-a'},
    )
    issued_b = await credential_app.client.post(
        f'/api/v1/platform/bots/{BOT_B}/credentials',
        headers=credential_app.admin,
        json={'name': 'bot-b'},
    )
    secret_a = (await issued_a.get_json())['data']['credential']['secret']
    headers = _credential_headers(secret_a)

    mismatch = await credential_app.client.post(
        '/api/v1/operations/bot.me',
        headers=headers,
        json={'bot_uuid': BOT_B},
    )
    status, payload = await _json(mismatch)
    assert status == 403
    assert payload['code'] == 'bot_credential_mismatch'

    listed = await credential_app.client.post('/api/v1/operations/bot.list', headers=headers, json={})
    status, payload = await _json(listed)
    assert status == 403
    assert payload['code'] == 'permission_denied'

    for operation, body in (
        ('pipeline.update', {'pipeline_uuid': 'pipeline-1', 'pipeline_data': {}}),
        ('plugin.list', {}),
        ('knowledge.base.list', {}),
        ('provider.list', {}),
    ):
        denied = await credential_app.client.post(
            f'/api/v1/operations/{operation}',
            headers=headers,
            json=body,
        )
        status, payload = await _json(denied)
        assert status == 403
        assert payload['code'] == 'permission_denied'

    catalog = await credential_app.client.get('/api/v1/operations', headers=headers)
    assert catalog.status_code in {401, 403}

    rest_bots = await credential_app.client.get('/api/v1/platform/bots', headers=headers)
    assert rest_bots.status_code in {401, 403}

    other = await credential_app.client.post(
        '/api/v1/operations/bot.me',
        headers=_credential_headers((await issued_b.get_json())['data']['credential']['secret']),
        json={},
    )
    assert (await other.get_json())['data']['uuid'] == BOT_B


async def test_missing_wrong_and_revoked_credentials_are_unauthenticated(credential_app):
    issued = await credential_app.client.post(
        f'/api/v1/platform/bots/{BOT_A}/credentials',
        headers=credential_app.admin,
        json={'name': 'revoke-me'},
    )
    credential = (await issued.get_json())['data']['credential']

    missing = await credential_app.client.post('/api/v1/operations/bot.me', json={})
    status, payload = await _json(missing)
    assert status == 401
    assert payload['code'] == 'invalid_authentication'

    wrong = await credential_app.client.post(
        '/api/v1/operations/bot.me',
        headers=_credential_headers('lbkc_not-a-real-secret'),
        json={},
    )
    status, payload = await _json(wrong)
    assert status == 401
    assert payload['code'] == 'invalid_authentication'

    revoked = await credential_app.client.delete(
        f'/api/v1/platform/bots/{BOT_A}/credentials/{credential["uuid"]}',
        headers=credential_app.admin,
    )
    assert revoked.status_code == 200
    after_revoke = await credential_app.client.post(
        '/api/v1/operations/bot.me',
        headers=_credential_headers(credential['secret']),
        json={},
    )
    status, payload = await _json(after_revoke)
    assert status == 401
    assert payload['code'] == 'invalid_authentication'


async def test_console_schedules_still_create_edit_and_list(credential_app):
    created = await credential_app.client.post(
        '/api/v1/schedules',
        headers=credential_app.admin,
        json={
            'name': 'console-task',
            'schedule_type': 'interval',
            'interval_seconds': 86400,
            'action_spec': {
                'type': 'bot_message',
                'bot_uuid': BOT_A,
                'target': {'target_type': 'person', 'target_id': 'console-user'},
                'message_chain': [{'type': 'Plain', 'text': 'hello'}],
            },
        },
    )
    status, payload = await _json(created)
    assert status == 200
    schedule_uuid = payload['data']['uuid']

    updated = await credential_app.client.put(
        f'/api/v1/schedules/{schedule_uuid}',
        headers=credential_app.admin,
        json={'name': 'console-task-edited'},
    )
    status, payload = await _json(updated)
    assert status == 200
    assert payload['data']['name'] == 'console-task-edited'

    listed = await credential_app.client.get('/api/v1/schedules', headers=credential_app.admin)
    status, payload = await _json(listed)
    assert status == 200
    names = [item['name'] for item in payload['data']['schedules']]
    assert 'console-task-edited' in names

    triggered = await credential_app.client.post(
        f'/api/v1/schedules/{schedule_uuid}/trigger',
        headers=credential_app.admin,
        json={},
    )
    status, payload = await _json(triggered)
    assert status == 200
    assert payload['data'] is not None

    runs = await credential_app.client.get(
        f'/api/v1/schedules/{schedule_uuid}/runs',
        headers=credential_app.admin,
    )
    status, payload = await _json(runs)
    assert status == 200
    assert payload['data']['runs']
