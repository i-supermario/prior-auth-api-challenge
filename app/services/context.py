from dataclasses import dataclass


@dataclass(frozen=True)
class RequestContext:
    """What a service needs to know about the HTTP call it serves, for audit and PHI logs."""

    route: str  # matched route template, e.g. /v1/office/requests/{request_id}
    http_request_id: str  # the X-Request-ID echoed to the client
