import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends
from sqlalchemy import select, update
from sqlalchemy.orm import selectinload

from app.auth import CurrentUserDep
from app.db.models import (
    AuditAction,
    DenialReason,
    Notification,
    PriorAuthRequest,
    RequestStatus,
)
from app.db.session import SessionDep
from app.errors import Conflict, Forbidden, NotFound, ValidationFailed
from app.rules.conflict_of_interest import conflict_of_interest_clause
from app.rules.decision import status_from_outcomes, validate_decision
from app.rules.visibility import visible_requests_query
from app.schemas.reviewer import DecisionIn
from app.services.audit import AuditServiceDep


class ReviewService:
    """The reviewer workflow: queue, claim and decide, as one reviewer."""

    def __init__(
        self,
        db: SessionDep,
        current_user: CurrentUserDep,
        audit: AuditServiceDep,
    ):
        self.db = db
        self.current_user = current_user
        self.now = datetime.now(UTC)  # one moment for the whole request
        self.audit = audit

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
                    ~conflict_of_interest_clause(reviewer_id, PriorAuthRequest.member_id),
                )
                .order_by(PriorAuthRequest.submitted_at, PriorAuthRequest.id)
                .limit(limit)
                .offset(offset)
            )
        )
        self.audit.log_phi_access([r.id for r in rows])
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
        if self._has_conflict_of_interest(reviewer_id, found.member_id):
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

        self.audit.record_event(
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
        found = self._get_visible_request(request_id)
        self._check_can_decide(found.status, found.assigned_reviewer_id)
        # Re-checked here, not only at claim: practice links can change after the claim.
        if self._has_conflict_of_interest(reviewer_id, found.member_id):
            raise Forbidden(
                "You treat this patient and cannot review it.", code="REVIEWER_CONFLICT"
            )
        known_reasons = set(db.scalars(select(DenialReason.code)))
        errors = validate_decision(found, body, known_reasons)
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
        self.audit.record_event(AuditAction.decided, request_id, {"outcomes": outcomes})
        db.add(Notification(practice_id=found.practice_id, request_id=request_id, kind="decision"))
        db.commit()
        return found

    def _get_visible_request(self, request_id: uuid.UUID) -> PriorAuthRequest:
        """The request if this user may see it. Missing and invisible both give NotFound,
        so a request's existence never leaks."""
        found = self.db.scalars(
            visible_requests_query(self.current_user).where(PriorAuthRequest.id == request_id)
        ).first()
        if found is None:
            raise NotFound("Request not found.")
        return found

    def _has_conflict_of_interest(self, reviewer_id: str, member_id: str) -> bool:
        return self.db.scalar(select(conflict_of_interest_clause(reviewer_id, member_id)))

    def _check_can_decide(self, status: str, assigned_reviewer_id: str | None) -> None:
        if status != RequestStatus.in_review:
            raise Conflict("Only a request in review can be decided.", code="INVALID_STATE")
        if assigned_reviewer_id != self.current_user.reviewer_id:
            raise Forbidden(
                "Only the assigned reviewer can decide this request.", code="NOT_ASSIGNEE"
            )


ReviewServiceDep = Annotated[ReviewService, Depends()]
