"""A reviewer must never review a patient they treat."""

from sqlalchemy import Exists, select
from sqlalchemy.orm import Session

from app.db.models import MemberPracticeLink, Reviewer


def conflict_of_interest_clause(reviewer_id: str, member_id) -> Exists:
    """Reviewer's own practice is linked to the member.

    `member_id` is a value (has_conflict_of_interest) or a column (the queue). Both use this
    one expression, so they must agree. A reviewer with no practice_id never matches (NULL = x).
    """
    return (
        select(MemberPracticeLink)
        .join(Reviewer, Reviewer.practice_id == MemberPracticeLink.practice_id)
        .where(Reviewer.id == reviewer_id, MemberPracticeLink.member_id == member_id)
        .exists()
    )


def has_conflict_of_interest(db: Session, reviewer_id: str, member_id: str) -> bool:
    return db.scalar(select(conflict_of_interest_clause(reviewer_id, member_id)))
