from datetime import UTC, date, datetime, timedelta

from app.api.schemas.provider import ProcedureIn, SubmissionIn
from app.db.models import Practice
from app.domain.codes import classify_procedure_code, is_valid_icd10
from app.domain.submission import (
    add_one_year,
    local_today,
    normalize_submission,
    validate_submission,
)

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
    return validate_submission(db, db.get(Practice, practice_id), p, TODAY)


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


def test_unlinked_member_skips_coverage_check(seeded):
    # mem_eve has no coverage at all and is not linked to prac_maine
    errors = run(seeded, payload(member_id="mem_eve"))
    assert codes_of(errors) == ["MEMBER_NOT_LINKED"]


def test_no_coverage(seeded):
    errors = run(seeded, payload(member_id="mem_eve"), "prac_denver")
    assert codes_of(errors) == ["NO_ACTIVE_COVERAGE"]
    assert "No coverage on file" in errors[0].message


def test_coverage_ended_message_names_end_date(seeded):
    p = payload(member_id="mem_bob", date_of_service=date(2027, 1, 5))
    errors = run(seeded, p, "prac_denver")
    assert codes_of(errors) == ["NO_ACTIVE_COVERAGE"]
    assert "Coverage ended 2026-12-25" in errors[0].message
    assert "2027-01-05" in errors[0].message


def test_coverage_not_started(seeded):
    p = payload(member_id="mem_carol", date_of_service=TODAY + timedelta(days=10))
    errors = run(seeded, p, "prac_hawaii")
    assert codes_of(errors) == ["NO_ACTIVE_COVERAGE"]
    assert "Coverage starts 2027-01-24" in errors[0].message


def test_coverage_on_its_last_day_is_active(seeded):
    p = payload(member_id="mem_bob", date_of_service=date(2026, 12, 25))
    assert run(seeded, p, "prac_denver") == []


def test_open_ended_coverage_active(seeded):
    p = payload(date_of_service=TODAY + timedelta(days=300))
    assert run(seeded, p) == []


def test_date_today_allowed(seeded):
    assert run(seeded, payload(date_of_service=TODAY)) == []


def test_date_in_past(seeded):
    errors = run(seeded, payload(date_of_service=date(2026, 11, 20)))
    assert codes_of(errors) == ["DATE_IN_PAST"]
    assert "retro review" in errors[0].message
    assert "2026-11-20" in errors[0].message
    assert "America/New_York" in errors[0].message


def test_date_exactly_one_year_ok(seeded):
    assert run(seeded, payload(date_of_service=date(2027, 11, 25))) == []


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


def test_cpt_category_ii_and_iii_and_hcpcs_valid(seeded):
    procs = [ProcedureIn(code=c, units=1) for c in ("0001F", "0042T", "G0283")]
    assert run(seeded, payload(procedures=procs)) == []


def test_lowercase_padded_codes_accepted(seeded):
    p = payload(diagnosis_code="j45.909", procedures=[ProcedureIn(code=" g0283 ", units=1)])
    assert run(seeded, p) == []


def test_normalize_submission_returns_cleaned_copy():
    original = payload(
        diagnosis_code=" j45.909 ", procedures=[ProcedureIn(code=" g0283 ", units=2)]
    )
    cleaned = normalize_submission(original)
    assert cleaned.diagnosis_code == "J45.909"
    assert cleaned.procedures[0].code == "G0283"
    assert cleaned.procedures[0].units == 2
    assert original.procedures[0].code == " g0283 "  # input untouched


def test_duplicate_procedure(seeded):
    procs = [ProcedureIn(code="97110", units=1), ProcedureIn(code="97110", units=2)]
    errors = run(seeded, payload(procedures=procs))
    assert codes_of(errors) == ["DUPLICATE_PROCEDURE"]
    assert errors[0].field == "procedures[1].code"
    assert "procedures[0]" in errors[0].message
    assert "total units" in errors[0].message


def test_duplicates_detected_after_normalizing(seeded):
    procs = [ProcedureIn(code="g0283", units=1), ProcedureIn(code=" G0283 ", units=1)]
    assert codes_of(run(seeded, payload(procedures=procs))) == ["DUPLICATE_PROCEDURE"]


def test_invalid_code_line_is_not_checked_for_duplicates(seeded):
    procs = [ProcedureIn(code="9921", units=1), ProcedureIn(code="9921", units=1)]
    assert codes_of(run(seeded, payload(procedures=procs))) == [
        "INVALID_PROCEDURE_CODE",
        "INVALID_PROCEDURE_CODE",
    ]


def test_zero_units(seeded):
    errors = run(seeded, payload(procedures=[ProcedureIn(code="97110", units=0)]))
    assert codes_of(errors) == ["INVALID_UNITS"]
    assert errors[0].field == "procedures[0].units"
    assert "97110" in errors[0].message and "0" in errors[0].message


def test_999_units_confirmed_ok(seeded):
    procs = [ProcedureIn(code="97110", units=999, units_confirmed=True)]
    assert run(seeded, payload(procedures=procs)) == []


def test_1000_units_invalid_even_when_confirmed(seeded):
    procs = [ProcedureIn(code="97110", units=1000, units_confirmed=True)]
    errors = run(seeded, payload(procedures=procs))
    assert codes_of(errors) == ["INVALID_UNITS"]
    assert errors[0].field == "procedures[0].units"
    assert "1000" in errors[0].message and "97110" in errors[0].message
    assert "between 1 and 999" in errors[0].message


def test_units_checked_even_when_code_invalid(seeded):
    errors = run(seeded, payload(procedures=[ProcedureIn(code="9921", units=0)]))
    assert codes_of(errors) == ["INVALID_PROCEDURE_CODE", "INVALID_UNITS"]


def test_31_units_need_confirmation(seeded):
    errors = run(seeded, payload(procedures=[ProcedureIn(code="97110", units=31)]))
    assert codes_of(errors) == ["UNITS_NEED_CONFIRMATION"]
    assert errors[0].field == "procedures[0].units"
    assert "units_confirmed: true" in errors[0].message
    assert "31 units for 97110" in errors[0].message


def test_31_units_confirmed_ok(seeded):
    procs = [ProcedureIn(code="97110", units=31, units_confirmed=True)]
    assert run(seeded, payload(procedures=procs)) == []


def test_30_units_ok(seeded):
    assert run(seeded, payload(procedures=[ProcedureIn(code="97110", units=30)])) == []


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


def test_note_at_limit_ok(seeded):
    assert run(seeded, payload(clinical_note="x" * 10_000)) == []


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


def test_code_formats_are_ascii_and_anchored():
    assert classify_procedure_code("97110") == "CPT"
    assert classify_procedure_code("\u0669\u0667\u0661\u0661\u0031") is None  # Arabic-Indic digits
    assert classify_procedure_code("G\u0660\u0662\u0668\u0663") is None
    assert classify_procedure_code("97110\n") is None
    assert classify_procedure_code("G0283\n") is None
    assert is_valid_icd10("J45.909\n") is False
    assert is_valid_icd10("J\u0664\u0665.909") is False
