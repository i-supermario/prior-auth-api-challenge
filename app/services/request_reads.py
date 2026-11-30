import uuid
from typing import Annotated

from fastapi import Depends

from app.auth import CurrentUserDep
from app.db.models import PriorAuthRequest, RequestStatus
from app.db.session import SessionDep
from app.errors import NotFound
from app.rules.visibility import visible_requests_query
from app.services.audit import AuditServiceDep


class RequestReadService:
    """Reading prior-auth requests as one user. Every read is logged as PHI access."""

    def __init__(self, db: SessionDep, current_user: CurrentUserDep, audit: AuditServiceDep):
        self.db = db
        self.current_user = current_user
        self.audit = audit

    def list_requests(
        self,
        *,
        limit: int,
        offset: int,
        status: RequestStatus | None = None,
        practice_id: str | None = None,
        reviewer_id: str | None = None,
        member_id: str | None = None,
    ) -> list[PriorAuthRequest]:
        """Requests this user may see that match every given filter, newest first.

        Filters only narrow what visibility already allows. Commits the PHI log row.
        """
        query = visible_requests_query(self.current_user)
        if status is not None:
            query = query.where(PriorAuthRequest.status == status)
        if practice_id is not None:
            query = query.where(PriorAuthRequest.practice_id == practice_id)
        if reviewer_id is not None:
            query = query.where(PriorAuthRequest.assigned_reviewer_id == reviewer_id)
        if member_id is not None:
            query = query.where(PriorAuthRequest.member_id == member_id)
        rows = list(
            self.db.scalars(
                query.order_by(PriorAuthRequest.submitted_at.desc(), PriorAuthRequest.id)
                .limit(limit)
                .offset(offset)
            )
        )
        self.audit.log_phi_access([r.id for r in rows])
        self.db.commit()
        return rows

    def get_request(self, request_id: uuid.UUID) -> PriorAuthRequest:
        """One visible request, or NotFound. Commits the PHI log row."""
        found = self.db.scalars(
            visible_requests_query(self.current_user).where(PriorAuthRequest.id == request_id)
        ).first()
        if found is None:  # missing and invisible look identical: no existence leak
            raise NotFound("Request not found.")
        self.audit.log_phi_access([found.id])
        self.db.commit()
        return found


RequestReadServiceDep = Annotated[RequestReadService, Depends()]
