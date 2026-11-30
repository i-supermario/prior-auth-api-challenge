"""What a service needs to know about the HTTP call it serves, for audit and PHI logs."""

from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request


def route_template(request: Request) -> str:
    """Matched route template, e.g. /v1/office/requests/{request_id}.

    Logged instead of the real path, so ids never reach the application logs.
    """
    route = request.scope.get("route")
    return route.path if route else "unmatched"


@dataclass(frozen=True)
class RequestContext:
    route: str  # matched route template
    http_request_id: str  # the X-Request-ID echoed to the client


def get_request_context(request: Request) -> RequestContext:
    return RequestContext(route=route_template(request), http_request_id=request.state.request_id)


RequestContextDep = Annotated[RequestContext, Depends(get_request_context)]
