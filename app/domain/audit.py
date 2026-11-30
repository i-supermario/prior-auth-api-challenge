import uuid

from sqlalchemy.orm import Session

from app.auth import CurrentUser
from app.db.models import AuditEvent, PhiAccessLog

AUDIT_ACTIONS = frozenset(
    {"submitted", "claimed", "reassigned", "decided", "notification_acknowledged"}
)


def record_event(
    db: Session, current_user: CurrentUser, action: str, request_id: uuid.UUID | None, details: dict
) -> AuditEvent:
    """Add an audit event in the caller's transaction. Never commits; occurred_at is set by the DB."""
    if action not in AUDIT_ACTIONS:
        raise ValueError(f"Unknown audit action: {action!r}")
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
    route: str,
    http_request_id: str,
    request_ids: list[uuid.UUID] | None = None,
    attempt_ids: list[int] | None = None,
) -> None:
    """Add one phi_access_log row for an HTTP call that returned PHI. Never commits."""
    db.add(
        PhiAccessLog(
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
            route=route,
            http_request_id=http_request_id,
            request_ids=request_ids or [],
            attempt_ids=attempt_ids or [],
        )
    )
    db.flush()
