from fastapi import Request


def route_template(request: Request) -> str:
    """Matched route template, e.g. /v1/office/requests/{request_id}.

    Logged instead of the real path, so ids never reach the application logs.
    """
    route = request.scope.get("route")
    return route.path if route else "unmatched"
