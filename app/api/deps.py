from fastapi import Request


def route_template(request: Request) -> str:
    """Matched route template, e.g. /v1/provider/requests/{request_id}.

    Routers carry their full /v1/... prefix on the constructor, so route.path is complete.
    """
    route = request.scope.get("route")
    return route.path if route else "unmatched"
