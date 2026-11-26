from fastapi import Request


def route_template(request: Request) -> str:
    """Full route template, e.g. /v1/provider/requests/{request_id}.

    Included routers are nested, so scope["route"].path lacks the include prefix.
    The prefix is whatever the real URL path has in front of the route's own segments.
    shortcut: assumes no path-converter params spanning several segments.
    """
    route = request.scope.get("route")
    if route is None:
        return "unmatched"
    own = route.path.strip("/").split("/") if route.path.strip("/") else []
    actual = request.scope["path"].strip("/").split("/")
    prefix = actual[: len(actual) - len(own)]
    return "/" + "/".join([*prefix, *own])
