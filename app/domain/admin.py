import uuid
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth import Principal
from app.db.models import AuthRequest, Reviewer, SubmissionAttempt
from app.domain import audit
from app.domain.review import is_conflicted
from app.errors import Conflict, FieldError, Forbidden, NotFound, ValidationFailed

REASON_MAX = 1000
REASSIGNABLE = ("submitted", "in_review")


def _reassign_errors(
    db: Session, found: AuthRequest, reviewer_id: str, reason: str
) -> list[FieldError]:
    errors = []

    def error(field: str, code: str, message: str) -> None:
        errors.append(FieldError(field=field, code=code, message=message))

    if not reason.strip():
        error("reason", "REASON_REQUIRED", "A reason is required.")
    elif len(reason) > REASON_MAX:
        error("reason", "REASON_TOO_LONG", f"Reason is limited to {REASON_MAX} characters.")
    if db.get(Reviewer, reviewer_id) is None:
        error("reviewer_id", "UNKNOWN_REVIEWER", "No such reviewer.")
    elif reviewer_id == found.assigned_reviewer_id:
        error("reviewer_id", "ALREADY_ASSIGNED", "Already assigned to this reviewer.")
    return errors


def reassign(
    db: Session,
    principal: Principal,
    request_id: uuid.UUID,
    reviewer_id: str,
    reason: str,
    now: datetime,
) -> AuthRequest:
    # Lock first, so a concurrent claim or decision can't slip in between our checks and the write.
    # populate_existing: re-read the row under the lock even if the session already holds it.
    found = db.scalar(
        select(AuthRequest)
        .where(AuthRequest.id == request_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if found is None:
        raise NotFound("NOT_FOUND", "Request not found.")
    if found.status not in REASSIGNABLE:
        raise Conflict("INVALID_STATE", "A decided request cannot be reassigned.")
    errors = _reassign_errors(db, found, reviewer_id, reason)
    if errors:
        raise ValidationFailed("VALIDATION_FAILED", "The reassignment has errors", errors)
    if is_conflicted(db, reviewer_id, found.member_id):
        raise Forbidden("REVIEWER_CONFLICT", "That reviewer treats this patient.")

    previous = found.assigned_reviewer_id
    found.status = "in_review"  # an unclaimed request goes straight into review
    found.assigned_reviewer_id = reviewer_id
    found.assigned_at = now
    db.flush()
    audit.record(
        db,
        principal,
        "reassigned",
        request_id,
        {"from": previous, "to": reviewer_id, "reason": reason},
    )
    return found


def workload(db: Session) -> list[tuple[Reviewer, int]]:
    """Every reviewer with their count of in_review requests; the outer join keeps zeros."""
    count = func.count(AuthRequest.id)
    query = (
        select(Reviewer, count)
        .outerjoin(
            AuthRequest,
            (AuthRequest.assigned_reviewer_id == Reviewer.id) & (AuthRequest.status == "in_review"),
        )
        .group_by(Reviewer.id)
        .order_by(Reviewer.name, Reviewer.id)
    )
    return [(reviewer, n) for reviewer, n in db.execute(query)]


def find_attempts(
    db: Session,
    http_request_id: str | None,
    practice_id: str | None,
    user_id: str | None,
    since: datetime | None,
    until: datetime | None,
    limit: int,
) -> list[SubmissionAttempt]:
    """Attempts matching every given filter (both time bounds inclusive), newest first."""
    query = select(SubmissionAttempt)
    if http_request_id is not None:
        query = query.where(SubmissionAttempt.http_request_id == http_request_id)
    if practice_id is not None:
        query = query.where(SubmissionAttempt.practice_id == practice_id)
    if user_id is not None:
        query = query.where(SubmissionAttempt.user_id == user_id)
    if since is not None:
        query = query.where(SubmissionAttempt.received_at >= since)
    if until is not None:
        query = query.where(SubmissionAttempt.received_at <= until)
    query = query.order_by(SubmissionAttempt.received_at.desc(), SubmissionAttempt.id.desc())
    return list(db.scalars(query.limit(limit)))
