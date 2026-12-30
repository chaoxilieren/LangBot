from __future__ import annotations

from ....application.contracts import ApplicationAPIException
from ...authz import Permission
from ...context import RequestContext
from .....workspace.errors import WorkspaceNotFoundError
from .. import group


@group.group_class('bot_credentials', '/api/v1/platform/bots')
class BotCredentialsRouterGroup(group.RouterGroup):
    async def initialize(self) -> None:
        @self.route(
            '/<bot_uuid>/credentials',
            methods=['GET'],
            auth_type=group.AuthType.USER_TOKEN_OR_API_KEY,
            permission=Permission.RESOURCE_VIEW,
        )
        async def list_credentials(bot_uuid: str, request_context: RequestContext) -> str:
            try:
                credentials = await self.ap.bot_credential_service.list_credentials(request_context, bot_uuid)
            except WorkspaceNotFoundError:
                return self.http_status(404, 'resource_not_found', 'Bot not found')
            return self.success(data={'credentials': credentials})

        @self.route(
            '/<bot_uuid>/credentials',
            methods=['POST'],
            auth_type=group.AuthType.USER_TOKEN_OR_API_KEY,
            permission=Permission.RESOURCE_MANAGE,
        )
        async def create_credential(bot_uuid: str, request_context: RequestContext) -> str:
            json_data = await group.require_json_object()
            try:
                credential = await self.ap.bot_credential_service.create_credential(
                    request_context,
                    bot_uuid,
                    json_data.get('name', ''),
                )
            except WorkspaceNotFoundError:
                return self.http_status(404, 'resource_not_found', 'Bot not found')
            except ValueError as error:
                return self.http_status(400, 'invalid_input', str(error))
            return self.success(data={'credential': credential})

        @self.route(
            '/<bot_uuid>/credentials/<credential_uuid>',
            methods=['DELETE'],
            auth_type=group.AuthType.USER_TOKEN_OR_API_KEY,
            permission=Permission.RESOURCE_MANAGE,
        )
        async def revoke_credential(
            bot_uuid: str,
            credential_uuid: str,
            request_context: RequestContext,
        ) -> str:
            try:
                await self.ap.bot_credential_service.revoke_credential(
                    request_context,
                    bot_uuid,
                    credential_uuid,
                )
            except WorkspaceNotFoundError:
                return self.http_status(404, 'resource_not_found', 'Bot credential not found')
            except ApplicationAPIException as exc:
                return self.http_status(exc.error.status_code, exc.error.code, exc.error.message)
            return self.success()
