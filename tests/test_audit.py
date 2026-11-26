import uuid
from datetime import date

import pytest
from sqlalchemy import func, select

from app.auth import Principal, Role
from app.db.models import AuthRequest, PhiAccessLog
from app.domain.audit import log_phi_access, record

MAINE = Principal("u_maine_1", Role.provider_office, None, "prac_maine", None)
ADMIN = Principal("u_admin", Role.admin, None, None, None)


def make_request(db) -> uuid.UUID:
    req = AuthRequest(
        id=uuid.uuid4(),
        member_id="mem_alice",
        practice_id="prac_maine",
        submitted_by_user_id="u_maine_1",
        diagnosis_code="E11.9",
        date_of_service=date(2026, 11, 25),
        status="submitted",
    )
    db.add(req)
    db.flush()
    return req.id


def test_record_adds_event_with_actor_and_db_time(seeded):
    request_id = make_request(seeded)
    event = record(seeded, MAINE, "submitted", request_id, {"procedures": 2})

    assert event.id is not None
    assert event.actor_user_id == "u_maine_1"
    assert event.actor_role == "provider_office"
    assert event.action == "submitted"
    assert event.request_id == request_id
    assert event.details == {"procedures": 2}
    # now() is the transaction start time, so it matches what the DB reports in this transaction.
    assert event.occurred_at == seeded.scalar(select(func.now()))


def test_record_allows_no_request_id(seeded):
    event = record(seeded, ADMIN, "reassigned", None, {})
    assert event.request_id is None
    assert event.actor_role == "admin"


def test_record_rejects_unknown_action(seeded):
    with pytest.raises(ValueError):
        record(seeded, ADMIN, "deleted", None, {})


def test_log_phi_access_stores_ids(seeded):
    request_id = make_request(seeded)
    log_phi_access(seeded, MAINE, "/v1/requests/{id}", "http-req-1", [request_id], [7, 8])

    row = seeded.scalars(
        select(PhiAccessLog).where(PhiAccessLog.http_request_id == "http-req-1")
    ).one()
    assert row.actor_user_id == "u_maine_1"
    assert row.actor_role == "provider_office"
    assert row.route == "/v1/requests/{id}"
    assert row.request_ids == [request_id]
    assert row.attempt_ids == [7, 8]
    assert row.occurred_at == seeded.scalar(select(func.now()))


def test_log_phi_access_defaults_to_empty_lists(seeded):
    log_phi_access(seeded, ADMIN, "/v1/requests", "http-req-2")
    row = seeded.scalars(
        select(PhiAccessLog).where(PhiAccessLog.http_request_id == "http-req-2")
    ).one()
    assert row.request_ids == []
    assert row.attempt_ids == []
