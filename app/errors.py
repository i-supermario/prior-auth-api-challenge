from dataclasses import dataclass


@dataclass(frozen=True)
class FieldError:
    """One problem with one input field, e.g. ("procedures[0].units", "INVALID_UNITS", "...")."""

    field: str
    code: str
    message: str


def field_errors_from_pydantic(errors: list[dict]) -> list[FieldError]:
    """Pydantic errors as FieldErrors, with paths like `procedures[0].units`."""
    result = []
    for err in errors:
        loc = err["loc"][1:] if err["loc"][:1] == ("body",) else err["loc"]  # FastAPI adds "body"
        field = "".join(f"[{p}]" if isinstance(p, int) else f".{p}" for p in loc).lstrip(".")
        result.append(FieldError(field, "INVALID_FIELD", err["msg"]))
    return result


class DomainError(Exception):
    """An error that becomes a problem+json response. Each subclass sets the HTTP status and
    a default code; pass `code=` for a more specific one."""

    status: int = 500
    code: str = "INTERNAL_ERROR"

    def __init__(self, detail: str, errors: list[FieldError] | None = None, *, code: str = ""):
        super().__init__(detail)
        self.detail = detail
        self.errors = errors or []
        if code:
            self.code = code


class ValidationFailed(DomainError):
    status = 422
    code = "VALIDATION_FAILED"


class NotFound(DomainError):
    status = 404
    code = "NOT_FOUND"


class Forbidden(DomainError):
    status = 403
    code = "FORBIDDEN"


class Unauthenticated(DomainError):
    status = 401
    code = "UNAUTHENTICATED"


class Conflict(DomainError):
    status = 409
    code = "CONFLICT"
