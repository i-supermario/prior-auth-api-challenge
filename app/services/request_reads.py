import uuid
from typing import Annotated

from fastapi import Depends

from app.auth import CurrentUserDep
from app.db.models import PriorAuthRequest, RequestStatus
from app.db.session import SessionDep
from app.request_context import RequestContextDep
from app.services.audit import log_phi_access
from app.services.visibility import get_visible_request, visible_requests_query


class RequestReadService:
    """Reading prior-auth requests as one user. Every read is logged as PHI access."""

    def __init__(self, db: SessionDep, current_user: CurrentUserDep, context: RequestContextDep):
        self.db = db
        self.current_user = current_user
        self.context = context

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
        log_phi_access(self.db, self.current_user, self.context, [r.id for r in rows])
        self.db.commit()
        return rows

    def get_request(self, request_id: uuid.UUID) -> PriorAuthRequest:
        """One visible request, or NotFound. Commits the PHI log row."""
        found = get_visible_request(self.db, self.current_user, request_id)
        log_phi_access(self.db, self.current_user, self.context, [found.id])
        self.db.commit()
        return found


RequestReadServiceDep = Annotated[RequestReadService, Depends()]
