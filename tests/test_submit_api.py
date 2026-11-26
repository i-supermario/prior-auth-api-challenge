import uuid

from sqlalchemy import select

from app.api.schemas.provider import SubmissionIn
from app.auth import Principal, Role
from app.db.models import AuditEvent, AuthRequest, RequestProcedure, SubmissionAttempt
from app.domain import submission

URL = "/v1/provider/requests"

# Task 5 baseline: valid for prac_maine on 2026-11-25.
VALID_ALICE = {
    "member_id": "mem_alice",
    "diagnosis_code": "J45.909",
    "date_of_service": "2026-12-10",
    "procedures": [{"code": "97110", "units": 4}],
    "clinical_note": "Synthetic note: persistent wheeze.",
}


def body(**overrides) -> dict:
    return {**VALID_ALICE, **overrides}


def attempts(db) -> list[SubmissionAttempt]:
    return list(db.scalars(select(SubmissionAttempt).order_by(SubmissionAttempt.id)))


def audit_events(db) -> list[AuditEvent]:
    return list(db.scalars(select(AuditEvent).order_by(AuditEvent.id)))


def test_submit_creates_request(as_user, seeded, frozen_now):
    r = as_user("u_maine_1").post(URL, json=VALID_ALICE)
    assert r.status_code == 201 and r.json()["status"] == "submitted"
    out = r.json()
    assert out["member_id"] == "mem_alice" and out["practice_id"] == "prac_maine"
    assert out["submitted_at"].startswith("2026-11-25T18:00:00")
    assert out["procedures"][0]["code"] == "97110"
    assert out["procedures"][0]["code_system"] == "CPT"
    assert "rationale" not in out["procedures"][0]
    assert "assigned_reviewer_id" not in out and "decided_by_reviewer_id" not in out


def test_submit_stores_normalized_codes_and_code_system(as_user, seeded, frozen_now):
    r = as_user("u_maine_1").post(
        URL, json=body(diagnosis_code=" j45.909 ", procedures=[{"code": " j1234", "units": 1}])
    )
    assert r.status_code == 201
    stored = seeded.get(AuthRequest, uuid.UUID(r.json()["id"]))
    assert stored.diagnosis_code == "J45.909"
    assert stored.submitted_by_user_id == "u_maine_1"
    assert [(p.code, p.code_system) for p in stored.procedures] == [("J1234", "HCPCS")]


def test_submit_writes_audit_event(as_user, seeded, frozen_now):
    r = as_user("u_maine_1").post(URL, json=VALID_ALICE)
    events = audit_events(seeded)
    assert [e.action for e in events] == ["submitted"]
    assert events[0].actor_user_id == "u_maine_1"
    assert events[0].request_id == uuid.UUID(r.json()["id"])
    assert events[0].details["procedures"] == [{"code": "97110", "units": 4}]
    assert events[0].details["date_of_service"] == "2026-12-10"
    assert events[0].details["diagnosis_code"] == "J45.909"
    assert "clinical_note" not in events[0].details


def test_rejection_is_problem_json_with_all_errors(as_user, seeded, frozen_now):
    bad = body(
        diagnosis_code="NOPE",
        date_of_service="2026-11-20",
        procedures=[{"code": "97110", "units": 0}],
    )
    r = as_user("u_maine_1").post(URL, json=bad)
    assert r.status_code == 422
    assert r.headers["content-type"].startswith("application/problem+json")
    assert r.json()["type"] == "urn:priorauth:error:VALIDATION_FAILED"
    assert {e["code"] for e in r.json()["errors"]} == {
        "INVALID_DIAGNOSIS_CODE",
        "DATE_IN_PAST",
        "INVALID_UNITS",
    }
    assert seeded.scalars(select(AuthRequest)).all() == []
    assert audit_events(seeded) == []


def test_rejected_attempt_is_recorded(as_user, seeded, frozen_now):
    bad = body(diagnosis_code="NOPE")
    r = as_user("u_maine_1").post(URL, json=bad)
    [attempt] = attempts(seeded)
    assert attempt.outcome == "rejected"
    assert attempt.errors[0]["code"] == "INVALID_DIAGNOSIS_CODE"
    assert attempt.http_request_id == r.headers["X-Request-ID"]
    assert attempt.payload == bad
    assert attempt.practice_id == "prac_maine" and attempt.user_id == "u_maine_1"
    assert attempt.auth_request_id is None


def test_accepted_attempt_links_request(as_user, seeded, frozen_now):
    r = as_user("u_maine_1").post(URL, json=VALID_ALICE)
    [attempt] = attempts(seeded)
    assert attempt.outcome == "accepted"
    assert attempt.auth_request_id == uuid.UUID(r.json()["id"])
    assert attempt.errors == []
    assert attempt.payload == VALID_ALICE


def test_idempotent_replay_returns_same_request(as_user, seeded, frozen_now):
    office = as_user("u_maine_1")
    headers = {"Idempotency-Key": "key-1"}
    first = office.post(URL, json=VALID_ALICE, headers=headers)
    second = office.post(URL, json=VALID_ALICE, headers=headers)
    assert first.status_code == 201
    assert second.status_code == 200 and second.json()["id"] == first.json()["id"]
    assert len(seeded.scalars(select(AuthRequest)).all()) == 1
    assert len(audit_events(seeded)) == 1
    assert [(a.outcome, str(a.auth_request_id)) for a in attempts(seeded)] == [
        ("accepted", first.json()["id"]),
        ("accepted", first.json()["id"]),
    ]


def test_replay_matches_on_normalized_body(as_user, seeded, frozen_now):
    office = as_user("u_maine_1")
    headers = {"Idempotency-Key": "key-1"}
    first = office.post(URL, json=VALID_ALICE, headers=headers)
    second = office.post(URL, json=body(diagnosis_code="j45.909"), headers=headers)
    assert second.status_code == 200 and second.json()["id"] == first.json()["id"]


def test_idempotency_key_reuse_with_different_body_409(as_user, seeded, frozen_now):
    office = as_user("u_maine_1")
    headers = {"Idempotency-Key": "key-1"}
    office.post(URL, json=VALID_ALICE, headers=headers)
    r = office.post(URL, json=body(date_of_service="2026-12-11"), headers=headers)
    assert r.status_code == 409
    assert r.headers["content-type"].startswith("application/problem+json")
    assert r.json()["type"] == "urn:priorauth:error:IDEMPOTENCY_KEY_REUSED"
    assert len(seeded.scalars(select(AuthRequest)).all()) == 1
    assert attempts(seeded)[-1].outcome == "rejected"
    assert attempts(seeded)[-1].errors[0]["code"] == "IDEMPOTENCY_KEY_REUSED"


def test_same_key_in_another_practice_is_independent(as_user, seeded, frozen_now):
    headers = {"Idempotency-Key": "key-1"}
    as_user("u_maine_1").post(URL, json=VALID_ALICE, headers=headers)
    other = body(member_id="mem_bob")  # mem_bob is linked to prac_denver
    r = as_user("u_denver_1").post(URL, json=other, headers=headers)
    assert r.status_code == 201


def test_rejected_submission_does_not_reserve_key(as_user, seeded, frozen_now):
    office = as_user("u_maine_1")
    headers = {"Idempotency-Key": "key-1"}
    assert office.post(URL, json=body(diagnosis_code="NOPE"), headers=headers).status_code == 422
    assert office.post(URL, json=VALID_ALICE, headers=headers).status_code == 201


def test_non_office_role_403(as_user, seeded, frozen_now):
    r = as_user("u_alice").post(URL, json=VALID_ALICE)
    assert r.status_code == 403
    assert attempts(seeded) == []


def test_malformed_json_422_problem(as_user, seeded, frozen_now):
    bad = body(procedures=[{"code": "97110", "units": "abc"}])
    r = as_user("u_maine_1").post(URL, json=bad)
    assert r.status_code == 422
    assert r.headers["content-type"].startswith("application/problem+json")
    [error] = r.json()["errors"]
    assert error["field"] == "procedures[0].units" and error["code"] == "INVALID_FIELD"
    [attempt] = attempts(seeded)
    assert attempt.outcome == "rejected" and attempt.payload == bad
    assert attempt.errors[0]["field"] == "procedures[0].units"


def test_units_over_999_is_422_and_recorded(as_user, seeded, frozen_now):
    bad = body(procedures=[{"code": "97110", "units": 1000, "units_confirmed": True}])
    r = as_user("u_maine_1").post(URL, json=bad)
    assert r.status_code == 422
    assert [e["code"] for e in r.json()["errors"]] == ["INVALID_UNITS"]
    [attempt] = attempts(seeded)
    assert attempt.outcome == "rejected" and attempt.errors[0]["code"] == "INVALID_UNITS"


def test_non_json_body_gets_global_422(as_user, seeded, frozen_now):
    r = as_user("u_maine_1").post(
        URL, content=b"not json", headers={"Content-Type": "application/json"}
    )
    assert r.status_code == 422
    assert r.headers["content-type"].startswith("application/problem+json")


def test_concurrent_insert_with_same_key_replays(seeded, frozen_now, monkeypatch):
    """Simulates losing the race: our lookup saw no row, but another request inserted first."""
    principal = Principal("u_maine_1", Role.provider_office, None, "prac_maine", None)
    payload = SubmissionIn.model_validate(VALID_ALICE)
    winner, created = submission.submit(
        seeded, principal, payload, "key-1", "http-1", frozen_now.value
    )
    assert created

    real_lookup = submission.find_by_idempotency_key
    calls = []

    def miss_first_time(db, practice_id, key):
        calls.append(key)
        return None if len(calls) == 1 else real_lookup(db, practice_id, key)

    monkeypatch.setattr(submission, "find_by_idempotency_key", miss_first_time)
    loser, created = submission.submit(
        seeded, principal, payload, "key-1", "http-2", frozen_now.value
    )
    assert not created and loser.id == winner.id
    assert len(calls) == 2
    assert len(seeded.scalars(select(RequestProcedure)).all()) == 1
    assert len(audit_events(seeded)) == 1


def test_nul_in_unknown_field_422_and_attempt_stored_without_nul(as_user, seeded, frozen_now):
    r = as_user("u_maine_1").post(URL, json=body(external_ref="x\u0000y"))
    assert r.status_code == 422, r.text
    assert ("external_ref", "INVALID_FIELD") in [
        (e["field"], e["code"]) for e in r.json()["errors"]
    ]
    [attempt] = attempts(seeded)
    assert attempt.outcome == "rejected"
    assert attempt.payload["external_ref"] == "xy"
    assert seeded.scalars(select(AuthRequest)).all() == []


def test_nul_in_clinical_note_and_nested_field_422(as_user, seeded, frozen_now):
    bad = body(clinical_note="a\u0000b", procedures=[{"code": "971\u000010", "units": 4}])
    r = as_user("u_maine_1").post(URL, json=bad)
    assert r.status_code == 422, r.text
    fields = {e["field"] for e in r.json()["errors"] if e["code"] == "INVALID_FIELD"}
    assert {"clinical_note", "procedures[0].code"} <= fields
    assert len(attempts(seeded)) == 1


def test_request_and_accepted_attempt_commit_together(committing_engine, monkeypatch):
    """If writing the accepted attempt fails, the request must not be committed either."""
    from datetime import UTC, date, datetime

    from fastapi.testclient import TestClient
    from sqlalchemy.orm import Session

    from app.clock import get_now
    from app.db.session import get_attempt_session, get_db
    from app.main import create_app
    from scripts.make_token import make_token
    from scripts.seed import seed

    with Session(committing_engine) as s:
        seed(s, date(2026, 11, 25))
        s.commit()

    def session():
        with Session(committing_engine) as s:
            yield s

    real_record = submission.record_attempt

    def fail_accepted(db, principal, http_request_id, payload, errors, now, auth_request_id=None):
        if auth_request_id is not None:
            raise RuntimeError("attempt write failed")
        return real_record(db, principal, http_request_id, payload, errors, now)

    monkeypatch.setattr(submission, "record_attempt", fail_accepted)
    app = create_app()
    app.dependency_overrides[get_db] = session
    app.dependency_overrides[get_attempt_session] = session
    app.dependency_overrides[get_now] = lambda: datetime(2026, 11, 25, 18, 0, tzinfo=UTC)
    token = make_token("u_maine_1", "provider_office")
    client = TestClient(app, raise_server_exceptions=False)
    r = client.post(URL, json=VALID_ALICE, headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 500
    with Session(committing_engine) as s:
        assert s.scalars(select(AuthRequest)).all() == []
