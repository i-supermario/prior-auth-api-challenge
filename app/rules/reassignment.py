"""Business rules for an admin reassigning a request."""

from app.db.models import PriorAuthRequest, RequestStatus, Reviewer
from app.errors import FieldError

REASON_MAX = 1000
REASSIGNABLE = (RequestStatus.submitted, RequestStatus.in_review)


def validate_reassignment(
    found: PriorAuthRequest, reviewer: Reviewer | None, reason: str
) -> list[FieldError]:
    """`reviewer` is the target reviewer, or None if no reviewer has that id."""
    errors: list[FieldError] = []
    if not reason.strip():
        errors.append(FieldError("reason", "REASON_REQUIRED", "A reason is required."))
    elif len(reason) > REASON_MAX:
        message = f"Reason is limited to {REASON_MAX} characters."
        errors.append(FieldError("reason", "REASON_TOO_LONG", message))
    if reviewer is None:
        errors.append(FieldError("reviewer_id", "UNKNOWN_REVIEWER", "No such reviewer."))
    elif reviewer.id == found.assigned_reviewer_id:
        message = "Already assigned to this reviewer."
        errors.append(FieldError("reviewer_id", "ALREADY_ASSIGNED", message))
    return errors
