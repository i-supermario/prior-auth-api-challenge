from pydantic import BaseModel, ConfigDict, Field

from app.errors import FieldError

PROBLEM_JSON = "application/problem+json"


class Problem(BaseModel):
    """Every error response (RFC 9457 problem+json)."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "type": "urn:priorauth:error:NOT_FOUND",
                "title": "NOT_FOUND",
                "status": 404,
                "detail": "Request not found.",
                "request_id": "4f0c5c1e9d3a4b7e8a21c6d5b0e7f913",
                "errors": [],
            }
        }
    )
    type: str
    title: str
    status: int
    detail: str
    request_id: str
    errors: list[FieldError]


_DESCRIPTIONS = {
    401: "Missing, invalid or expired bearer token (`UNAUTHENTICATED`).",
    403: "Authenticated, but not allowed (`WRONG_ROLE`, or a reviewer rule such as `REVIEWER_CONFLICT`).",
    404: "No such resource, or one you cannot see (`NOT_FOUND`).",
    409: "Conflicts with current state (`IDEMPOTENCY_KEY_REUSED`, `INVALID_STATE`, `ALREADY_CLAIMED`).",
    422: "Validation failed (`VALIDATION_FAILED`). Phase 1: shape/type errors (`INVALID_FIELD`), all together. Phase 2, once the body parses: every business-rule error, all together.",
}

PROBLEM_RESPONSES = {
    status: {
        "model": Problem,
        "content": {PROBLEM_JSON: {}},
        "description": text,
    }
    for status, text in _DESCRIPTIONS.items()
}


def error_responses(*statuses: int) -> dict:
    """The `responses=` entry for a route: only the statuses it can actually return."""
    return {s: PROBLEM_RESPONSES[s] for s in statuses}


class PageQuery(BaseModel):
    """`?limit=&offset=` on every list route. Route-specific query models extend this."""

    limit: int = Field(50, ge=1, le=100)
    offset: int = Field(0, ge=0)
