"""A reviewer must never review a patient they treat. Builds the SQL condition; services
run it."""

from sqlalchemy import Exists, select

from app.db.models import MemberPracticeLink, Reviewer


def conflict_of_interest_clause(reviewer_id: str, member_id) -> Exists:
    """The reviewer's own practice is linked to the member. `member_id` is a value (one
    request) or a column (the queue), so both checks share one definition. A reviewer with no
    practice never matches (NULL = x)."""
    return (
        select(MemberPracticeLink)
        .join(Reviewer, Reviewer.practice_id == MemberPracticeLink.practice_id)
        .where(Reviewer.id == reviewer_id, MemberPracticeLink.member_id == member_id)
        .exists()
    )
