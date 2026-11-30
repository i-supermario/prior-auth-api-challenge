"""FastAPI dependencies, each named once with Annotated and reused by every router.

A route asks for a service by type (`service: ReviewServiceDep`); FastAPI builds it from the
request's DB session, user, clock and context. Role checks are not here: each router applies
its own guard once with `APIRouter(dependencies=[...])`.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Annotated

from fastapi import Depends, Query, Request
from sqlalchemy.orm import Session

from app.api.routing import route_template
from app.auth import CurrentUser, get_current_user
from app.clock import get_now
from app.db.session import get_db
from app.services.admin import AdminService
from app.services.context import RequestContext
from app.services.notifications import NotificationService
from app.services.request_reads import RequestReadService
from app.services.review import ReviewService
from app.services.submission import SubmissionService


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


DbSession = Annotated[Session, Depends(get_db)]
CurrentUserDep = Annotated[CurrentUser, Depends(get_current_user)]
Now = Annotated[datetime, Depends(get_now)]
Context = Annotated[RequestContext, Depends(get_request_context)]
PageDep = Annotated[Page, Depends(get_page)]


def get_submission_service(
    db: DbSession, user: CurrentUserDep, now: Now, context: Context
) -> SubmissionService:
    return SubmissionService(db, user, now, context)


def get_request_reads(db: DbSession, user: CurrentUserDep, context: Context) -> RequestReadService:
    return RequestReadService(db, user, context)


def get_notification_service(
    db: DbSession, user: CurrentUserDep, now: Now, context: Context
) -> NotificationService:
    return NotificationService(db, user, now, context)


def get_review_service(
    db: DbSession, user: CurrentUserDep, now: Now, context: Context
) -> ReviewService:
    return ReviewService(db, user, now, context)


def get_admin_service(
    db: DbSession, user: CurrentUserDep, now: Now, context: Context
) -> AdminService:
    return AdminService(db, user, now, context)


SubmissionServiceDep = Annotated[SubmissionService, Depends(get_submission_service)]
RequestReadsDep = Annotated[RequestReadService, Depends(get_request_reads)]
NotificationServiceDep = Annotated[NotificationService, Depends(get_notification_service)]
ReviewServiceDep = Annotated[ReviewService, Depends(get_review_service)]
AdminServiceDep = Annotated[AdminService, Depends(get_admin_service)]
