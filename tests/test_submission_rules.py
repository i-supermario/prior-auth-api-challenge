from datetime import UTC, date, datetime, timedelta

from sqlalchemy import select

from app.db.models import Coverage, MemberPracticeLink, Practice
from app.rules.submission import (
    add_one_year,
    local_today,
    normalize_submission,
    validate_submission,
)
from app.schemas.office import ProcedureIn, SubmissionIn

TODAY = date(2026, 11, 25)


def payload(**overrides) -> SubmissionIn:
    base = {
        "member_id": "mem_alice",
        "diagnosis_code": "J45.909",
        "date_of_service": TODAY + timedelta(days=15),  # 2026-12-10
        "procedures": [ProcedureIn(code="97110", units=4)],
    }
    return SubmissionIn(**{**base, **overrides})


def run(db, p: SubmissionIn, practice_id: str = "prac_maine"):
    p = normalize_submission(p)
    linked = db.get(MemberPracticeLink, (p.member_id, practice_id)) is not None
    coverages = list(db.scalars(select(Coverage).where(Coverage.member_id == p.member_id)))
    practice = db.get(Practice, practice_id)
    return validate_submission(practice, p, TODAY, is_linked=linked, coverages=coverages)


def codes_of(errors) -> list[str]:
    return [e.code for e in errors]


def test_valid_submission_has_no_errors(seeded):
    assert run(seeded, payload()) == []


def test_member_not_linked(seeded):
    errors = run(seeded, payload(member_id="mem_frank"))
    assert codes_of(errors) == ["MEMBER_NOT_LINKED"]
    assert errors[0].field == "member_id"
    assert "mem_frank" in errors[0].message
    assert "provider services" in errors[0].message


def test_unknown_member_looks_the_same_as_unlinked(seeded):
    errors = run(seeded, payload(member_id="mem_nobody"))
    assert codes_of(errors) == ["MEMBER_NOT_LINKED"]


def test_no_coverage(seeded):
    errors = run(seeded, payload(member_id="mem_eve"), "prac_denver")
    assert codes_of(errors) == ["NO_ACTIVE_COVERAGE"]
    assert "No coverage on file" in errors[0].message


def test_coverage_not_started(seeded):
    p = payload(member_id="mem_carol", date_of_service=TODAY + timedelta(days=10))
    errors = run(seeded, p, "prac_hawaii")
    assert codes_of(errors) == ["NO_ACTIVE_COVERAGE"]
    assert "Coverage starts 2027-01-24" in errors[0].message


def test_date_today_allowed(seeded):
    assert run(seeded, payload(date_of_service=TODAY)) == []


def test_date_in_past(seeded):
    errors = run(seeded, payload(date_of_service=date(2026, 11, 20)))
    assert codes_of(errors) == ["DATE_IN_PAST"]
    assert "retro review" in errors[0].message
    assert "2026-11-20" in errors[0].message
    assert "America/New_York" in errors[0].message


def test_date_beyond_one_year(seeded):
    errors = run(seeded, payload(date_of_service=date(2027, 11, 26)))
    assert codes_of(errors) == ["DATE_TOO_FAR"]
    assert "on or before 2027-11-25" in errors[0].message


def test_feb29_plus_one_year():
    assert add_one_year(date(2028, 2, 29)) == date(2029, 2, 28)
    assert add_one_year(date(2026, 11, 25)) == date(2027, 11, 25)


def test_local_today_hawaii_vs_maine():
    now = datetime(2026, 11, 26, 8, 0, tzinfo=UTC)
    assert local_today("America/New_York", now) == date(2026, 11, 26)
    assert local_today("Pacific/Honolulu", now) == date(2026, 11, 25)


def test_no_procedures(seeded):
    errors = run(seeded, payload(procedures=[]))
    assert codes_of(errors) == ["NO_PROCEDURES"]
    assert errors[0].field == "procedures"


def test_invalid_procedure_code(seeded):
    errors = run(seeded, payload(procedures=[ProcedureIn(code="9921", units=1)]))
    assert codes_of(errors) == ["INVALID_PROCEDURE_CODE"]
    assert errors[0].field == "procedures[0].code"
    assert "'9921'" in errors[0].message
    assert "CPT" in errors[0].message and "HCPCS" in errors[0].message


def test_duplicate_procedure(seeded):
    procs = [ProcedureIn(code="97110", units=1), ProcedureIn(code="97110", units=2)]
    errors = run(seeded, payload(procedures=procs))
    assert codes_of(errors) == ["DUPLICATE_PROCEDURE"]
    assert errors[0].field == "procedures[1].code"
    assert "procedures[0]" in errors[0].message
    assert "total units" in errors[0].message


def test_zero_units(seeded):
    errors = run(seeded, payload(procedures=[ProcedureIn(code="97110", units=0)]))
    assert codes_of(errors) == ["INVALID_UNITS"]
    assert errors[0].field == "procedures[0].units"
    assert "97110" in errors[0].message and "0" in errors[0].message


def test_31_units_need_confirmation(seeded):
    errors = run(seeded, payload(procedures=[ProcedureIn(code="97110", units=31)]))
    assert codes_of(errors) == ["UNITS_NEED_CONFIRMATION"]
    assert errors[0].field == "procedures[0].units"
    assert "units_confirmed: true" in errors[0].message
    assert "31 units for 97110" in errors[0].message


def test_31_units_confirmed_ok(seeded):
    procs = [ProcedureIn(code="97110", units=31, units_confirmed=True)]
    assert run(seeded, payload(procedures=procs)) == []


def test_invalid_icd10(seeded):
    errors = run(seeded, payload(diagnosis_code="J45.90912"))
    assert codes_of(errors) == ["INVALID_DIAGNOSIS_CODE"]
    assert errors[0].field == "diagnosis_code"
    assert "'J45.90912'" in errors[0].message


def test_note_too_long(seeded):
    errors = run(seeded, payload(clinical_note="x" * 10_001))
    assert codes_of(errors) == ["NOTE_TOO_LONG"]
    assert errors[0].field == "clinical_note"
    assert "10001" in errors[0].message and "10000" in errors[0].message


def test_all_errors_returned_together(seeded):
    p = payload(
        date_of_service=date(2026, 11, 20),
        diagnosis_code="J45.90912",
        procedures=[ProcedureIn(code="9921", units=1), ProcedureIn(code="97110", units=40)],
    )
    assert set(codes_of(run(seeded, p))) == {
        "DATE_IN_PAST",
        "INVALID_DIAGNOSIS_CODE",
        "INVALID_PROCEDURE_CODE",
        "UNITS_NEED_CONFIRMATION",
    }
