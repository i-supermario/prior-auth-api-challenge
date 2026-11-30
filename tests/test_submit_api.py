import uuid

from sqlalchemy import select

from app.auth import CurrentUser, Role
from app.db.models import AuditEvent, PriorAuthRequest, RequestProcedure, SubmissionAttempt
from app.request_context import RequestContext
from app.schemas.office import SubmissionIn
from app.services import submission
from app.services.audit import AuditService
from app.services.submission import SubmissionService

URL = "/v1/office/requests"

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
    assert seeded.scalars(select(PriorAuthRequest)).all() == []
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
    assert attempt.prior_auth_request_id is None


def test_accepted_attempt_links_request(as_user, seeded, frozen_now):
    r = as_user("u_maine_1").post(URL, json=VALID_ALICE)
    [attempt] = attempts(seeded)
    assert attempt.outcome == "accepted"
    assert attempt.prior_auth_request_id == uuid.UUID(r.json()["id"])
    assert attempt.errors == []
    assert attempt.payload == VALID_ALICE


def test_idempotent_replay_returns_same_request(as_user, seeded, frozen_now):
    office = as_user("u_maine_1")
    headers = {"Idempotency-Key": "key-1"}
    first = office.post(URL, json=VALID_ALICE, headers=headers)
    second = office.post(URL, json=VALID_ALICE, headers=headers)
    assert first.status_code == 201
    assert second.status_code == 200 and second.json()["id"] == first.json()["id"]
    assert len(seeded.scalars(select(PriorAuthRequest)).all()) == 1
    assert len(audit_events(seeded)) == 1
    assert [(a.outcome, str(a.prior_auth_request_id)) for a in attempts(seeded)] == [
        ("accepted", first.json()["id"]),
        ("accepted", first.json()["id"]),
    ]


def test_idempotency_key_reuse_with_different_body_409(as_user, seeded, frozen_now):
    office = as_user("u_maine_1")
    headers = {"Idempotency-Key": "key-1"}
    office.post(URL, json=VALID_ALICE, headers=headers)
    r = office.post(URL, json=body(date_of_service="2026-12-11"), headers=headers)
    assert r.status_code == 409
    assert r.headers["content-type"].startswith("application/problem+json")
    assert r.json()["type"] == "urn:priorauth:error:IDEMPOTENCY_KEY_REUSED"
    assert len(seeded.scalars(select(PriorAuthRequest)).all()) == 1
    assert attempts(seeded)[-1].outcome == "rejected"
    assert attempts(seeded)[-1].errors[0]["code"] == "IDEMPOTENCY_KEY_REUSED"


def test_non_office_role_403(as_user, seeded, frozen_now):
    r = as_user("u_alice").post(URL, json=VALID_ALICE)
    assert r.status_code == 403
    assert attempts(seeded) == []


def test_concurrent_insert_with_same_key_replays(seeded, frozen_now, monkeypatch):
    """Simulates losing the race: our lookup saw no row, but another request inserted first."""
    current_user = CurrentUser("u_maine_1", Role.office, None, "prac_maine", None)
    payload = SubmissionIn.model_validate(VALID_ALICE)
    context = RequestContext("/v1/office/requests", "http-1")
    audit = AuditService(seeded, current_user, context)
    service = SubmissionService(seeded, current_user, frozen_now.value, context, audit)
    winner, created = service.create_request(payload, "key-1")
    assert created

    real_lookup = submission._find_by_idempotency_key
    calls = []

    def miss_first_time(db, practice_id, key):
        calls.append(key)
        return None if len(calls) == 1 else real_lookup(db, practice_id, key)

    monkeypatch.setattr(submission, "_find_by_idempotency_key", miss_first_time)
    loser, created = service.create_request(payload, "key-1")
    assert not created and loser.id == winner.id
    assert len(calls) == 2
    assert len(seeded.scalars(select(RequestProcedure)).all()) == 1
    assert len(audit_events(seeded)) == 1
