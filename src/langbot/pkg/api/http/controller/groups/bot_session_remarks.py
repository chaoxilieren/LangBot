from __future__ import annotations

from ....application.contracts import ApplicationAPIException
from ...authz import Permission
from ...context import RequestContext
from .....workspace.errors import WorkspaceNotFoundError
from .. import group


@group.group_class('bot_session_remarks', '/api/v1/platform/bots')
class BotSessionRemarksRouterGroup(group.RouterGroup):
    async def initialize(self) -> None:
        @self.route(
            '/<bot_uuid>/session-remarks',
            methods=['PUT'],
            auth_type=group.AuthType.USER_TOKEN_OR_API_KEY,
            permission=Permission.RESOURCE_MANAGE,
        )
        async def save_session_remark(bot_uuid: str, request_context: RequestContext) -> str:
            json_data = await group.require_json_object()
            try:
                remark = await self.ap.bot_session_candidate_service.save_session_remark(
                    request_context,
                    bot_uuid,
                    json_data.get('type'),
                    json_data.get('id'),
                    json_data.get('remark'),
                )
            except WorkspaceNotFoundError:
                return self.http_status(404, 'resource_not_found', 'Session candidate not found')
            except ApplicationAPIException as exc:
                return self.http_status(exc.error.status_code, exc.error.code, exc.error.message)
            except ValueError as error:
                return self.http_status(400, 'invalid_input', str(error))
            return self.success(data={'remark': remark})
