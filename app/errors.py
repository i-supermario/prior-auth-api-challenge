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
