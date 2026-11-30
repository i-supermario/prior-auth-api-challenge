from typing import Annotated

from fastapi import Depends
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.auth import CurrentUserDep
from app.clock import NowDep
from app.db.models import AuditAction, Notification
from app.db.session import SessionDep
from app.errors import NotFound
from app.request_context import RequestContextDep
from app.services import audit
from app.services.audit import log_phi_access


class NotificationService:
    """Decision notifications for one office user's practice."""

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

    def list_notifications(
        self, *, unacknowledged: bool, limit: int, offset: int
    ) -> list[Notification]:
        """The practice's notifications, oldest first, each with its request loaded.

        Request ids and statuses are PHI, so the read is logged. Commits.
        """
        query = (
            select(Notification)
            .options(selectinload(Notification.request))
            .where(Notification.practice_id == self.current_user.practice_id)
        )
        if unacknowledged:
            query = query.where(Notification.acknowledged_at.is_(None))
        rows = list(
            self.db.scalars(
                query.order_by(Notification.created_at, Notification.id).limit(limit).offset(offset)
            )
        )
        log_phi_access(self.db, self.current_user, self.context, [n.request_id for n in rows])
        self.db.commit()
        return rows

    def acknowledge_notification(self, notification_id: int) -> Notification:
        """Mark a notification read. Acknowledging twice keeps the first time. Commits."""
        # FOR UPDATE: two concurrent acks serialize, so only the first writes an audit row.
        notification = self.db.scalar(
            select(Notification)
            .options(selectinload(Notification.request))
            .where(
                Notification.id == notification_id,
                Notification.practice_id == self.current_user.practice_id,
            )
            .with_for_update()
        )
        if notification is None:
            raise NotFound("Notification not found.")
        if notification.acknowledged_at is None:
            notification.acknowledged_at = self.now
            audit.record_event(
                self.db,
                self.current_user,
                AuditAction.notification_acknowledged,
                notification.request_id,
                {"notification_id": notification.id},
            )
        self.db.commit()
        return notification


NotificationServiceDep = Annotated[NotificationService, Depends()]
