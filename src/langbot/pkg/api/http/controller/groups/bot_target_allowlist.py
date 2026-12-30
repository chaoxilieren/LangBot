from __future__ import annotations

from ....application.contracts import ApplicationAPIException
from ...authz import Permission
from ...context import RequestContext
from .....workspace.errors import WorkspaceNotFoundError
from .. import group


@group.group_class('bot_target_allowlist', '/api/v1/platform/bots')
class BotTargetAllowlistRouterGroup(group.RouterGroup):
    async def initialize(self) -> None:
        @self.route(
            '/<bot_uuid>/target-allowlist',
            methods=['GET'],
            auth_type=group.AuthType.USER_TOKEN_OR_API_KEY,
            permission=Permission.RESOURCE_VIEW,
        )
        async def get_target_allowlist(bot_uuid: str, request_context: RequestContext) -> str:
            try:
                policy = await self.ap.bot_target_allowlist_service.get_policy(request_context, bot_uuid)
            except WorkspaceNotFoundError:
                return self.http_status(404, 'resource_not_found', 'Bot not found')
            except ApplicationAPIException as exc:
                return self.http_status(exc.error.status_code, exc.error.code, exc.error.message)
            return self.success(data={'target_allowlist': policy})

        @self.route(
            '/<bot_uuid>/target-allowlist',
            methods=['PUT'],
            auth_type=group.AuthType.USER_TOKEN_OR_API_KEY,
            permission=Permission.RESOURCE_MANAGE,
        )
        async def save_target_allowlist(bot_uuid: str, request_context: RequestContext) -> str:
            json_data = await group.require_json_object()
            try:
                policy = await self.ap.bot_target_allowlist_service.save_policy(
                    request_context,
                    bot_uuid,
                    json_data.get('entries'),
                    json_data.get('open_all'),
                )
            except WorkspaceNotFoundError as error:
                message = str(error) or 'Bot not found'
                return self.http_status(404, 'resource_not_found', message)
            except ApplicationAPIException as exc:
                return self.http_status(exc.error.status_code, exc.error.code, exc.error.message)
            except ValueError as error:
                return self.http_status(400, 'invalid_input', str(error))
            return self.success(data={'target_allowlist': policy})
