import uuid
from datetime import datetime

from sqlalchemy import Exists, select, update
from sqlalchemy.orm import Session, selectinload

from app.auth import Principal
from app.db.models import AuthRequest, MemberPracticeLink, PracticeProvider, Reviewer
from app.domain import audit
from app.errors import Conflict, Forbidden, NotFound


def _conflict_exists(reviewer_id: str, member_id) -> Exists:
    """Reviewer's provider works at a practice the member is linked to.

    `member_id` is a value (is_conflicted) or a column (list_queue). Both use this one
    expression, so they must agree. A reviewer with no provider_id never matches (NULL = x).
    """
    return (
        select(PracticeProvider)
        .join(Reviewer, Reviewer.provider_id == PracticeProvider.provider_id)
        .join(MemberPracticeLink, MemberPracticeLink.practice_id == PracticeProvider.practice_id)
        .where(Reviewer.id == reviewer_id, MemberPracticeLink.member_id == member_id)
        .exists()
    )


def is_conflicted(db: Session, reviewer_id: str, member_id: str) -> bool:
    return db.scalar(select(_conflict_exists(reviewer_id, member_id)))


def list_queue(db: Session, reviewer_id: str, limit: int, offset: int) -> list[AuthRequest]:
    """Unclaimed requests, oldest first, without the ones this reviewer is conflicted on."""
    query = (
        select(AuthRequest)
        .options(selectinload(AuthRequest.procedures))
        .where(
            AuthRequest.status == "submitted",
            ~_conflict_exists(reviewer_id, AuthRequest.member_id),
        )
        .order_by(AuthRequest.submitted_at, AuthRequest.id)
        .limit(limit)
        .offset(offset)
    )
    return list(db.scalars(query))


def claim(db: Session, principal: Principal, request_id: uuid.UUID, now: datetime) -> AuthRequest:
    # Any existing submitted request is claimable, not only visible ones: the queue is how
    # reviewers find them.
    found = db.get(AuthRequest, request_id)
    if found is None:
        raise NotFound("NOT_FOUND", "Request not found.")
    if is_conflicted(db, principal.reviewer_id, found.member_id):
        raise Forbidden("REVIEWER_CONFLICT", "You treat this patient and cannot review it.")

    # The WHERE on status makes the claim atomic: of two concurrent claims, the second
    # waits on the row lock, then matches zero rows.
    claimed = db.scalar(
        update(AuthRequest)
        .where(AuthRequest.id == request_id, AuthRequest.status == "submitted")
        .values(status="in_review", assigned_reviewer_id=principal.reviewer_id, assigned_at=now)
        .returning(AuthRequest.id)
    )
    if claimed is None:
        raise Conflict("ALREADY_CLAIMED", "This request has already been claimed.")

    audit.record(
        db, principal, "claimed", request_id, {"assigned_reviewer_id": principal.reviewer_id}
    )
    db.refresh(found)
    return found
