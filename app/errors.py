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
    """Base class for errors that become application/problem+json responses.

    Each subclass has an HTTP status and a default code; pass `code=` for a more specific one.
    """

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
