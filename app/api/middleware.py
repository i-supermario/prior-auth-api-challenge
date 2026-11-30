"""Per-request id, one PHI-free log line, and a 500 for anything unhandled."""

import logging
import time
import uuid

from fastapi import Request

from app.api.errors import problem_response
from app.request_context import route_template

logger = logging.getLogger("priorauth")


async def request_context_middleware(request: Request, call_next):
    """Assign a request id, log one PHI-free line per request, echo the id in the response."""
    request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex
    request.state.request_id = request_id
    start = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception as exc:  # noqa: BLE001
        # Never log the exception text or body: they could contain PHI (or SQL parameters).
        logger.error("request_id=%s unhandled=%s", request_id, type(exc).__name__)
        response = problem_response(
            request, 500, "INTERNAL_ERROR", "INTERNAL_ERROR", "Internal server error"
        )
    response.headers["X-Request-ID"] = request_id

    logger.info(
        "request_id=%s method=%s route=%s status=%s user_id=%s duration_ms=%.1f",
        request_id,
        request.method,
        route_template(request),
        response.status_code,
        getattr(request.state, "user_id", "-"),
        (time.perf_counter() - start) * 1000,
    )
    return response
