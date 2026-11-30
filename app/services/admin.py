import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends
from sqlalchemy import Row, func, select

from app.auth import CurrentUserDep
from app.db.models import (
    AuditAction,
    AuditEvent,
    PriorAuthRequest,
    RequestStatus,
    Reviewer,
    SubmissionAttempt,
)
from app.db.session import SessionDep
from app.errors import Conflict, Forbidden, NotFound, ValidationFailed
from app.rules.conflict_of_interest import conflict_of_interest_clause
from app.rules.reassignment import REASSIGNABLE, validate_reassignment
from app.rules.visibility import visible_requests_query
from app.services.audit import AuditServiceDep


class AdminService:
    """Operations work: reassignment, audit trail, support lookups and workload."""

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

    def reassign_request(
        self, request_id: uuid.UUID, reviewer_id: str, reason: str
    ) -> PriorAuthRequest:
        """Hand an open request to another reviewer, with a reason for the audit trail. Commits."""
        db = self.db
        # Lock first, so a concurrent claim or decision can't slip in between our checks and
        # the write. populate_existing: re-read the row under the lock even if the session
        # already holds it.
        found = db.scalar(
            select(PriorAuthRequest)
            .where(PriorAuthRequest.id == request_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if found is None:
            raise NotFound("Request not found.")
        if found.status not in REASSIGNABLE:
            raise Conflict("A decided request cannot be reassigned.", code="INVALID_STATE")
        errors = validate_reassignment(found, db.get(Reviewer, reviewer_id), reason)
        if errors:
            raise ValidationFailed("The reassignment has errors", errors)
        if self._has_conflict_of_interest(reviewer_id, found.member_id):
            raise Forbidden("That reviewer treats this patient.", code="REVIEWER_CONFLICT")

        previous = found.assigned_reviewer_id
        found.status = RequestStatus.in_review  # an unclaimed request goes straight into review
        found.assigned_reviewer_id = reviewer_id
        found.assigned_at = self.now
        db.flush()
        self.audit.record_event(
            AuditAction.reassigned,
            request_id,
            {"from": previous, "to": reviewer_id, "reason": reason},
        )
        db.commit()
        return found

    def list_audit_events(self, request_id: uuid.UUID) -> list[AuditEvent]:
        """Every state change of one request, oldest first. Logged as PHI access. Commits."""
        self._get_visible_request(request_id)  # 404 for an unknown request
        events = list(
            self.db.scalars(
                select(AuditEvent)
                .where(AuditEvent.request_id == request_id)
                .order_by(AuditEvent.occurred_at, AuditEvent.id)
            )
        )
        self.audit.log_phi_access([request_id])
        self.db.commit()
        return events

    def list_submission_attempts(
        self,
        *,
        http_request_id: str | None,
        practice_id: str | None,
        user_id: str | None,
        since: datetime | None,
        until: datetime | None,
        limit: int,
        offset: int,
    ) -> list[SubmissionAttempt]:
        """Attempts matching every given filter (both time bounds inclusive), newest first.

        Payloads are PHI, so the read is logged. Commits.
        """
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
        rows = list(self.db.scalars(query.limit(limit).offset(offset)))
        self.audit.log_phi_access(
            request_ids=[a.prior_auth_request_id for a in rows if a.prior_auth_request_id],
            attempt_ids=[a.id for a in rows],
        )
        self.db.commit()
        return rows

    def list_reviewer_workload(self) -> list[Row]:
        """Every reviewer with their count of in_review requests; the outer join keeps zeros.

        Rows have reviewer_id, name and open_requests. No PHI, so nothing is logged.
        """
        query = (
            select(
                Reviewer.id.label("reviewer_id"),
                Reviewer.name,
                func.count(PriorAuthRequest.id).label("open_requests"),
            )
            .outerjoin(
                PriorAuthRequest,
                (PriorAuthRequest.assigned_reviewer_id == Reviewer.id)
                & (PriorAuthRequest.status == RequestStatus.in_review),
            )
            .group_by(Reviewer.id)
            .order_by(Reviewer.name, Reviewer.id)
        )
        return list(self.db.execute(query))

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


AdminServiceDep = Annotated[AdminService, Depends()]
