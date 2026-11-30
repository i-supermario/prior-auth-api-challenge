"""Business rules for a reviewer's decision."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import DenialReason, Outcome, PriorAuthRequest, RequestStatus
from app.errors import FieldError
from app.schemas.reviewer import DecisionIn

RATIONALE_MAX = 10_000


def validate_decision(db: Session, found: PriorAuthRequest, body: DecisionIn) -> list[FieldError]:
    """Every problem with the decision body, in line order, then the missing procedures."""
    by_id = {p.id: p for p in found.procedures}
    known_reasons = set(db.scalars(select(DenialReason.code)))
    seen: set[int] = set()
    errors: list[FieldError] = []

    for i, line in enumerate(body.decisions):
        at = f"decisions[{i}]"
        if line.procedure_id not in by_id:
            errors.append(
                FieldError(
                    field=f"{at}.procedure_id",
                    code="UNKNOWN_PROCEDURE",
                    message="Not a procedure on this request.",
                )
            )
        elif line.procedure_id in seen:
            errors.append(
                FieldError(
                    field=f"{at}.procedure_id",
                    code="DUPLICATE_DECISION",
                    message="Procedure decided more than once.",
                )
            )
        seen.add(line.procedure_id)

        reason = line.denial_reason_code
        if line.outcome == Outcome.denied and reason is None:
            errors.append(
                FieldError(
                    field=f"{at}.denial_reason_code",
                    code="DENIAL_REASON_REQUIRED",
                    message="A denial needs a reason.",
                )
            )
        elif line.outcome == Outcome.denied and reason not in known_reasons:
            errors.append(
                FieldError(
                    field=f"{at}.denial_reason_code",
                    code="UNKNOWN_DENIAL_REASON",
                    message="Unknown denial reason.",
                )
            )
        elif line.outcome == Outcome.approved and reason is not None:
            errors.append(
                FieldError(
                    field=f"{at}.denial_reason_code",
                    code="REASON_NOT_ALLOWED",
                    message="An approval has no denial reason.",
                )
            )

        if line.rationale is not None and len(line.rationale) > RATIONALE_MAX:
            errors.append(
                FieldError(
                    field=f"{at}.rationale",
                    code="RATIONALE_TOO_LONG",
                    message=f"Rationale is limited to {RATIONALE_MAX} characters.",
                )
            )

    missing = [p.code for p in found.procedures if p.id not in seen]
    if missing:
        errors.append(
            FieldError(
                field="decisions",
                code="DECISION_INCOMPLETE",
                message=f"No decision for: {', '.join(missing)}.",
            )
        )
    return errors


def status_from_outcomes(outcomes: set[str]) -> RequestStatus:
    if outcomes == {Outcome.approved}:
        return RequestStatus.approved
    if outcomes == {Outcome.denied}:
        return RequestStatus.denied
    return RequestStatus.partially_approved
