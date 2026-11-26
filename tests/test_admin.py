import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.db.models import AuditEvent, PhiAccessLog
from tests.test_decide import approve, claimed_request, decide, errors
from tests.test_visibility import submit

ADMIN = "/v1/admin"
REQUESTS = f"{ADMIN}/requests"
ATTEMPTS = f"{ADMIN}/submission-attempts"


def admin(as_user):
    return as_user("u_admin")


def reassign(as_user, rid, reviewer_id, reason="Workload balancing"):
    return admin(as_user).post(
        f"{REQUESTS}/{rid}/reassign", json={"reviewer_id": reviewer_id, "reason": reason}
    )


def last_phi(db):
    return db.scalars(select(PhiAccessLog).order_by(PhiAccessLog.id.desc())).first()


def test_admin_sees_all_requests(as_user, seeded):
    maine = submit(as_user, "u_maine_1")
    denver = submit(as_user, "u_denver_1", "mem_bob")
    r = admin(as_user).get(REQUESTS)
    assert r.status_code == 200, r.text
    assert {x["id"] for x in r.json()} == {maine, denver}
    assert {"submitted_by_user_id", "assigned_at", "decided_by_reviewer_id"} <= r.json()[0].keys()
    assert sorted(map(str, last_phi(seeded).request_ids)) == sorted([maine, denver])

    filtered = admin(as_user).get(REQUESTS, params={"practice_id": "prac_denver"})
    assert [x["id"] for x in filtered.json()] == [denver]
    assert admin(as_user).get(REQUESTS, params={"status": "bogus"}).status_code == 422

    detail = admin(as_user).get(f"{REQUESTS}/{maine}")
    assert detail.status_code == 200
    assert detail.json()["submitted_by_user_id"] == "u_maine_1"
    assert [str(i) for i in last_phi(seeded).request_ids] == [maine]


def test_reassign_moves_ownership_and_audits(as_user, seeded, frozen_now):
    rid, _ = claimed_request(as_user)
    frozen_now.value += timedelta(hours=1)
    r = reassign(as_user, rid, "rev_doc")
    assert r.status_code == 200, r.text
    assert r.json()["assigned_reviewer_id"] == "rev_doc"
    assert r.json()["status"] == "in_review"
    event = seeded.scalars(
        select(AuditEvent).where(
            AuditEvent.action == "reassigned", AuditEvent.request_id == uuid.UUID(rid)
        )
    ).one()
    assert event.actor_user_id == "u_admin"
    assert event.details == {"from": "rev_nurse", "to": "rev_doc", "reason": "Workload balancing"}


def test_reassign_unclaimed_request_starts_review(as_user, seeded):
    rid = submit(as_user, "u_maine_1")
    r = reassign(as_user, rid, "rev_doc")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "in_review"
    assert r.json()["assigned_at"] is not None


def test_old_assignee_can_no_longer_decide_404(as_user, seeded):
    rid, p = claimed_request(as_user)
    assert reassign(as_user, rid, "rev_doc").status_code == 200
    r = decide(as_user, rid, [approve(pid) for pid in p.values()])
    assert r.status_code == 404


def test_reassign_to_conflicted_reviewer_403(as_user, seeded):
    rid, _ = claimed_request(as_user)  # mem_alice is linked to prac_maine, where rev_smith works
    r = reassign(as_user, rid, "rev_smith")
    assert r.status_code == 403
    assert r.json()["type"] == "urn:priorauth:error:REVIEWER_CONFLICT"


def test_reassign_unknown_reviewer_422(as_user, seeded):
    rid, _ = claimed_request(as_user)
    r = reassign(as_user, rid, "rev_nobody", reason=" ")
    assert r.status_code == 422
    assert errors(r) == [("reason", "REASON_REQUIRED"), ("reviewer_id", "UNKNOWN_REVIEWER")]


def test_reassign_reason_too_long_422(as_user, seeded):
    rid, _ = claimed_request(as_user)
    r = reassign(as_user, rid, "rev_doc", reason="x" * 1001)
    assert errors(r) == [("reason", "REASON_TOO_LONG")]


def test_reassign_to_current_assignee_422(as_user, seeded):
    rid, _ = claimed_request(as_user)
    r = reassign(as_user, rid, "rev_nurse")
    assert r.status_code == 422
    assert errors(r) == [("reviewer_id", "ALREADY_ASSIGNED")]


def test_reassign_decided_request_409(as_user, seeded):
    rid, p = claimed_request(as_user)
    assert decide(as_user, rid, [approve(pid) for pid in p.values()]).status_code == 200
    r = reassign(as_user, rid, "rev_doc")
    assert r.status_code == 409
    assert r.json()["type"] == "urn:priorauth:error:INVALID_STATE"


def test_reassign_missing_request_404(as_user, seeded):
    assert reassign(as_user, uuid.uuid4(), "rev_doc").status_code == 404


def test_audit_trail_full_lifecycle_in_order(as_user, seeded):
    rid, p = claimed_request(as_user)  # submit as u_maine_1, claim as u_rev_nurse
    assert reassign(as_user, rid, "rev_doc").status_code == 200
    r = decide(as_user, rid, [approve(pid) for pid in p.values()], user="u_rev_doc")
    assert r.status_code == 200, r.text

    trail = admin(as_user).get(f"{REQUESTS}/{rid}/audit")
    assert trail.status_code == 200, trail.text
    events = trail.json()
    assert [e["action"] for e in events] == ["submitted", "claimed", "reassigned", "decided"]
    assert [e["actor_user_id"] for e in events] == [
        "u_maine_1",
        "u_rev_nurse",
        "u_admin",
        "u_rev_doc",
    ]
    assert all(e["occurred_at"] for e in events)
    assert [str(i) for i in last_phi(seeded).request_ids] == [rid]
    assert admin(as_user).get(f"{REQUESTS}/{uuid.uuid4()}/audit").status_code == 404


def test_support_finds_rejected_attempt_by_request_id(as_user, seeded):
    office = as_user("u_maine_1")
    bad = {"member_id": "mem_alice", "diagnosis_code": "J45.909", "procedures": []}
    r = office.post("/v1/provider/requests", json=bad, headers={"X-Request-ID": "req-oops-1"})
    assert r.status_code == 422
    submit(as_user, "u_maine_1")  # noise: another attempt that must not match

    found = admin(as_user).get(ATTEMPTS, params={"http_request_id": "req-oops-1"})
    assert found.status_code == 200, found.text
    [attempt] = found.json()
    assert attempt["outcome"] == "rejected"
    assert attempt["payload"] == bad
    assert attempt["errors"]
    assert last_phi(seeded).attempt_ids == [attempt["id"]]


def test_support_finds_attempts_by_practice_and_window(as_user, seeded, frozen_now):
    start = frozen_now.value
    early = submit(as_user, "u_maine_1")
    frozen_now.value = start + timedelta(hours=2)
    late = submit(as_user, "u_maine_1")
    submit(as_user, "u_denver_1", "mem_bob")  # other practice

    params = {"practice_id": "prac_maine", "since": (start + timedelta(hours=1)).isoformat()}
    r = admin(as_user).get(ATTEMPTS, params=params)
    assert r.status_code == 200, r.text
    assert [a["auth_request_id"] for a in r.json()] == [late]
    assert [str(i) for i in last_phi(seeded).request_ids] == [late]

    r = admin(as_user).get(
        ATTEMPTS, params={"practice_id": "prac_maine", "until": start.isoformat()}
    )
    assert [a["auth_request_id"] for a in r.json()] == [early]

    r = admin(as_user).get(ATTEMPTS, params={"practice_id": "prac_maine"})
    assert [a["auth_request_id"] for a in r.json()] == [late, early]  # newest first


def test_workload_counts_open_per_reviewer_including_zero(as_user, seeded):
    claimed_request(as_user)
    claimed_request(as_user)
    rid, p = claimed_request(as_user, reviewer="u_rev_doc")
    decide(as_user, rid, [approve(pid) for pid in p.values()], user="u_rev_doc")  # no longer open
    before = seeded.scalar(select(PhiAccessLog.id).order_by(PhiAccessLog.id.desc()).limit(1))

    r = admin(as_user).get(f"{ADMIN}/reviewers/workload")
    assert r.status_code == 200, r.text
    assert r.json() == [
        {"reviewer_id": "rev_doc", "name": "Dr. Dana Doc", "open_requests": 0},
        {"reviewer_id": "rev_smith", "name": "Dr. Smith", "open_requests": 0},
        {"reviewer_id": "rev_nurse", "name": "Nora Nurse", "open_requests": 2},
    ]
    after = seeded.scalar(select(PhiAccessLog.id).order_by(PhiAccessLog.id.desc()).limit(1))
    assert after == before  # no patient data, no PHI log


ROUTES = [
    ("get", REQUESTS),
    ("get", f"{REQUESTS}/{uuid.UUID(int=1)}"),
    ("post", f"{REQUESTS}/{uuid.UUID(int=1)}/reassign"),
    ("get", f"{REQUESTS}/{uuid.UUID(int=1)}/audit"),
    ("get", ATTEMPTS),
    ("get", f"{ADMIN}/reviewers/workload"),
]


@pytest.mark.parametrize("user", ["u_alice", "u_maine_1", "u_rev_nurse"])
@pytest.mark.parametrize(("method", "path"), ROUTES)
def test_non_admin_403_on_every_admin_route(as_user, seeded, user, method, path):
    body = {"reviewer_id": "rev_doc", "reason": "x"} if method == "post" else None
    r = getattr(as_user(user), method)(path, **({"json": body} if body else {}))
    assert r.status_code == 403
