"""Business rules for a reviewer's decision."""

from app.db.models import Outcome, PriorAuthRequest, RequestStatus
from app.errors import FieldError
from app.schemas.reviewer import DecisionIn

RATIONALE_MAX = 10_000


def validate_decision(
    found: PriorAuthRequest, body: DecisionIn, known_reasons: set[str]
) -> list[FieldError]:
    """Every problem with the decision body, in line order, then the missing procedures."""
    procedure_ids = {p.id for p in found.procedures}
    seen: set[int] = set()
    errors: list[FieldError] = []

    for i, line in enumerate(body.decisions):
        id_field = f"decisions[{i}].procedure_id"
        reason_field = f"decisions[{i}].denial_reason_code"
        reason = line.denial_reason_code
        if line.procedure_id not in procedure_ids:
            errors.append(
                FieldError(id_field, "UNKNOWN_PROCEDURE", "Not a procedure on this request.")
            )
        elif line.procedure_id in seen:
            errors.append(
                FieldError(id_field, "DUPLICATE_DECISION", "Procedure decided more than once.")
            )
        seen.add(line.procedure_id)

        if line.outcome == Outcome.denied and reason is None:
            errors.append(
                FieldError(reason_field, "DENIAL_REASON_REQUIRED", "A denial needs a reason.")
            )
        elif line.outcome == Outcome.denied and reason not in known_reasons:
            errors.append(
                FieldError(reason_field, "UNKNOWN_DENIAL_REASON", "Unknown denial reason.")
            )
        elif line.outcome == Outcome.approved and reason is not None:
            errors.append(
                FieldError(reason_field, "REASON_NOT_ALLOWED", "An approval has no denial reason.")
            )

        if line.rationale is not None and len(line.rationale) > RATIONALE_MAX:
            message = f"Rationale is limited to {RATIONALE_MAX} characters."
            errors.append(FieldError(f"decisions[{i}].rationale", "RATIONALE_TOO_LONG", message))

    missing = [p.code for p in found.procedures if p.id not in seen]
    if missing:
        message = f"No decision for: {', '.join(missing)}."
        errors.append(FieldError("decisions", "DECISION_INCOMPLETE", message))
    return errors


def status_from_outcomes(outcomes: set[str]) -> RequestStatus:
    if outcomes == {Outcome.approved}:
        return RequestStatus.approved
    if outcomes == {Outcome.denied}:
        return RequestStatus.denied
    return RequestStatus.partially_approved
