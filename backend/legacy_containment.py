"""Containment of the legacy routes until the iOS app runs on ``/v1`` (roadmap "Legacy containment").

``/vision-query`` and ``/conversation/sessions…`` have no user authentication, and the legacy collection holds
quarantined records, so the legacy routes work only with ``CARVIS_ENV=local``. There is deliberately no setting that turns
them on elsewhere. Off means 404 before the body is read; ``/vapi-tool`` checks its secret first (see ``main``).
"""

from __future__ import annotations

from typing import Any, Callable, Coroutine

from fastapi import HTTPException
from fastapi.routing import APIRoute
from starlette.requests import Request
from starlette.responses import Response

from request_limits import announces_body, closing
from webhook_auth import LOCAL, WebhookConfigurationError, deployment_environment

NOT_FOUND_DETAIL = "Not Found"


def legacy_routes_on() -> bool:
    """Whether the legacy routes may answer. An unset or invalid environment means no."""
    try:
        return deployment_environment() == LOCAL
    except WebhookConfigurationError:
        return False


def contained_route(base: type[APIRoute]) -> type[APIRoute]:
    """``base`` whose routes answer 404 while the legacy routes are off, before anything of the request is read.

    The check runs in the matched route, so no spelling of the path can avoid it."""

    class ContainedRoute(base):  # type: ignore[valid-type, misc]
        contained = True

        def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
            handler = super().get_route_handler()

            async def guarded(request: Request) -> Response:
                if not legacy_routes_on():
                    refusal = HTTPException(status_code=404, detail=NOT_FOUND_DETAIL)
                    # An announced body stays unread, so the connection closes instead of draining it.
                    raise closing(refusal) if announces_body(request) else refusal
                return await handler(request)

            return guarded

    return ContainedRoute
