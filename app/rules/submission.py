"""Business rules for a submission. Every rule returns all its errors, never just the first."""

from datetime import date, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Coverage, MemberPracticeLink, Practice
from app.errors import FieldError
from app.rules.medical_codes import classify_procedure_code, is_valid_icd10, normalize_code
from app.schemas.office import ProcedureIn, SubmissionIn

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
