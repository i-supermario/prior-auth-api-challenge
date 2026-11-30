from sqlalchemy import select

from app.auth import CurrentUserDep
from app.clock import NowDep
from app.db.models import AuditAction, Notification, PriorAuthRequest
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
    ) -> list[tuple[Notification, str]]:
        """The practice's notifications with each request's current status, oldest first.

        Request ids and statuses are PHI, so the read is logged. Commits.
        """
        query = (
            select(Notification, PriorAuthRequest.status)
            .join(PriorAuthRequest, PriorAuthRequest.id == Notification.request_id)
            .where(Notification.practice_id == self.current_user.practice_id)
        )
        if unacknowledged:
            query = query.where(Notification.acknowledged_at.is_(None))
        rows = [
            (n, status)
            for n, status in self.db.execute(
                query.order_by(Notification.created_at, Notification.id).limit(limit).offset(offset)
            )
        ]
        log_phi_access(
            self.db,
            self.current_user,
            self.context.route,
            self.context.http_request_id,
            [n.request_id for n, _ in rows],
        )
        self.db.commit()
        return rows

    def acknowledge(self, notification_id: int) -> tuple[Notification, str]:
        """Mark a notification read. Acknowledging twice keeps the first time. Commits."""
        # FOR UPDATE: two concurrent acks serialize, so only the first writes an audit row.
        row = self.db.execute(
            select(Notification, PriorAuthRequest.status)
            .join(PriorAuthRequest, PriorAuthRequest.id == Notification.request_id)
            .where(
                Notification.id == notification_id,
                Notification.practice_id == self.current_user.practice_id,
            )
            .with_for_update(of=Notification)
        ).first()
        if row is None:
            raise NotFound("Notification not found.")
        notification, status = row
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
        return notification, status
