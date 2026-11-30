"""Builds the FastAPI app: routers, error handlers, middleware and API docs."""

import logging
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.utils import get_openapi
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api import admin, member, office, reviewer
from app.api.errors import domain_error_handler, http_exception_handler, validation_error_handler
from app.api.middleware import request_context_middleware
from app.config import get_settings
from app.db.session import engine
from app.errors import DomainError
from app.schemas.office import SubmissionIn

router = APIRouter(prefix="/v1")


@router.get("/health")
def health() -> dict:
    return {"status": "ok"}


DESCRIPTION = (
    "Prior-authorization API for provider offices, reviewers, members and administrators. "
    "Every error is `application/problem+json`; `type` is `urn:priorauth:error:<CODE>`. "
    "The partner guide (`docs/partner-guide.md`) lists every error code."
)

TAGS = [
    {
        "name": "office",
        "description": "Provider offices: submit requests, read results, poll notifications.",
    },
    {"name": "reviewer", "description": "Clinical reviewers: queue, claim, decide."},
    {"name": "member", "description": "Members: read their own requests."},
    {"name": "admin", "description": "Administrators: oversight, reassignment, audit, support."},
]


def document_submit_body(app: FastAPI) -> None:
    """The submit route reads a raw dict (so rejected bodies can be logged), so FastAPI
    cannot infer its body schema. Add SubmissionIn to the generated spec by hand."""

    def build() -> dict:
        if not app.openapi_schema:
            spec = get_openapi(
                title=app.title,
                version=app.version,
                description=app.description,
                routes=app.routes,
                tags=app.openapi_tags,
            )
            schema = SubmissionIn.model_json_schema(ref_template="#/components/schemas/{model}")
            spec["components"]["schemas"].update(schema.pop("$defs", {}), SubmissionIn=schema)
            spec["paths"]["/v1/office/requests"]["post"]["requestBody"] = {
                "required": True,
                "content": {
                    "application/json": {"schema": {"$ref": "#/components/schemas/SubmissionIn"}}
                },
            }
            app.openapi_schema = spec
        return app.openapi_schema

    app.openapi = build


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    engine.dispose()  # close pooled connections on shutdown


def create_app() -> FastAPI:
    logging.basicConfig(level=get_settings().LOG_LEVEL)
    app = FastAPI(
        lifespan=lifespan,
        title="Prior Authorization API",
        version="1.0.0",
        description=DESCRIPTION,
        openapi_tags=TAGS,
    )
    document_submit_body(app)
    app.middleware("http")(request_context_middleware)
    app.add_exception_handler(DomainError, domain_error_handler)
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    app.include_router(router)
    app.include_router(office.router)
    app.include_router(reviewer.router)
    app.include_router(member.router)
    app.include_router(admin.router)
    return app
