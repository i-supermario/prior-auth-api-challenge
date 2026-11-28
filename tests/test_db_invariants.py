import uuid
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import delete, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.db.models import (
    AuditEvent,
    AuthRequest,
    Member,
    Practice,
    Provider,
    RequestProcedure,
    Reviewer,
    User,
)


@pytest.fixture
def request_row(db):
    """A plain `submitted` request with one procedure, plus a reviewer to assign/decide with."""
    db.add(Provider(id="prov_t", name="Test Hospital"))
    db.flush()
    db.add_all(
        [
            Member(id="mem_t", name="Test Member", dob=date(1980, 1, 1)),
            Practice(
                id="prac_t", name="Test Practice", timezone="America/New_York", provider_id="prov_t"
            ),
            Reviewer(id="rev_t", name="Dr Test", credential="MD"),
        ]
    )
    db.flush()
    db.add(User(id="usr_office", role="provider_office", practice_id="prac_t"))
    db.flush()
    row = AuthRequest(
        id=uuid.uuid4(),
        member_id="mem_t",
        practice_id="prac_t",
        submitted_by_user_id="usr_office",
        diagnosis_code="E11.9",
        date_of_service=date(2026, 12, 1),
        status="submitted",
        idempotency_key="key-1",
    )
    db.add(row)
    db.flush()
    db.add(
        RequestProcedure(
            request_id=row.id, code="99213", code_system="CPT", units=1, units_confirmed=False
        )
    )
    db.flush()
    return row


@pytest.fixture
def decided_request_row(db, request_row):
    request_row.status = "approved"
    request_row.decided_at = datetime(2026, 11, 25, tzinfo=UTC)
    request_row.decided_by_reviewer_id = "rev_t"
    db.flush()
    return request_row


def test_terminal_status_requires_decider(db, request_row):
    request_row.status = "approved"
    request_row.decided_at = datetime(2026, 11, 25, tzinfo=UTC)
    with pytest.raises(IntegrityError):
        db.flush()


def test_in_review_requires_assignee(db, request_row):
    request_row.status = "in_review"
    with pytest.raises(IntegrityError):
        db.flush()


def test_status_must_be_known(db, request_row):
    request_row.status = "pending"
    with pytest.raises(IntegrityError):
        db.flush()


def test_units_over_30_need_confirmation(db, request_row):
    db.add(
        RequestProcedure(
            request_id=request_row.id,
            code="97110",
            code_system="CPT",
            units=31,
            units_confirmed=False,
        )
    )
    with pytest.raises(IntegrityError):
        db.flush()


def test_units_out_of_range(db, request_row):
    db.add(
        RequestProcedure(
            request_id=request_row.id,
            code="97110",
            code_system="CPT",
            units=1000,
            units_confirmed=True,
        )
    )
    with pytest.raises(IntegrityError):
        db.flush()


def test_duplicate_procedure_code_in_request(db, request_row):
    db.add(
        RequestProcedure(
            request_id=request_row.id,
            code="99213",
            code_system="CPT",
            units=1,
            units_confirmed=False,
        )
    )
    with pytest.raises(IntegrityError):
        db.flush()


def test_denied_needs_reason(db, request_row):
    procedure = request_row.procedures[0]
    procedure.outcome = "denied"
    with pytest.raises(IntegrityError):
        db.flush()


def test_user_affiliation_must_match_role(db, request_row):
    db.add(User(id="usr_bad", role="member", practice_id="prac_t"))
    with pytest.raises(IntegrityError):
        db.flush()


def test_audit_events_are_append_only(db, request_row):
    event = AuditEvent(
        request_id=request_row.id,
        actor_user_id="usr_office",
        actor_role="provider_office",
        action="submitted",
        details={},
    )
    db.add(event)
    db.flush()
    with pytest.raises(DBAPIError, match="append-only table"):
        db.execute(update(AuditEvent).values(action="tampered"))
    db.rollback()


def test_audit_events_cannot_be_deleted(db, request_row):
    db.add(
        AuditEvent(
            request_id=request_row.id,
            actor_user_id="usr_office",
            actor_role="provider_office",
            action="submitted",
            details={},
        )
    )
    db.flush()
    with pytest.raises(DBAPIError, match="append-only table"):
        db.execute(delete(AuditEvent))
    db.rollback()


def test_decided_request_is_final(db, decided_request_row):
    decided_request_row.status = "denied"
    with pytest.raises(DBAPIError, match="decided request is final"):
        db.flush()


def test_decided_procedure_is_final(db, decided_request_row):
    decided_request_row.procedures[0].outcome = "approved"
    with pytest.raises(DBAPIError, match="decided request is final"):
        db.flush()


def test_procedure_cannot_move_into_decided_request(db, request_row):
    other = AuthRequest(
        id=uuid.uuid4(),
        member_id="mem_t",
        practice_id="prac_t",
        submitted_by_user_id="usr_office",
        diagnosis_code="E11.9",
        date_of_service=date(2026, 12, 1),
        status="approved",
        decided_at=datetime(2026, 11, 25, tzinfo=UTC),
        decided_by_reviewer_id="rev_t",
        idempotency_key="key-2",
    )
    db.add(other)
    db.flush()
    with pytest.raises(DBAPIError, match="cannot move"):
        db.execute(update(RequestProcedure).values(request_id=other.id))
    db.rollback()


@pytest.mark.parametrize("table", ["audit_events", "phi_access_log"])
def test_append_only_tables_cannot_be_truncated(db, table):
    with pytest.raises(DBAPIError, match="append-only table"):
        db.execute(text(f"TRUNCATE {table} CASCADE"))
    db.rollback()
