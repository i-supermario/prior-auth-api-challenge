import hashlib
import uuid
from datetime import date, datetime
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import Depends
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth import CurrentUserDep
from app.clock import NowDep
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
from app.schemas.office import ProcedureIn, SubmissionIn
from app.services.audit import AuditServiceDep
from app.services.medical_codes import classify_procedure_code, is_valid_icd10, normalize_code

MAX_NOTE_CHARS = 10_000
MAX_UNITS_WITHOUT_CONFIRMATION = 30
MAX_UNITS = 999  # matches the units_in_range CHECK in the migration


def local_today(tz: str, now: datetime) -> date:
    return now.astimezone(ZoneInfo(tz)).date()


def add_one_year(d: date) -> date:
    try:
        return d.replace(year=d.year + 1)
    except ValueError:  # Feb 29 -> next year has no Feb 29
        return d.replace(year=d.year + 1, day=28)


def normalize_submission(payload: SubmissionIn) -> SubmissionIn:
    """Copy with codes trimmed and upper-cased; the caller's object is untouched."""
    return payload.model_copy(
        update={
            "diagnosis_code": normalize_code(payload.diagnosis_code),
            "procedures": [
                ProcedureIn(
                    code=normalize_code(p.code),
                    units=p.units,
                    units_confirmed=p.units_confirmed,
                )
                for p in payload.procedures
            ],
        }
    )


def validate_submission(
    db: Session, practice: Practice, payload: SubmissionIn, today: date
) -> list[FieldError]:
    """Returns every problem found, never just the first. Expects a normalized payload."""
    errors: list[FieldError] = []
    errors += _check_member_and_coverage(db, practice, payload)
    errors += _check_date(practice, payload.date_of_service, today)
    errors += _check_diagnosis(payload.diagnosis_code)
    errors += _check_procedures(payload.procedures)
    errors += _check_note(payload.clinical_note)
    return errors


def _check_member_and_coverage(
    db: Session, practice: Practice, payload: SubmissionIn
) -> list[FieldError]:
    member_id = payload.member_id
    dos = payload.date_of_service
    linked = db.get(MemberPracticeLink, (member_id, practice.id))
    if linked is None:
        # Same message whether the member is unknown or just not ours.
        return [
            FieldError(
                field="member_id",
                code="MEMBER_NOT_LINKED",
                message=(
                    f"Member {member_id} is not linked to your practice. "
                    "Ask our provider services team to add the link."
                ),
            )
        ]

    coverages = db.scalars(select(Coverage).where(Coverage.member_id == member_id)).all()
    if any(c.start_date <= dos and (c.end_date is None or c.end_date >= dos) for c in coverages):
        return []

    base = f"Member {member_id} has no active coverage on {dos}."
    if not coverages:
        hint = "No coverage on file."
    else:
        nearest = min(coverages, key=lambda c: days_outside_coverage(c, dos))
        if nearest.start_date > dos:
            hint = f"Coverage starts {nearest.start_date}."
        else:
            hint = f"Coverage ended {nearest.end_date}."
    return [
        FieldError(field="date_of_service", code="NO_ACTIVE_COVERAGE", message=f"{base} {hint}")
    ]


def days_outside_coverage(coverage: Coverage, dos: date) -> int:
    """How far dos is from the coverage window (only called when dos is outside it)."""
    if coverage.start_date > dos:
        return (coverage.start_date - dos).days
    return (dos - coverage.end_date).days


def _check_date(practice: Practice, dos: date, today: date) -> list[FieldError]:
    if dos < today:
        return [
            FieldError(
                field="date_of_service",
                code="DATE_IN_PAST",
                message=(
                    f"Date of service {dos} is before today ({today}, {practice.timezone}). "
                    "Past services go through retro review."
                ),
            )
        ]
    latest = add_one_year(today)
    if dos > latest:
        return [
            FieldError(
                field="date_of_service",
                code="DATE_TOO_FAR",
                message=(
                    f"Date of service {dos} is more than one year out. "
                    f"It must be on or before {latest}."
                ),
            )
        ]
    return []


def _check_diagnosis(code: str) -> list[FieldError]:
    if is_valid_icd10(code):
        return []
    return [
        FieldError(
            field="diagnosis_code",
            code="INVALID_DIAGNOSIS_CODE",
            message=f"'{code}' is not a valid ICD-10-CM code (e.g. J45.909).",
        )
    ]


def _check_procedures(procedures: list[ProcedureIn]) -> list[FieldError]:
    if not procedures:
        return [
            FieldError(
                field="procedures",
                code="NO_PROCEDURES",
                message="At least one procedure is required. Add a procedure line with a code and units.",
            )
        ]

    errors: list[FieldError] = []
    first_seen: dict[str, int] = {}
    for i, proc in enumerate(procedures):
        if classify_procedure_code(proc.code) is None:
            errors.append(
                FieldError(
                    field=f"procedures[{i}].code",
                    code="INVALID_PROCEDURE_CODE",
                    message=(
                        f"'{proc.code}' is not a valid CPT (5 digits, or 4 digits + F/T) "
                        "or HCPCS (letter + 4 digits) code."
                    ),
                )
            )
        elif proc.code in first_seen:
            errors.append(
                FieldError(
                    field=f"procedures[{i}].code",
                    code="DUPLICATE_PROCEDURE",
                    message=(
                        f"Code {proc.code} is already on procedures[{first_seen[proc.code]}]. "
                        "Combine into one line with total units."
                    ),
                )
            )
        else:
            first_seen[proc.code] = i

        # Unit rules apply to every line, even one with a bad code.
        if not 1 <= proc.units <= MAX_UNITS:
            errors.append(
                FieldError(
                    field=f"procedures[{i}].units",
                    code="INVALID_UNITS",
                    message=(
                        f"Units for {proc.code} must be between 1 and {MAX_UNITS} "
                        f"(got {proc.units})."
                    ),
                )
            )
        elif proc.units > MAX_UNITS_WITHOUT_CONFIRMATION and not proc.units_confirmed:
            errors.append(
                FieldError(
                    field=f"procedures[{i}].units",
                    code="UNITS_NEED_CONFIRMATION",
                    message=(
                        f"{proc.units} units for {proc.code} is unusually high. "
                        "If correct, resubmit with units_confirmed: true."
                    ),
                )
            )
    return errors


def _check_note(note: str | None) -> list[FieldError]:
    if note is None or len(note) <= MAX_NOTE_CHARS:
        return []
    return [
        FieldError(
            field="clinical_note",
            code="NOTE_TOO_LONG",
            message=(
                f"Clinical note is {len(note)} characters; the limit is {MAX_NOTE_CHARS}. "
                f"Shorten it by {len(note) - MAX_NOTE_CHARS} characters."
            ),
        )
    ]


def parse_submission(body: dict) -> SubmissionIn:
    """Shape and type checks on the raw body. All errors come back together."""
    try:
        return SubmissionIn.model_validate(body)
    except ValidationError as exc:
        errors = field_errors_from_pydantic(exc.errors())
        raise ValidationFailed("Request validation failed", errors) from None


def find_by_idempotency_key(db: Session, practice_id: str, key: str) -> PriorAuthRequest | None:
    return db.scalar(
        select(PriorAuthRequest).where(
            PriorAuthRequest.practice_id == practice_id, PriorAuthRequest.idempotency_key == key
        )
    )


def replay_or_reject(existing: PriorAuthRequest, body_hash: str) -> PriorAuthRequest:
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


def constraint_name(exc: IntegrityError) -> str | None:
    diag = getattr(exc.orig, "diag", None)
    return getattr(diag, "constraint_name", None)


class SubmissionService:
    """Submitting prior-auth requests on behalf of one office user."""

    def __init__(
        self,
        db: SessionDep,
        current_user: CurrentUserDep,
        now: NowDep,
        context: RequestContextDep,
        audit: AuditServiceDep,
    ):
        self.db = db
        self.current_user = current_user
        self.now = now
        self.context = context
        self.audit = audit

    def submit_request(
        self, body: dict, idempotency_key: str | None
    ) -> tuple[PriorAuthRequest, bool]:
        """Validate and store a submission, and record the attempt either way. Commits.

        Returns (request, created); created is False for an idempotent replay.
        """
        try:
            payload = parse_submission(body)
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
            existing = find_by_idempotency_key(db, user.practice_id, idempotency_key)
            if existing is not None:
                return replay_or_reject(existing, body_hash), False

        practice = db.get(Practice, user.practice_id)
        errors = validate_submission(
            db, practice, payload, local_today(practice.timezone, self.now)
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
            if constraint_name(exc) != "uq_practice_idempotency_key":
                raise
            existing = find_by_idempotency_key(db, user.practice_id, idempotency_key)
            return replay_or_reject(existing, body_hash), False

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
