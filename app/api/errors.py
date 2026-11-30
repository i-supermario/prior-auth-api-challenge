"""Turn every error into an application/problem+json response."""

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.errors import DomainError, FieldError, field_errors_from_pydantic
from app.schemas.common import PROBLEM_JSON

# Codes for errors that do not come from our own DomainError classes.
HTTP_STATUS_CODES = {
    400: "BAD_REQUEST",
    401: "UNAUTHENTICATED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
    409: "CONFLICT",
    422: "VALIDATION_FAILED",
}


def problem_response(
    request: Request,
    status: int,
    code: str,
    title: str,
    detail: str,
    errors: list[FieldError] | None = None,
) -> JSONResponse:
    body = {
        "type": f"urn:priorauth:error:{code}",
        "title": title,
        "status": status,
        "detail": detail,
        "request_id": request.state.request_id,
        "errors": [e.model_dump() for e in errors or []],
    }
    return JSONResponse(body, status_code=status, media_type=PROBLEM_JSON)


async def domain_error_handler(request: Request, exc: DomainError) -> JSONResponse:
    return problem_response(request, exc.status, exc.code, exc.code, exc.detail, exc.errors)


async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    code = HTTP_STATUS_CODES.get(exc.status_code, "HTTP_ERROR")
    return problem_response(request, exc.status_code, code, code, str(exc.detail))


async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    errors = field_errors_from_pydantic(exc.errors())
    return problem_response(
        request, 422, "VALIDATION_FAILED", "VALIDATION_FAILED", "Request validation failed", errors
    )
