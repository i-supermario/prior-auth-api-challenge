import uuid
from datetime import datetime

from sqlalchemy import Exists, select, update
from sqlalchemy.orm import Session, selectinload

from app.api.schemas.reviewer import DecisionIn
from app.auth import Principal
from app.db.models import (
    AuthRequest,
    DenialReason,
    MemberPracticeLink,
    Notification,
    PracticeProvider,
    Reviewer,
)
from app.domain import audit
from app.domain.visibility import get_visible
from app.errors import Conflict, FieldError, Forbidden, NotFound, ValidationFailed

RATIONALE_MAX = 10_000


def _conflict_exists(reviewer_id: str, member_id) -> Exists:
    """Reviewer's provider works at a practice the member is linked to.

    `member_id` is a value (is_conflicted) or a column (list_queue). Both use this one
    expression, so they must agree. A reviewer with no provider_id never matches (NULL = x).
    """
    return (
        select(PracticeProvider)
        .join(Reviewer, Reviewer.provider_id == PracticeProvider.provider_id)
        .join(MemberPracticeLink, MemberPracticeLink.practice_id == PracticeProvider.practice_id)
        .where(Reviewer.id == reviewer_id, MemberPracticeLink.member_id == member_id)
        .exists()
    )


def is_conflicted(db: Session, reviewer_id: str, member_id: str) -> bool:
    return db.scalar(select(_conflict_exists(reviewer_id, member_id)))


def list_queue(db: Session, reviewer_id: str, limit: int, offset: int) -> list[AuthRequest]:
    """Unclaimed requests, oldest first, without the ones this reviewer is conflicted on."""
    query = (
        select(AuthRequest)
        .options(selectinload(AuthRequest.procedures))
        .where(
            AuthRequest.status == "submitted",
            ~_conflict_exists(reviewer_id, AuthRequest.member_id),
        )
        .order_by(AuthRequest.submitted_at, AuthRequest.id)
        .limit(limit)
        .offset(offset)
    )
    return list(db.scalars(query))


def claim(db: Session, principal: Principal, request_id: uuid.UUID, now: datetime) -> AuthRequest:
    # Any existing submitted request is claimable, not only visible ones: the queue is how
    # reviewers find them.
    found = db.get(AuthRequest, request_id)
    if found is None:
        raise NotFound("NOT_FOUND", "Request not found.")
    if is_conflicted(db, principal.reviewer_id, found.member_id):
        raise Forbidden("REVIEWER_CONFLICT", "You treat this patient and cannot review it.")

    # The WHERE on status makes the claim atomic: of two concurrent claims, the second
    # waits on the row lock, then matches zero rows.
    claimed = db.scalar(
        update(AuthRequest)
        .where(AuthRequest.id == request_id, AuthRequest.status == "submitted")
        .values(status="in_review", assigned_reviewer_id=principal.reviewer_id, assigned_at=now)
        .returning(AuthRequest.id)
    )
    if claimed is None:
        raise Conflict("ALREADY_CLAIMED", "This request has already been claimed.")

    audit.record(
        db, principal, "claimed", request_id, {"assigned_reviewer_id": principal.reviewer_id}
    )
    db.refresh(found)
    return found


def _decision_errors(db: Session, found: AuthRequest, body: DecisionIn) -> list[FieldError]:
    """Every problem with the decision body, in line order, then the missing procedures."""
    by_id = {p.id: p for p in found.procedures}
    known_reasons = set(db.scalars(select(DenialReason.code)))
    seen: set[int] = set()
    errors = []

    def error(field: str, code: str, message: str) -> None:
        errors.append(FieldError(field=field, code=code, message=message))

    for i, line in enumerate(body.decisions):
        at = f"decisions[{i}]"
        if line.procedure_id not in by_id:
            error(f"{at}.procedure_id", "UNKNOWN_PROCEDURE", "Not a procedure on this request.")
        elif line.procedure_id in seen:
            error(f"{at}.procedure_id", "DUPLICATE_DECISION", "Procedure decided more than once.")
        seen.add(line.procedure_id)

        reason = line.denial_reason_code
        if line.outcome == "denied" and reason is None:
            error(f"{at}.denial_reason_code", "DENIAL_REASON_REQUIRED", "A denial needs a reason.")
        elif line.outcome == "denied" and reason not in known_reasons:
            error(f"{at}.denial_reason_code", "UNKNOWN_DENIAL_REASON", "Unknown denial reason.")
        elif line.outcome == "approved" and reason is not None:
            error(
                f"{at}.denial_reason_code",
                "REASON_NOT_ALLOWED",
                "An approval has no denial reason.",
            )

        if line.rationale is not None and len(line.rationale) > RATIONALE_MAX:
            error(
                f"{at}.rationale",
                "RATIONALE_TOO_LONG",
                f"Rationale is limited to {RATIONALE_MAX} characters.",
            )

    missing = [p.code for p in found.procedures if p.id not in seen]
    if missing:
        error("decisions", "DECISION_INCOMPLETE", f"No decision for: {', '.join(missing)}.")
    return errors


def _final_status(outcomes: set[str]) -> str:
    if outcomes == {"approved"}:
        return "approved"
    if outcomes == {"denied"}:
        return "denied"
    return "partially_approved"


def decide(
    db: Session, principal: Principal, request_id: uuid.UUID, body: DecisionIn, now: datetime
) -> AuthRequest:
    found = get_visible(db, principal, request_id)
    if found.status != "in_review":
        raise Conflict("INVALID_STATE", "Only a request in review can be decided.")
    if found.assigned_reviewer_id != principal.reviewer_id:
        raise Forbidden("NOT_ASSIGNEE", "Only the assigned reviewer can decide this request.")
    # Re-checked here, not only at claim: practice links can change after the claim.
    if is_conflicted(db, principal.reviewer_id, found.member_id):
        raise Forbidden("REVIEWER_CONFLICT", "You treat this patient and cannot review it.")
    errors = _decision_errors(db, found, body)
    if errors:
        raise ValidationFailed("VALIDATION_FAILED", "The decision has errors", errors)

    # Lock the row and re-read what was checked above: a concurrent decision or reassignment
    # waits here, then is seen. `found` may be stale, so the checks use the locked values.
    locked_status, locked_reviewer_id = db.execute(
        select(AuthRequest.status, AuthRequest.assigned_reviewer_id)
        .where(AuthRequest.id == request_id)
        .with_for_update()
    ).one()
    if locked_status != "in_review":
        raise Conflict("INVALID_STATE", "Only a request in review can be decided.")
    if locked_reviewer_id != principal.reviewer_id:
        raise Forbidden("NOT_ASSIGNEE", "Only the assigned reviewer can decide this request.")

    by_id = {p.id: p for p in found.procedures}
    for line in body.decisions:
        procedure = by_id[line.procedure_id]
        procedure.outcome = line.outcome
        procedure.denial_reason_code = line.denial_reason_code
        procedure.rationale = line.rationale
    # Flush procedures before touching the request: the DB trigger rejects procedure
    # changes once the request is decided, and the ORM would otherwise update the parent first.
    db.flush()

    found.status = _final_status({line.outcome for line in body.decisions})
    found.decided_at = now
    found.decided_by_reviewer_id = principal.reviewer_id
    db.flush()

    outcomes = [
        {
            "procedure_id": p.id,
            "code": p.code,
            "outcome": p.outcome,
            "denial_reason_code": p.denial_reason_code,
        }
        for p in found.procedures
    ]
    audit.record(db, principal, "decided", request_id, {"outcomes": outcomes})
    db.add(Notification(practice_id=found.practice_id, request_id=request_id, kind="decision"))
    db.flush()
    return found
