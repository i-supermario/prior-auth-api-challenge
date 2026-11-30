"""Business rules for an admin reassigning a request."""

from sqlalchemy.orm import Session

from app.db.models import PriorAuthRequest, RequestStatus, Reviewer
from app.errors import FieldError

REASON_MAX = 1000


REASSIGNABLE = (RequestStatus.submitted, RequestStatus.in_review)


def validate_reassignment(
    db: Session, found: PriorAuthRequest, reviewer_id: str, reason: str
) -> list[FieldError]:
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
    if db.get(Reviewer, reviewer_id) is None:
        errors.append(
            FieldError(field="reviewer_id", code="UNKNOWN_REVIEWER", message="No such reviewer.")
        )
    elif reviewer_id == found.assigned_reviewer_id:
        errors.append(
            FieldError(
                field="reviewer_id",
                code="ALREADY_ASSIGNED",
                message="Already assigned to this reviewer.",
            )
        )
    return errors
