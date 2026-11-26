from datetime import datetime

from fastapi import APIRouter, Body, Depends, Header, Request, Response
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.api.schemas.provider import RequestOut, SubmissionIn
from app.auth import Principal, Role, require_role
from app.clock import get_now
from app.db.session import get_attempt_session, get_db
from app.domain import submission
from app.errors import DomainError, ValidationFailed, field_errors_from_pydantic

router = APIRouter()
office_only = require_role(Role.provider_office)


@router.post("/requests", status_code=201, response_model=RequestOut)
def submit_request(
    request: Request,
    response: Response,
    # Raw dict so shape errors (e.g. units="abc") are validated here and logged as attempts.
    # shortcut: a body that isn't a JSON object never reaches this handler; it gets the
    # global 422 and no attempt row.
    body: dict = Body(...),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    principal: Principal = Depends(office_only),
    db: Session = Depends(get_db),
    attempt_db: Session = Depends(get_attempt_session),
    now: datetime = Depends(get_now),
) -> RequestOut:
    http_request_id = request.state.request_id
    try:
        payload = _parse(body)
        auth_request, created = submission.submit(
            db, principal, payload, idempotency_key, http_request_id, now
        )
    except DomainError as exc:
        db.rollback()  # nothing from a rejected submission is kept, so its key stays free
        submission.record_attempt(attempt_db, principal, http_request_id, body, exc.errors, now)
        attempt_db.commit()
        raise

    db.commit()
    # After the main commit, so the attempt can point at a request that really exists.
    submission.record_attempt(
        attempt_db, principal, http_request_id, body, [], now, auth_request.id
    )
    attempt_db.commit()

    if not created:
        response.status_code = 200  # idempotent replay
    return RequestOut.model_validate(auth_request, from_attributes=True)


def _parse(body: dict) -> SubmissionIn:
    try:
        return SubmissionIn.model_validate(body)
    except ValidationError as exc:
        raise ValidationFailed(
            "VALIDATION_FAILED",
            "Request validation failed",
            field_errors_from_pydantic(exc.errors()),
        ) from None
