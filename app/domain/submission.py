import hashlib
import uuid
from datetime import date, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.schemas.provider import ProcedureIn, SubmissionIn
from app.auth import Principal
from app.db.models import (
    AuthRequest,
    Coverage,
    MemberPracticeLink,
    Practice,
    RequestProcedure,
    SubmissionAttempt,
)
from app.domain import audit
from app.domain.codes import classify_procedure_code, is_valid_icd10, normalize_code
from app.errors import Conflict, FieldError, ValidationFailed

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
    """Returns every problem found, never just the first."""
    payload = normalize_submission(payload)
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
        nearest = min(coverages, key=lambda c: _days_outside(c, dos))
        if nearest.start_date > dos:
            hint = f"Coverage starts {nearest.start_date}."
        else:
            hint = f"Coverage ended {nearest.end_date}."
    return [
        FieldError(field="date_of_service", code="NO_ACTIVE_COVERAGE", message=f"{base} {hint}")
    ]


def _days_outside(coverage: Coverage, dos: date) -> int:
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


def submit(
    db: Session,
    principal: Principal,
    payload: SubmissionIn,
    idempotency_key: str | None,
    http_request_id: str,
    now: datetime,
) -> tuple[AuthRequest, bool]:
    """Create a request, or return the earlier one for a replayed idempotency key.

    Returns (request, created). Adds and flushes; the caller commits.
    """
    payload = normalize_submission(payload)
    body_hash = hashlib.sha256(payload.model_dump_json().encode()).hexdigest()

    # Checked before validation: a replay must succeed even if the rules would now fail
    # (e.g. the date of service has since passed).
    if idempotency_key is not None:
        existing = find_by_idempotency_key(db, principal.practice_id, idempotency_key)
        if existing is not None:
            return _replay(existing, body_hash), False

    practice = db.get(Practice, principal.practice_id)
    errors = validate_submission(db, practice, payload, local_today(practice.timezone, now))
    if errors:
        raise ValidationFailed("VALIDATION_FAILED", "The submission has errors", errors)

    auth_request = AuthRequest(
        id=uuid.uuid4(),
        member_id=payload.member_id,
        practice_id=practice.id,
        submitted_by_user_id=principal.user_id,
        diagnosis_code=payload.diagnosis_code,
        date_of_service=payload.date_of_service,
        clinical_note=payload.clinical_note,
        status="submitted",
        submitted_at=now,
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
            db.add(auth_request)
            db.flush()
    except IntegrityError as exc:
        if _violated_constraint(exc) != "uq_practice_idempotency_key":
            raise
        existing = find_by_idempotency_key(db, principal.practice_id, idempotency_key)
        return _replay(existing, body_hash), False

    audit.record(
        db,
        principal,
        "submitted",
        auth_request.id,
        {
            # Codes and units only: the clinical note stays out of the audit trail.
            "procedures": [{"code": p.code, "units": p.units} for p in payload.procedures],
            "date_of_service": payload.date_of_service.isoformat(),
            "diagnosis_code": payload.diagnosis_code,
            "http_request_id": http_request_id,
        },
    )
    return auth_request, True


def find_by_idempotency_key(db: Session, practice_id: str, key: str) -> AuthRequest | None:
    return db.scalar(
        select(AuthRequest).where(
            AuthRequest.practice_id == practice_id, AuthRequest.idempotency_key == key
        )
    )


def _replay(existing: AuthRequest, body_hash: str) -> AuthRequest:
    if existing.idempotency_body_hash != body_hash:
        raise Conflict(
            "IDEMPOTENCY_KEY_REUSED",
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
        )
    return existing


def _violated_constraint(exc: IntegrityError) -> str | None:
    diag = getattr(exc.orig, "diag", None)
    return getattr(diag, "constraint_name", None)


def record_attempt(
    db: Session,
    principal: Principal,
    http_request_id: str,
    payload: dict,
    errors: list[FieldError],
    now: datetime,
    auth_request_id: uuid.UUID | None = None,
) -> SubmissionAttempt:
    """Add a submission_attempts row. Accepted iff it is linked to a request. Never commits."""
    attempt = SubmissionAttempt(
        http_request_id=http_request_id,
        practice_id=principal.practice_id,
        user_id=principal.user_id,
        received_at=now,
        outcome="accepted" if auth_request_id is not None else "rejected",
        errors=strip_nul([e.model_dump() for e in errors]),
        payload=strip_nul(payload),
        auth_request_id=auth_request_id,
    )
    db.add(attempt)
    db.flush()
    return attempt


# Postgres text and jsonb cannot hold the NUL character, so it is rejected on input and
# removed from what we store about a rejected attempt.
def nul_errors(value, field: str = "") -> list[FieldError]:
    """An INVALID_FIELD error for every string (key or value) containing NUL, anywhere in the body."""
    if isinstance(value, str):
        if "\x00" not in value:
            return []
        message = "Must not contain the NUL character."
        return [FieldError(field=field, code="INVALID_FIELD", message=message)]
    if isinstance(value, list):
        return [e for i, item in enumerate(value) for e in nul_errors(item, f"{field}[{i}]")]
    if isinstance(value, dict):
        errors = []
        for key, item in value.items():
            path = f"{field}.{key}" if field else key
            errors += nul_errors(key, path) + nul_errors(item, path)
        return errors
    return []


def strip_nul(value):
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, list):
        return [strip_nul(item) for item in value]
    if isinstance(value, dict):
        return {strip_nul(key): strip_nul(item) for key, item in value.items()}
    return value
