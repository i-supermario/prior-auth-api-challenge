import threading
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import Principal, Role
from app.db.models import AuditEvent, AuthRequest, PhiAccessLog, RequestProcedure, Reviewer
from app.domain.review import claim, is_conflicted, list_queue
from app.errors import Conflict
from scripts.seed import seed
from tests.test_visibility import submit

QUEUE = "/v1/reviewer/queue"
REQUESTS = "/v1/reviewer/requests"


def queue_ids(as_user, user):
    r = as_user(user).get(QUEUE)
    assert r.status_code == 200, r.text
    return [x["id"] for x in r.json()]


def test_queue_oldest_first(as_user, seeded, frozen_now):
    first = submit(as_user, "u_maine_1")
    frozen_now.value -= timedelta(hours=1)  # submitted earlier than `first`
    older = submit(as_user, "u_denver_1", "mem_bob")
    assert queue_ids(as_user, "u_rev_nurse") == [older, first]


def test_queue_logs_one_phi_row_with_returned_ids(as_user, seeded):
    rid = submit(as_user, "u_maine_1")
    body = as_user("u_rev_nurse").get(QUEUE).json()
    assert body[0]["assigned_reviewer_id"] is None
    assert body[0]["procedures"][0]["rationale"] is None
    row = seeded.scalars(select(PhiAccessLog).order_by(PhiAccessLog.id.desc())).first()
    assert [str(i) for i in row.request_ids] == [rid]
    assert row.route == QUEUE


def test_queue_hides_conflicted_requests_from_rev_smith(as_user, seeded):
    alice = submit(as_user, "u_maine_1")  # mem_alice is linked to prac_maine, rev_smith's practice
    bob = submit(as_user, "u_denver_1", "mem_bob")
    assert queue_ids(as_user, "u_rev_smith") == [bob]
    assert alice in queue_ids(as_user, "u_rev_nurse")


def test_queue_conflict_via_any_linked_practice(as_user, seeded):
    # Submitted in Hawaii, but Dan is also linked to Maine, where rev_smith practises.
    hawaii = submit(as_user, "u_hawaii_1", "mem_dan")
    assert hawaii not in queue_ids(as_user, "u_rev_smith")
    assert hawaii in queue_ids(as_user, "u_rev_doc")


def test_queue_and_is_conflicted_agree(as_user, seeded):
    for office, member in [
        ("u_maine_1", "mem_alice"),
        ("u_denver_1", "mem_bob"),
        ("u_hawaii_1", "mem_dan"),
        ("u_maine_1", "mem_dan"),
    ]:
        submit(as_user, office, member)
    queued = seeded.scalars(select(AuthRequest).where(AuthRequest.status == "submitted")).all()
    for reviewer_id in seeded.scalars(select(Reviewer.id)):
        in_queue = {r.id for r in list_queue(seeded, reviewer_id, 100, 0)}
        for r in queued:
            assert (r.id in in_queue) is not is_conflicted(seeded, reviewer_id, r.member_id)
    assert is_conflicted(seeded, "rev_smith", "mem_alice")
    assert not is_conflicted(seeded, "rev_nurse", "mem_alice")  # no practice_id


def test_claim_moves_to_in_review_and_audits(as_user, seeded, frozen_now):
    rid = submit(as_user, "u_maine_1")
    r = as_user("u_rev_nurse").post(f"{REQUESTS}/{rid}/claim")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "in_review"
    assert r.json()["assigned_reviewer_id"] == "rev_nurse"
    row = seeded.get(AuthRequest, uuid.UUID(rid))
    assert row.assigned_at == frozen_now.value
    event = seeded.scalars(select(AuditEvent).where(AuditEvent.action == "claimed")).one()
    assert str(event.request_id) == rid
    assert event.actor_user_id == "u_rev_nurse"
    assert event.details == {"assigned_reviewer_id": "rev_nurse"}


def test_claim_conflicted_403(as_user, seeded):
    rid = submit(as_user, "u_maine_1")
    r = as_user("u_rev_smith").post(f"{REQUESTS}/{rid}/claim")
    assert r.status_code == 403
    assert r.json()["type"] == "urn:priorauth:error:REVIEWER_CONFLICT"
    assert seeded.get(AuthRequest, uuid.UUID(rid)).status == "submitted"


def test_second_claim_409_already_claimed(as_user, seeded):
    rid = submit(as_user, "u_maine_1")
    assert as_user("u_rev_nurse").post(f"{REQUESTS}/{rid}/claim").status_code == 200
    r = as_user("u_rev_doc").post(f"{REQUESTS}/{rid}/claim")
    assert r.status_code == 409
    assert r.json()["type"] == "urn:priorauth:error:ALREADY_CLAIMED"
    assert seeded.get(AuthRequest, uuid.UUID(rid)).assigned_reviewer_id == "rev_nurse"


def test_claim_missing_request_404(as_user, seeded):
    r = as_user("u_rev_nurse").post(f"{REQUESTS}/{uuid.uuid4()}/claim")
    assert r.status_code == 404


def test_claimed_request_leaves_queue(as_user, seeded):
    rid = submit(as_user, "u_maine_1")
    as_user("u_rev_nurse").post(f"{REQUESTS}/{rid}/claim")
    assert rid not in queue_ids(as_user, "u_rev_nurse")
    assert rid not in queue_ids(as_user, "u_rev_doc")
    mine = as_user("u_rev_nurse").get(REQUESTS).json()
    assert [x["id"] for x in mine] == [rid]
    assert as_user("u_rev_nurse").get(f"{REQUESTS}/{rid}").status_code == 200


def test_reviewer_cannot_see_unassigned_request_detail_404(as_user, seeded):
    rid = submit(as_user, "u_maine_1")
    r = as_user("u_rev_nurse").get(f"{REQUESTS}/{rid}")
    assert r.status_code == 404 and r.json()["type"] == "urn:priorauth:error:NOT_FOUND"
    assert as_user("u_rev_nurse").get(REQUESTS).json() == []


def test_reviewer_routes_reject_other_roles(as_user, seeded):
    assert as_user("u_maine_1").get(QUEUE).status_code == 403


@pytest.mark.slow
def test_concurrent_claims_only_one_wins(committing_engine):
    now = datetime(2026, 11, 25, 18, 0, tzinfo=UTC)
    request_id = uuid.uuid4()
    with Session(committing_engine) as s:
        seed(s, date(2026, 11, 25))
        s.add(
            AuthRequest(
                id=request_id,
                member_id="mem_bob",
                practice_id="prac_denver",
                submitted_by_user_id="u_denver_1",
                diagnosis_code="J45.909",
                date_of_service=date(2026, 12, 10),
                status="submitted",
                submitted_at=now,
                procedures=[RequestProcedure(code="97110", code_system="CPT", units=4)],
            )
        )
        s.commit()

    barrier = threading.Barrier(2)
    results = []

    def attempt(user_id, reviewer_id):
        principal = Principal(user_id, Role.reviewer, None, None, reviewer_id)
        with Session(committing_engine) as s:
            barrier.wait()
            try:
                claim(s, principal, request_id, now)
                s.commit()
                results.append("won")
            except Conflict:
                s.rollback()
                results.append("conflict")

    threads = [
        threading.Thread(target=attempt, args=("u_rev_nurse", "rev_nurse")),
        threading.Thread(target=attempt, args=("u_rev_doc", "rev_doc")),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sorted(results) == ["conflict", "won"]
    with Session(committing_engine) as s:
        claimed = s.scalars(select(AuditEvent).where(AuditEvent.action == "claimed")).all()
        assert len(claimed) == 1
