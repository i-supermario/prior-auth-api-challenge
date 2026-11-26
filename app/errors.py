from pydantic import BaseModel


class FieldError(BaseModel):
    field: str
    code: str
    message: str


def field_errors_from_pydantic(errors: list[dict]) -> list[FieldError]:
    """Map Pydantic error dicts to our FieldError shape, e.g. `procedures[0].units`."""
    result = []
    for err in errors:
        loc = list(err["loc"])
        if loc and loc[0] == "body":  # FastAPI prefixes body fields with "body"
            loc = loc[1:]
        field = ""
        for part in loc:
            if isinstance(part, int):
                field += f"[{part}]"  # same style as the domain rules
            else:
                field += f".{part}" if field else str(part)
        result.append(FieldError(field=field, code="INVALID_FIELD", message=err["msg"]))
    return result


class DomainError(Exception):
    """Base class for errors that become application/problem+json responses."""

    status: int = 500

    def __init__(self, code: str, detail: str, errors: list[FieldError] | None = None):
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.errors = errors or []


class ValidationFailed(DomainError):
    status = 422


class NotFound(DomainError):
    status = 404


class Forbidden(DomainError):
    status = 403


class Unauthenticated(DomainError):
    status = 401


class Conflict(DomainError):
    status = 409


# Every code the API can return, with a one-line meaning. Source for the partner guide's
# table and the OpenAPI description; tests/test_openapi.py checks it against the code.
ERROR_CODES: dict[str, str] = {
    # Any endpoint
    "UNAUTHENTICATED": "Missing, malformed, invalid or expired bearer token.",
    "WRONG_ROLE": "Your role cannot use this endpoint.",
    "NOT_FOUND": "No such resource, or you are not allowed to see it.",
    "VALIDATION_FAILED": "The request has errors; see `errors[]` for every one.",
    "INVALID_FIELD": "A field has the wrong type or shape (for example `units` is not a number).",
    "BAD_REQUEST": "The request could not be understood.",
    "FORBIDDEN": "The request is not permitted.",
    "METHOD_NOT_ALLOWED": "That HTTP method is not supported on this path.",
    "CONFLICT": "The request conflicts with the current state.",
    "HTTP_ERROR": "Any other HTTP-level error.",
    "INTERNAL_ERROR": "Unexpected server error; quote `request_id` to support.",
    # Submitting
    "IDEMPOTENCY_KEY_REUSED": "This Idempotency-Key was already used with a different body.",
    "MEMBER_NOT_LINKED": "The member is not linked to your practice (or does not exist).",
    "NO_ACTIVE_COVERAGE": "The member has no active coverage on the date of service.",
    "DATE_IN_PAST": "Date of service is before today in your practice's time zone.",
    "DATE_TOO_FAR": "Date of service is more than one year out.",
    "NO_PROCEDURES": "At least one procedure is required.",
    "INVALID_PROCEDURE_CODE": "Procedure code is not a valid CPT or HCPCS format.",
    "DUPLICATE_PROCEDURE": "The same procedure code appears on more than one line.",
    "INVALID_UNITS": "Units must be between 1 and 999.",
    "UNITS_NEED_CONFIRMATION": "More than 30 units needs `units_confirmed: true`.",
    "INVALID_DIAGNOSIS_CODE": "Diagnosis code is not a valid ICD-10-CM format.",
    "NOTE_TOO_LONG": "Clinical note is longer than 10,000 characters.",
    # Reviewing and administration
    "ALREADY_CLAIMED": "Another reviewer already claimed this request.",
    "INVALID_STATE": "The request's status does not allow this action.",
    "NOT_ASSIGNEE": "Only the assigned reviewer can decide this request.",
    "REVIEWER_CONFLICT": "The reviewer treats this patient and cannot review the request.",
    "UNKNOWN_PROCEDURE": "The decision names a procedure that is not on the request.",
    "DUPLICATE_DECISION": "A procedure was decided more than once.",
    "DECISION_INCOMPLETE": "Every procedure needs a decision.",
    "DENIAL_REASON_REQUIRED": "A denial needs a denial reason code.",
    "UNKNOWN_DENIAL_REASON": "The denial reason code does not exist.",
    "REASON_NOT_ALLOWED": "An approval cannot carry a denial reason.",
    "RATIONALE_TOO_LONG": "Rationale is longer than 10,000 characters.",
    "REASON_REQUIRED": "A reassignment reason is required.",
    "REASON_TOO_LONG": "Reassignment reason is longer than 1000 characters.",
    "UNKNOWN_REVIEWER": "No such reviewer.",
    "ALREADY_ASSIGNED": "The request is already assigned to that reviewer.",
}
