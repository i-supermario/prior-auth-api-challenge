import hashlib
import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.auth import CurrentUserDep
from app.db.models import (
    AuditAction,
    Coverage,
    MemberPracticeLink,
    Practice,
    PriorAuthRequest,
    RequestProcedure,
    RequestStatus,
    SubmissionAttempt,
)
from app.db.session import SessionDep
from app.errors import (
    Conflict,
    DomainError,
    FieldError,
    ValidationFailed,
    field_errors_from_pydantic,
)
from app.request_context import RequestContextDep
from app.rules.medical_codes import classify_procedure_code
from app.rules.submission import local_today, normalize_submission, validate_submission
from app.schemas.office import SubmissionIn
from app.services.audit import AuditServiceDep


def _parse_submission(body: dict) -> SubmissionIn:
    """Shape and type checks on the raw body. All errors come back together."""
    try:
        return SubmissionIn.model_validate(body)
    except ValidationError as exc:
        errors = field_errors_from_pydantic(exc.errors())
        raise ValidationFailed("Request validation failed", errors) from None


def _replay_or_reject(existing: PriorAuthRequest, body_hash: str) -> PriorAuthRequest:
    """Same key and same body: return the original. Same key, different body: 409."""
    if existing.idempotency_body_hash != body_hash:
        raise Conflict(
            "This Idempotency-Key was already used with a different body",
            [
                FieldError(
                    field="Idempotency-Key",
                    code="IDEMPOTENCY_KEY_REUSED",
                    message=(
                        f"Key already used for request {existing.id} with a different body. "
                        "Use a new key for a new submission."
                    ),
                )
            ],
            code="IDEMPOTENCY_KEY_REUSED",
        )
    return existing


def _constraint_name(exc: IntegrityError) -> str | None:
    diag = getattr(exc.orig, "diag", None)
    return getattr(diag, "constraint_name", None)  # psycopg's field name


class SubmissionService:
    """Submitting prior-auth requests on behalf of one office user."""

    def __init__(
        self,
        db: SessionDep,
        current_user: CurrentUserDep,
        context: RequestContextDep,
        audit: AuditServiceDep,
    ):
        self.db = db
        self.current_user = current_user
        self.now = datetime.now(UTC)  # one moment for the whole request
        self.context = context
        self.audit = audit

    def submit_request(
        self, body: dict, idempotency_key: str | None
    ) -> tuple[PriorAuthRequest, bool]:
        """Validate and store a submission, and record the attempt either way. Commits.

        Returns (request, created); created is False for an idempotent replay.
        """
        try:
            payload = _parse_submission(body)
            prior_auth_request, created = self.create_request(payload, idempotency_key)
        except DomainError as exc:
            self.db.rollback()  # nothing from a rejected submission is kept, so its key stays free
            self._record_attempt(body, exc.errors)
            self.db.commit()
            raise

        # Same transaction as the request: both are committed, or neither.
        self._record_attempt(body, [], prior_auth_request.id)
        self.db.commit()
        return prior_auth_request, created

    def create_request(
        self, payload: SubmissionIn, idempotency_key: str | None
    ) -> tuple[PriorAuthRequest, bool]:
        """Create a request, or return the earlier one for a replayed idempotency key.

        Adds and flushes; `submit` commits.
        """
        db, user = self.db, self.current_user
        payload = normalize_submission(payload)
        body_hash = hashlib.sha256(payload.model_dump_json().encode()).hexdigest()

        # Checked before validation: a replay must succeed even if the rules would now fail
        # (e.g. the date of service has since passed).
        if idempotency_key is not None:
            existing = self._find_by_idempotency_key(idempotency_key)
            if existing is not None:
                return _replay_or_reject(existing, body_hash), False

        practice = db.get(Practice, user.practice_id)
        is_linked = db.get(MemberPracticeLink, (payload.member_id, practice.id)) is not None
        coverages = list(
            db.scalars(select(Coverage).where(Coverage.member_id == payload.member_id))
        )
        errors = validate_submission(
            practice,
            payload,
            local_today(practice.timezone, self.now),
            is_linked=is_linked,
            coverages=coverages,
        )
        if errors:
            raise ValidationFailed("The submission has errors", errors)

        prior_auth_request = PriorAuthRequest(
            id=uuid.uuid4(),
            member_id=payload.member_id,
            practice_id=practice.id,
            submitted_by_user_id=user.user_id,
            diagnosis_code=payload.diagnosis_code,
            date_of_service=payload.date_of_service,
            clinical_note=payload.clinical_note,
            status=RequestStatus.submitted,
            submitted_at=self.now,
            idempotency_key=idempotency_key,
            idempotency_body_hash=body_hash if idempotency_key is not None else None,
            procedures=[
                RequestProcedure(
                    code=p.code,
                    code_system=classify_procedure_code(p.code),
                    units=p.units,
                    units_confirmed=p.units_confirmed,
                )
                for p in payload.procedures
            ],
        )
        try:
            # Savepoint: if another request with the same key committed between our lookup and
            # this insert, undo only the insert and replay the winner.
            with db.begin_nested():
                db.add(prior_auth_request)
                db.flush()
        except IntegrityError as exc:
            if _constraint_name(exc) != "uq_practice_idempotency_key":
                raise
            existing = self._find_by_idempotency_key(idempotency_key)
            return _replay_or_reject(existing, body_hash), False

        self.audit.record_event(
            AuditAction.submitted,
            prior_auth_request.id,
            {
                # Codes and units only: the clinical note stays out of the audit trail.
                "procedures": [{"code": p.code, "units": p.units} for p in payload.procedures],
                "date_of_service": payload.date_of_service.isoformat(),
                "diagnosis_code": payload.diagnosis_code,
                "http_request_id": self.context.http_request_id,
            },
        )
        return prior_auth_request, True

    def _find_by_idempotency_key(self, key: str) -> PriorAuthRequest | None:
        """This practice's request with that key; keys are unique per practice."""
        return self.db.scalar(
            select(PriorAuthRequest).where(
                PriorAuthRequest.practice_id == self.current_user.practice_id,
                PriorAuthRequest.idempotency_key == key,
            )
        )

    def _record_attempt(
        self, body: dict, errors: list[FieldError], prior_auth_request_id: uuid.UUID | None = None
    ) -> None:
        """Add a submission_attempts row. Accepted iff it is linked to a request."""
        self.db.add(
            SubmissionAttempt(
                http_request_id=self.context.http_request_id,
                practice_id=self.current_user.practice_id,
                user_id=self.current_user.user_id,
                received_at=self.now,
                outcome="accepted" if prior_auth_request_id is not None else "rejected",
                errors=[e.model_dump() for e in errors],
                payload=body,
                prior_auth_request_id=prior_auth_request_id,
            )
        )
        self.db.flush()


SubmissionServiceDep = Annotated[SubmissionService, Depends()]
