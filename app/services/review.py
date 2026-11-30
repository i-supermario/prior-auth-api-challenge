import uuid
from typing import Annotated

from fastapi import Depends
from sqlalchemy import Exists, select, update
from sqlalchemy.orm import Session, selectinload

from app.auth import CurrentUserDep
from app.clock import NowDep
from app.db.models import (
    AuditAction,
    DenialReason,
    MemberPracticeLink,
    Notification,
    Outcome,
    PriorAuthRequest,
    RequestStatus,
    Reviewer,
)
from app.db.session import SessionDep
from app.errors import Conflict, FieldError, Forbidden, NotFound, ValidationFailed
from app.request_context import RequestContextDep
from app.schemas.reviewer import DecisionIn
from app.services import audit
from app.services.audit import log_phi_access
from app.services.visibility import get_visible_request

RATIONALE_MAX = 10_000


def _conflict_of_interest_clause(reviewer_id: str, member_id) -> Exists:
    """Reviewer's own practice is linked to the member.

    `member_id` is a value (has_conflict_of_interest) or a column (the queue). Both use this
    one expression, so they must agree. A reviewer with no practice_id never matches (NULL = x).
    """
    return (
        select(MemberPracticeLink)
        .join(Reviewer, Reviewer.practice_id == MemberPracticeLink.practice_id)
        .where(Reviewer.id == reviewer_id, MemberPracticeLink.member_id == member_id)
        .exists()
    )


def has_conflict_of_interest(db: Session, reviewer_id: str, member_id: str) -> bool:
    return db.scalar(select(_conflict_of_interest_clause(reviewer_id, member_id)))


def validate_decision(db: Session, found: PriorAuthRequest, body: DecisionIn) -> list[FieldError]:
    """Every problem with the decision body, in line order, then the missing procedures."""
    by_id = {p.id: p for p in found.procedures}
    known_reasons = set(db.scalars(select(DenialReason.code)))
    seen: set[int] = set()
    errors: list[FieldError] = []

    for i, line in enumerate(body.decisions):
        at = f"decisions[{i}]"
        if line.procedure_id not in by_id:
            errors.append(
                FieldError(
                    field=f"{at}.procedure_id",
                    code="UNKNOWN_PROCEDURE",
                    message="Not a procedure on this request.",
                )
            )
        elif line.procedure_id in seen:
            errors.append(
                FieldError(
                    field=f"{at}.procedure_id",
                    code="DUPLICATE_DECISION",
                    message="Procedure decided more than once.",
                )
            )
        seen.add(line.procedure_id)

        reason = line.denial_reason_code
        if line.outcome == Outcome.denied and reason is None:
            errors.append(
                FieldError(
                    field=f"{at}.denial_reason_code",
                    code="DENIAL_REASON_REQUIRED",
                    message="A denial needs a reason.",
                )
            )
        elif line.outcome == Outcome.denied and reason not in known_reasons:
            errors.append(
                FieldError(
                    field=f"{at}.denial_reason_code",
                    code="UNKNOWN_DENIAL_REASON",
                    message="Unknown denial reason.",
                )
            )
        elif line.outcome == Outcome.approved and reason is not None:
            errors.append(
                FieldError(
                    field=f"{at}.denial_reason_code",
                    code="REASON_NOT_ALLOWED",
                    message="An approval has no denial reason.",
                )
            )

        if line.rationale is not None and len(line.rationale) > RATIONALE_MAX:
            errors.append(
                FieldError(
                    field=f"{at}.rationale",
                    code="RATIONALE_TOO_LONG",
                    message=f"Rationale is limited to {RATIONALE_MAX} characters.",
                )
            )

    missing = [p.code for p in found.procedures if p.id not in seen]
    if missing:
        errors.append(
            FieldError(
                field="decisions",
                code="DECISION_INCOMPLETE",
                message=f"No decision for: {', '.join(missing)}.",
            )
        )
    return errors


def status_from_outcomes(outcomes: set[str]) -> RequestStatus:
    if outcomes == {Outcome.approved}:
        return RequestStatus.approved
    if outcomes == {Outcome.denied}:
        return RequestStatus.denied
    return RequestStatus.partially_approved


class ReviewService:
    """The reviewer workflow: queue, claim and decide, as one reviewer."""

    def __init__(
        self,
        db: SessionDep,
        current_user: CurrentUserDep,
        now: NowDep,
        context: RequestContextDep,
    ):
        self.db = db
        self.current_user = current_user
        self.now = now
        self.context = context

    def list_queue(self, *, limit: int, offset: int) -> list[PriorAuthRequest]:
        """Unclaimed requests, oldest first, without patients this reviewer treats.

        The read is logged as PHI access. Commits.
        """
        reviewer_id = self.current_user.reviewer_id
        rows = list(
            self.db.scalars(
                select(PriorAuthRequest)
                .options(selectinload(PriorAuthRequest.procedures))
                .where(
                    PriorAuthRequest.status == RequestStatus.submitted,
                    ~_conflict_of_interest_clause(reviewer_id, PriorAuthRequest.member_id),
                )
                .order_by(PriorAuthRequest.submitted_at, PriorAuthRequest.id)
                .limit(limit)
                .offset(offset)
            )
        )
        log_phi_access(self.db, self.current_user, self.context, [r.id for r in rows])
        self.db.commit()
        return rows

    def claim_request(self, request_id: uuid.UUID) -> PriorAuthRequest:
        """Assign a submitted request to this reviewer. Only one reviewer can win. Commits."""
        db, reviewer_id = self.db, self.current_user.reviewer_id
        # Any existing submitted request is claimable, not only visible ones: the queue is how
        # reviewers find them.
        found = db.get(PriorAuthRequest, request_id)
        if found is None:
            raise NotFound("Request not found.")
        if has_conflict_of_interest(db, reviewer_id, found.member_id):
            raise Forbidden(
                "You treat this patient and cannot review it.", code="REVIEWER_CONFLICT"
            )

        # The WHERE on status makes the claim atomic: of two concurrent claims, the second
        # waits on the row lock, then matches zero rows.
        claimed = db.scalar(
            update(PriorAuthRequest)
            .where(
                PriorAuthRequest.id == request_id,
                PriorAuthRequest.status == RequestStatus.submitted,
            )
            .values(
                status=RequestStatus.in_review,
                assigned_reviewer_id=reviewer_id,
                assigned_at=self.now,
            )
            .returning(PriorAuthRequest.id)
        )
        if claimed is None:
            raise Conflict("This request has already been claimed.", code="ALREADY_CLAIMED")

        audit.record_event(
            db,
            self.current_user,
            AuditAction.claimed,
            request_id,
            {"assigned_reviewer_id": reviewer_id},
        )
        db.refresh(found)
        db.commit()
        return found

    def decide_request(self, request_id: uuid.UUID, body: DecisionIn) -> PriorAuthRequest:
        """Record one outcome per procedure and finalise the request. Commits."""
        db, reviewer_id = self.db, self.current_user.reviewer_id
        found = get_visible_request(db, self.current_user, request_id)
        self._check_can_decide(found.status, found.assigned_reviewer_id)
        # Re-checked here, not only at claim: practice links can change after the claim.
        if has_conflict_of_interest(db, reviewer_id, found.member_id):
            raise Forbidden(
                "You treat this patient and cannot review it.", code="REVIEWER_CONFLICT"
            )
        errors = validate_decision(db, found, body)
        if errors:
            raise ValidationFailed("The decision has errors", errors)

        # Lock the row and re-read what was checked above: a concurrent decision or reassignment
        # waits here, then is seen. `found` may be stale, so the checks use the locked values.
        locked_status, locked_reviewer_id = db.execute(
            select(PriorAuthRequest.status, PriorAuthRequest.assigned_reviewer_id)
            .where(PriorAuthRequest.id == request_id)
            .with_for_update()
        ).one()
        self._check_can_decide(locked_status, locked_reviewer_id)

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
        found.decided_at = self.now
        found.decided_by_reviewer_id = reviewer_id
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
        audit.record_event(
            db, self.current_user, AuditAction.decided, request_id, {"outcomes": outcomes}
        )
        db.add(Notification(practice_id=found.practice_id, request_id=request_id, kind="decision"))
        db.commit()
        return found

    def _check_can_decide(self, status: str, assigned_reviewer_id: str | None) -> None:
        if status != RequestStatus.in_review:
            raise Conflict("Only a request in review can be decided.", code="INVALID_STATE")
        if assigned_reviewer_id != self.current_user.reviewer_id:
            raise Forbidden(
                "Only the assigned reviewer can decide this request.", code="NOT_ASSIGNEE"
            )


ReviewServiceDep = Annotated[ReviewService, Depends()]
