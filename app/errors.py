from pydantic import BaseModel


class FieldError(BaseModel):
    field: str
    code: str
    message: str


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
