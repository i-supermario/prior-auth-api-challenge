import uuid

from sqlalchemy.orm import Session

from app.auth import CurrentUser
from app.db.models import AuditAction, AuditEvent, PhiAccessLog
from app.request_context import RequestContext


def record_event(
    db: Session,
    current_user: CurrentUser,
    action: AuditAction,
    request_id: uuid.UUID | None,
    details: dict,
) -> AuditEvent:
    """Add an audit event in the caller's transaction. Never commits; occurred_at is set by the DB."""
    event = AuditEvent(
        request_id=request_id,
        actor_user_id=current_user.user_id,
        actor_role=current_user.role.value,
        action=action,
        details=details,
    )
    db.add(event)
    db.flush()  # populates id/occurred_at and surfaces DB errors inside the caller's transaction
    return event


def log_phi_access(
    db: Session,
    current_user: CurrentUser,
    context: RequestContext,
    request_ids: list[uuid.UUID],
    attempt_ids: list[int] | None = None,
) -> None:
    """Add one phi_access_log row for an HTTP call that returned PHI. Never commits."""
    db.add(
        PhiAccessLog(
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
            route=context.route,
            http_request_id=context.http_request_id,
            request_ids=request_ids,
            attempt_ids=attempt_ids or [],
        )
    )
    db.flush()
