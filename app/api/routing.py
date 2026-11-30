"""Small HTTP helpers shared by the routers."""

from dataclasses import dataclass

from fastapi import Query, Request

from app.services.context import RequestContext


def route_template(request: Request) -> str:
    """Matched route template, e.g. /v1/office/requests/{request_id}.

    Logged instead of the real path, so ids never reach the application logs.
    """
    route = request.scope.get("route")
    return route.path if route else "unmatched"


def get_request_context(request: Request) -> RequestContext:
    """The route and request id a service needs for audit and PHI-access logging."""
    return RequestContext(route=route_template(request), http_request_id=request.state.request_id)


@dataclass(frozen=True)
class Page:
    limit: int
    offset: int


def get_page(limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0)) -> Page:
    """`?limit=&offset=` paging, the same on every list endpoint."""
    return Page(limit=limit, offset=offset)
