import uuid
from typing import Annotated

from fastapi import Depends

from app.auth import CurrentUserDep
from app.db.models import AuditAction, AuditEvent, PhiAccessLog
from app.db.session import SessionDep
from app.request_context import RequestContextDep


class AuditService:
    """The audit trail and the HIPAA access log, written as the current user.

    Both write into the caller's transaction and never commit: an audit row is saved
    exactly when the change or read it describes is saved.
    """

    def __init__(self, db: SessionDep, current_user: CurrentUserDep, context: RequestContextDep):
        self.db = db
        self.current_user = current_user
        self.context = context

    def record_event(
        self, action: AuditAction, request_id: uuid.UUID | None, details: dict
    ) -> AuditEvent:
        """One audit_events row: who did what to which request. occurred_at is set by the DB."""
        event = AuditEvent(
            request_id=request_id,
            actor_user_id=self.current_user.user_id,
            actor_role=self.current_user.role.value,
            action=action,
            details=details,
        )
        self.db.add(event)
        self.db.flush()  # populates id/occurred_at and surfaces DB errors inside the transaction
        return event

    def log_phi_access(
        self, request_ids: list[uuid.UUID], attempt_ids: list[int] | None = None
    ) -> None:
        """One phi_access_log row for an HTTP call that returned PHI."""
        self.db.add(
            PhiAccessLog(
                actor_user_id=self.current_user.user_id,
                actor_role=self.current_user.role.value,
                route=self.context.route,
                http_request_id=self.context.http_request_id,
                request_ids=request_ids,
                attempt_ids=attempt_ids or [],
            )
        )
        self.db.flush()


AuditServiceDep = Annotated[AuditService, Depends()]
