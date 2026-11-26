from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import Principal
from app.db.models import AuthRequest, Notification
from app.domain import audit
from app.errors import NotFound


def list_notifications(
    db: Session, practice_id: str | None, unacknowledged: bool, limit: int
) -> list[tuple[Notification, str]]:
    """The practice's notifications with each request's current status, oldest first."""
    query = (
        select(Notification, AuthRequest.status)
        .join(AuthRequest, AuthRequest.id == Notification.request_id)
        .where(Notification.practice_id == practice_id)
    )
    if unacknowledged:
        query = query.where(Notification.acknowledged_at.is_(None))
    rows = db.execute(query.order_by(Notification.created_at, Notification.id).limit(limit))
    return [(n, status) for n, status in rows]


def acknowledge(
    db: Session, principal: Principal, notification_id: int, now: datetime
) -> tuple[Notification, str]:
    # FOR UPDATE: two concurrent acks serialize, so only the first writes an audit row.
    row = db.execute(
        select(Notification, AuthRequest.status)
        .join(AuthRequest, AuthRequest.id == Notification.request_id)
        .where(
            Notification.id == notification_id,
            Notification.practice_id == principal.practice_id,
        )
        .with_for_update(of=Notification)
    ).first()
    if row is None:
        raise NotFound("NOT_FOUND", "Notification not found.")
    notification, status = row
    if notification.acknowledged_at is None:
        notification.acknowledged_at = now
        audit.record(
            db,
            principal,
            "notification_acknowledged",
            notification.request_id,
            {"notification_id": notification.id},
        )
    return notification, status
