import uuid
from datetime import datetime

from sqlalchemy import Exists, select, update
from sqlalchemy.orm import Session, selectinload

from app.api.schemas.reviewer import DecisionIn
from app.auth import CurrentUser
from app.db.models import (
    DenialReason,
    MemberPracticeLink,
    Notification,
    PriorAuthRequest,
    Reviewer,
)
from app.domain import audit
from app.domain.visibility import get_visible_request
from app.errors import Conflict, FieldError, Forbidden, NotFound, ValidationFailed

RATIONALE_MAX = 10_000


def _conflict_of_interest_clause(reviewer_id: str, member_id) -> Exists:
    """Reviewer's own practice is linked to the member.

    `member_id` is a value (has_conflict_of_interest) or a column (list_queue). Both use this one
    expression, so they must agree. A reviewer with no practice_id never matches (NULL = x).
    """
    return (
        select(MemberPracticeLink)
        .join(Reviewer, Reviewer.practice_id == MemberPracticeLink.practice_id)
        .where(Reviewer.id == reviewer_id, MemberPracticeLink.member_id == member_id)
        .exists()
    )


def has_conflict_of_interest(db: Session, reviewer_id: str, member_id: str) -> bool:
    return db.scalar(select(_conflict_of_interest_clause(reviewer_id, member_id)))


def list_queue(db: Session, reviewer_id: str, limit: int, offset: int) -> list[PriorAuthRequest]:
    """Unclaimed requests, oldest first, without the ones this reviewer is conflicted on."""
    query = (
        select(PriorAuthRequest)
        .options(selectinload(PriorAuthRequest.procedures))
        .where(
            PriorAuthRequest.status == "submitted",
            ~_conflict_of_interest_clause(reviewer_id, PriorAuthRequest.member_id),
        )
        .order_by(PriorAuthRequest.submitted_at, PriorAuthRequest.id)
        .limit(limit)
        .offset(offset)
    )
    return list(db.scalars(query))


def claim(
    db: Session, current_user: CurrentUser, request_id: uuid.UUID, now: datetime
) -> PriorAuthRequest:
    # Any existing submitted request is claimable, not only visible ones: the queue is how
    # reviewers find them.
    found = db.get(PriorAuthRequest, request_id)
    if found is None:
        raise NotFound("NOT_FOUND", "Request not found.")
    if has_conflict_of_interest(db, current_user.reviewer_id, found.member_id):
        raise Forbidden("REVIEWER_CONFLICT", "You treat this patient and cannot review it.")

    # The WHERE on status makes the claim atomic: of two concurrent claims, the second
    # waits on the row lock, then matches zero rows.
    claimed = db.scalar(
        update(PriorAuthRequest)
        .where(PriorAuthRequest.id == request_id, PriorAuthRequest.status == "submitted")
        .values(status="in_review", assigned_reviewer_id=current_user.reviewer_id, assigned_at=now)
        .returning(PriorAuthRequest.id)
    )
    if claimed is None:
        raise Conflict("ALREADY_CLAIMED", "This request has already been claimed.")

    audit.record_event(
        db, current_user, "claimed", request_id, {"assigned_reviewer_id": current_user.reviewer_id}
    )
    db.refresh(found)
    return found


def validate_decision(db: Session, found: PriorAuthRequest, body: DecisionIn) -> list[FieldError]:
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


def status_from_outcomes(outcomes: set[str]) -> str:
    if outcomes == {"approved"}:
        return "approved"
    if outcomes == {"denied"}:
        return "denied"
    return "partially_approved"


def decide(
    db: Session, current_user: CurrentUser, request_id: uuid.UUID, body: DecisionIn, now: datetime
) -> PriorAuthRequest:
    found = get_visible_request(db, current_user, request_id)
    if found.status != "in_review":
        raise Conflict("INVALID_STATE", "Only a request in review can be decided.")
    if found.assigned_reviewer_id != current_user.reviewer_id:
        raise Forbidden("NOT_ASSIGNEE", "Only the assigned reviewer can decide this request.")
    # Re-checked here, not only at claim: practice links can change after the claim.
    if has_conflict_of_interest(db, current_user.reviewer_id, found.member_id):
        raise Forbidden("REVIEWER_CONFLICT", "You treat this patient and cannot review it.")
    errors = validate_decision(db, found, body)
    if errors:
        raise ValidationFailed("VALIDATION_FAILED", "The decision has errors", errors)

    # Lock the row and re-read what was checked above: a concurrent decision or reassignment
    # waits here, then is seen. `found` may be stale, so the checks use the locked values.
    locked_status, locked_reviewer_id = db.execute(
        select(PriorAuthRequest.status, PriorAuthRequest.assigned_reviewer_id)
        .where(PriorAuthRequest.id == request_id)
        .with_for_update()
    ).one()
    if locked_status != "in_review":
        raise Conflict("INVALID_STATE", "Only a request in review can be decided.")
    if locked_reviewer_id != current_user.reviewer_id:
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

    found.status = status_from_outcomes({line.outcome for line in body.decisions})
    found.decided_at = now
    found.decided_by_reviewer_id = current_user.reviewer_id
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
    audit.record_event(db, current_user, "decided", request_id, {"outcomes": outcomes})
    db.add(Notification(practice_id=found.practice_id, request_id=request_id, kind="decision"))
    db.flush()
    return found
