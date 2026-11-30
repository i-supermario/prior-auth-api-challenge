"""Business rules for a submission. Every check returns all its errors, never just the first."""

from datetime import date, datetime
from zoneinfo import ZoneInfo

from app.db.models import Coverage, Practice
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
    """A copy with every code trimmed and upper-cased."""
    procedures = [p.model_copy(update={"code": normalize_code(p.code)}) for p in payload.procedures]
    return payload.model_copy(
        update={"diagnosis_code": normalize_code(payload.diagnosis_code), "procedures": procedures}
    )


def validate_submission(
    practice: Practice,
    payload: SubmissionIn,
    today: date,
    *,
    is_linked: bool,
    coverages: list[Coverage],
) -> list[FieldError]:
    """Every problem with a normalized payload. `coverages`: all of the member's periods."""
    return [
        *_check_member_and_coverage(payload, is_linked, coverages),
        *_check_date(practice, payload.date_of_service, today),
        *_check_diagnosis(payload.diagnosis_code),
        *_check_procedures(payload.procedures),
        *_check_note(payload.clinical_note),
    ]


def _check_member_and_coverage(
    payload: SubmissionIn, is_linked: bool, coverages: list[Coverage]
) -> list[FieldError]:
    member_id, dos = payload.member_id, payload.date_of_service
    if not is_linked:  # same message whether the member is unknown or just not ours
        return [
            FieldError(
                "member_id",
                "MEMBER_NOT_LINKED",
                f"Member {member_id} is not linked to your practice. "
                "Ask our provider services team to add the link.",
            )
        ]
    if any(c.start_date <= dos and (c.end_date is None or c.end_date >= dos) for c in coverages):
        return []

    if not coverages:
        hint = "No coverage on file."
    else:
        nearest = min(coverages, key=lambda c: days_outside_coverage(c, dos))
        if nearest.start_date > dos:
            hint = f"Coverage starts {nearest.start_date}."
        else:
            hint = f"Coverage ended {nearest.end_date}."
    message = f"Member {member_id} has no active coverage on {dos}. {hint}"
    return [FieldError("date_of_service", "NO_ACTIVE_COVERAGE", message)]


def days_outside_coverage(coverage: Coverage, dos: date) -> int:
    """How far dos is from the coverage window (only called when dos is outside it)."""
    if coverage.start_date > dos:
        return (coverage.start_date - dos).days
    return (dos - coverage.end_date).days


def _check_date(practice: Practice, dos: date, today: date) -> list[FieldError]:
    if dos < today:
        return [
            FieldError(
                "date_of_service",
                "DATE_IN_PAST",
                f"Date of service {dos} is before today ({today}, {practice.timezone}). "
                "Past services go through retro review.",
            )
        ]
    latest = add_one_year(today)
    if dos > latest:
        return [
            FieldError(
                "date_of_service",
                "DATE_TOO_FAR",
                f"Date of service {dos} is more than one year out. "
                f"It must be on or before {latest}.",
            )
        ]
    return []


def _check_diagnosis(code: str) -> list[FieldError]:
    if is_valid_icd10(code):
        return []
    message = f"'{code}' is not a valid ICD-10-CM code (e.g. J45.909)."
    return [FieldError("diagnosis_code", "INVALID_DIAGNOSIS_CODE", message)]


def _check_procedures(procedures: list[ProcedureIn]) -> list[FieldError]:
    if not procedures:
        message = "At least one procedure is required. Add a procedure line with a code and units."
        return [FieldError("procedures", "NO_PROCEDURES", message)]

    errors: list[FieldError] = []
    first_seen: dict[str, int] = {}
    for i, proc in enumerate(procedures):
        code_field, units_field = f"procedures[{i}].code", f"procedures[{i}].units"
        if classify_procedure_code(proc.code) is None:
            message = (
                f"'{proc.code}' is not a valid CPT (5 digits, or 4 digits + F/T) "
                "or HCPCS (letter + 4 digits) code."
            )
            errors.append(FieldError(code_field, "INVALID_PROCEDURE_CODE", message))
        elif proc.code in first_seen:
            message = (
                f"Code {proc.code} is already on procedures[{first_seen[proc.code]}]. "
                "Combine into one line with total units."
            )
            errors.append(FieldError(code_field, "DUPLICATE_PROCEDURE", message))
        else:
            first_seen[proc.code] = i

        # Unit rules apply to every line, even one with a bad code.
        if not 1 <= proc.units <= MAX_UNITS:
            message = f"Units for {proc.code} must be between 1 and {MAX_UNITS} (got {proc.units})."
            errors.append(FieldError(units_field, "INVALID_UNITS", message))
        elif proc.units > MAX_UNITS_WITHOUT_CONFIRMATION and not proc.units_confirmed:
            message = (
                f"{proc.units} units for {proc.code} is unusually high. "
                "If correct, resubmit with units_confirmed: true."
            )
            errors.append(FieldError(units_field, "UNITS_NEED_CONFIRMATION", message))
    return errors


def _check_note(note: str | None) -> list[FieldError]:
    if note is None or len(note) <= MAX_NOTE_CHARS:
        return []
    message = (
        f"Clinical note is {len(note)} characters; the limit is {MAX_NOTE_CHARS}. "
        f"Shorten it by {len(note) - MAX_NOTE_CHARS} characters."
    )
    return [FieldError("clinical_note", "NOTE_TOO_LONG", message)]
