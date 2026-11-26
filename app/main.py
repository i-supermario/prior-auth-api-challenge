import logging
import time
import uuid

from fastapi import APIRouter, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api import admin, member, provider, reviewer
from app.api.deps import route_template
from app.api.schemas.common import PROBLEM_JSON
from app.api.schemas.provider import SubmissionIn
from app.config import get_settings
from app.errors import ERROR_CODES, DomainError, FieldError, field_errors_from_pydantic

logger = logging.getLogger("priorauth")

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


router = APIRouter(prefix="/v1")


@router.get("/health")
def health() -> dict:
    return {"status": "ok"}


DESCRIPTION = (
    "Prior-authorization API for provider offices, reviewers, members and administrators. "
    "Partner integration guide: `docs/partner-guide.md`. Every error is "
    "`application/problem+json`; `type` is `urn:priorauth:error:<CODE>`.\n\n"
    "| Code | Meaning |\n|---|---|\n"
    + "\n".join(f"| `{code}` | {text} |" for code, text in ERROR_CODES.items())
)

TAGS = [
    {
        "name": "provider",
        "description": "Provider offices: submit requests, read results, poll notifications.",
    },
    {"name": "reviewer", "description": "Clinical reviewers: queue, claim, decide."},
    {"name": "member", "description": "Members: read their own requests."},
    {"name": "admin", "description": "Administrators: oversight, reassignment, audit, support."},
]


def add_openapi_details(app: FastAPI) -> None:
    """Fill in what FastAPI cannot infer: the submit body (the route reads a raw dict so
    rejected bodies can be logged) and problem+json as the only media type of error responses."""

    def build() -> dict:
        if app.openapi_schema:
            return app.openapi_schema
        spec = get_openapi(
            title=app.title,
            version=app.version,
            description=app.description,
            routes=app.routes,
            tags=app.openapi_tags,
        )
        schemas = spec["components"]["schemas"]
        submission_schema = SubmissionIn.model_json_schema(
            ref_template="#/components/schemas/{model}"
        )
        schemas.update(submission_schema.pop("$defs", {}))
        schemas["SubmissionIn"] = submission_schema
        submit = spec["paths"]["/v1/provider/requests"]["post"]
        submit["requestBody"] = {
            "required": True,
            "content": {
                "application/json": {"schema": {"$ref": "#/components/schemas/SubmissionIn"}}
            },
        }
        for operations in spec["paths"].values():
            for operation in operations.values():
                for response in operation["responses"].values():
                    content = response.get("content", {})
                    if PROBLEM_JSON in content:
                        response["content"] = {PROBLEM_JSON: content["application/json"]}
        app.openapi_schema = spec
        return spec

    app.openapi = build


def create_app() -> FastAPI:
    logging.basicConfig(level=get_settings().LOG_LEVEL)
    app = FastAPI(
        title="Prior Authorization API",
        version="1.0.0",
        description=DESCRIPTION,
        openapi_tags=TAGS,
    )
    add_openapi_details(app)
    app.middleware("http")(request_context_middleware)
    app.add_exception_handler(DomainError, domain_error_handler)
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    app.include_router(router)
    app.include_router(provider.router)
    app.include_router(reviewer.router)
    app.include_router(member.router)
    app.include_router(admin.router)
    return app
