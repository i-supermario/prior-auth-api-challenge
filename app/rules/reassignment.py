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
        errors.append(
            FieldError(field="reason", code="REASON_REQUIRED", message="A reason is required.")
        )
    elif len(reason) > REASON_MAX:
        errors.append(
            FieldError(
                field="reason",
                code="REASON_TOO_LONG",
                message=f"Reason is limited to {REASON_MAX} characters.",
            )
        )
    if reviewer is None:
        errors.append(
            FieldError(field="reviewer_id", code="UNKNOWN_REVIEWER", message="No such reviewer.")
        )
    elif reviewer.id == found.assigned_reviewer_id:
        errors.append(
            FieldError(
                field="reviewer_id",
                code="ALREADY_ASSIGNED",
                message="Already assigned to this reviewer.",
            )
        )
    return errors
