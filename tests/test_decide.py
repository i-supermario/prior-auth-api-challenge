import uuid

import pytest
from sqlalchemy import select

from app.auth import CurrentUser, Role
from app.db.models import (
    AuditEvent,
    MemberPracticeLink,
    Notification,
    PriorAuthRequest,
    RequestProcedure,
)
from app.errors import Conflict, Forbidden
from app.request_context import RequestContext
from app.schemas.reviewer import DecisionIn
from app.services import review
from app.services.audit import AuditService

SUBMIT = "/v1/office/requests"
REQUESTS = "/v1/reviewer/requests"
REASON = "NOT_MEDICALLY_NECESSARY"
SUBMISSION = {
    "member_id": "mem_alice",
    "diagnosis_code": "J45.909",
    "date_of_service": "2026-12-10",
}


def claimed_request(
    as_user,
    codes=("97110", "97140"),
    office="u_maine_1",
    member="mem_alice",
    reviewer="u_rev_nurse",
):
    """Submit via the API and claim it; returns (request_id, {code: procedure_id})."""
    procedures = [{"code": c, "units": 4} for c in codes]
    r = as_user(office).post(
        SUBMIT, json=SUBMISSION | {"member_id": member, "procedures": procedures}
    )
    assert r.status_code == 201, r.text
    rid = r.json()["id"]
    assert as_user(reviewer).post(f"{REQUESTS}/{rid}/claim").status_code == 200
    return rid, {p["code"]: p["id"] for p in r.json()["procedures"]}


def approve(pid, **extra):
    return {"procedure_id": pid, "outcome": "approved", **extra}


def deny(pid, reason=REASON, **extra):
    return {"procedure_id": pid, "outcome": "denied", "denial_reason_code": reason, **extra}


def decide(as_user, rid, decisions, user="u_rev_nurse"):
    return as_user(user).post(f"{REQUESTS}/{rid}/decision", json={"decisions": decisions})


def errors(r):
    return [(e["field"], e["code"]) for e in r.json()["errors"]]


def decided_events(db, rid):
    return db.scalars(
        select(AuditEvent).where(
            AuditEvent.action == "decided", AuditEvent.request_id == uuid.UUID(rid)
        )
    ).all()


def test_all_approved_status_approved(as_user, seeded):
    rid, p = claimed_request(as_user)
    r = decide(as_user, rid, [approve(p["97110"]), approve(p["97140"])])
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "approved"
    assert [x["outcome"] for x in r.json()["procedures"]] == ["approved", "approved"]


def test_all_denied_status_denied(as_user, seeded):
    rid, p = claimed_request(as_user)
    r = decide(as_user, rid, [deny(p["97110"]), deny(p["97140"], "NOT_COVERED")])
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "denied"
    rows = seeded.scalars(select(RequestProcedure).order_by(RequestProcedure.id)).all()
    assert [x.denial_reason_code for x in rows] == [REASON, "NOT_COVERED"]


def test_mixed_partially_approved(as_user, seeded):
    rid, p = claimed_request(as_user)
    r = decide(as_user, rid, [approve(p["97110"], rationale="Meets criteria."), deny(p["97140"])])
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "partially_approved"
    assert r.json()["procedures"][0]["rationale"] == "Meets criteria."


def test_decision_records_decider_and_time(as_user, seeded, frozen_now):
    rid, p = claimed_request(as_user)
    decide(as_user, rid, [approve(p["97110"]), approve(p["97140"])])
    row = seeded.get(PriorAuthRequest, uuid.UUID(rid))
    seeded.refresh(row)
    assert row.decided_by_reviewer_id == "rev_nurse"
    assert row.decided_at == frozen_now.value


def test_deny_without_reason_422(as_user, seeded):
    rid, p = claimed_request(as_user)
    r = decide(as_user, rid, [approve(p["97110"]), deny(p["97140"], reason=None)])
    assert r.status_code == 422
    assert errors(r) == [("decisions[1].denial_reason_code", "DENIAL_REASON_REQUIRED")]


def test_incomplete_decision_422_lists_missing_codes(as_user, seeded):
    rid, p = claimed_request(as_user, codes=("97110", "97140", "97530"))
    r = decide(as_user, rid, [approve(p["97110"])])
    assert r.status_code == 422
    (error,) = r.json()["errors"]
    assert (error["field"], error["code"]) == ("decisions", "DECISION_INCOMPLETE")
    assert "97140" in error["message"] and "97530" in error["message"]
    assert "97110" not in error["message"]


def test_all_errors_returned_at_once(as_user, seeded):
    rid, p = claimed_request(as_user, codes=("97110", "97140", "97530"))
    r = decide(as_user, rid, [deny(p["97110"], reason=None), approve(999_999_999)])
    assert r.status_code == 422
    assert errors(r) == [
        ("decisions[0].denial_reason_code", "DENIAL_REASON_REQUIRED"),
        ("decisions[1].procedure_id", "UNKNOWN_PROCEDURE"),
        ("decisions", "DECISION_INCOMPLETE"),
    ]


# Over HTTP a reviewer only sees requests assigned to (or decided by) them, so another
# reviewer gets 404 first. The domain is role-agnostic: an admin current_user sees every
# request, which lets us reach the state and assignee checks behind visibility.
ADMIN = CurrentUser("u_admin", Role.admin, None, None, None)


def service(db, user, frozen_now) -> review.ReviewService:
    audit = AuditService(db, user, RequestContext("/test", "http-test"))
    return review.ReviewService(db, user, audit)


def body(*decisions):
    return DecisionIn.model_validate({"decisions": list(decisions)})


def test_not_assignee_403(as_user, seeded, frozen_now):
    rid, p = claimed_request(as_user)
    r = decide(as_user, rid, [approve(p["97110"]), approve(p["97140"])], "u_rev_doc")
    assert r.status_code == 404
    with pytest.raises(Forbidden) as exc:
        service(seeded, ADMIN, frozen_now).decide_request(uuid.UUID(rid), body(approve(p["97110"])))
    assert exc.value.code == "NOT_ASSIGNEE"


def test_unclaimed_request_409_invalid_state(as_user, seeded, frozen_now):
    r = as_user("u_maine_1").post(
        SUBMIT, json=SUBMISSION | {"procedures": [{"code": "97110", "units": 4}]}
    )
    rid, pid = r.json()["id"], r.json()["procedures"][0]["id"]
    assert decide(as_user, rid, [approve(pid)]).status_code == 404  # not visible to a reviewer yet
    with pytest.raises(Conflict) as exc:
        service(seeded, ADMIN, frozen_now).decide_request(uuid.UUID(rid), body(approve(pid)))
    assert exc.value.code == "INVALID_STATE"


def test_conflict_after_claim_403(as_user, seeded):
    # rev_smith works at prac_maine; Bob is a Denver patient, so the claim is allowed.
    rid, p = claimed_request(
        as_user, codes=("97110",), office="u_denver_1", member="mem_bob", reviewer="u_rev_smith"
    )
    seeded.add(MemberPracticeLink(member_id="mem_bob", practice_id="prac_maine"))
    seeded.flush()
    r = decide(as_user, rid, [approve(p["97110"])], "u_rev_smith")
    assert r.status_code == 403
    assert r.json()["type"] == "urn:priorauth:error:REVIEWER_CONFLICT"
    assert seeded.get(PriorAuthRequest, uuid.UUID(rid)).status == "in_review"


def test_second_decision_409_and_single_decided_event(as_user, seeded):
    rid, p = claimed_request(as_user)
    assert decide(as_user, rid, [approve(p["97110"]), approve(p["97140"])]).status_code == 200
    r = decide(as_user, rid, [deny(p["97110"]), deny(p["97140"])])
    assert r.status_code == 409
    assert r.json()["type"] == "urn:priorauth:error:INVALID_STATE"
    assert len(decided_events(seeded, rid)) == 1
    row = seeded.get(PriorAuthRequest, uuid.UUID(rid))
    seeded.refresh(row)
    assert row.status == "approved"


def test_decision_creates_notification_for_practice(as_user, seeded):
    rid, p = claimed_request(as_user)
    decide(as_user, rid, [approve(p["97110"]), deny(p["97140"])])
    (note,) = seeded.scalars(
        select(Notification).where(Notification.request_id == uuid.UUID(rid))
    ).all()
    assert (note.practice_id, note.kind) == ("prac_maine", "decision")


def test_reassigned_away_reviewer_cannot_decide(as_user, seeded):
    rid, p = claimed_request(as_user)
    r = as_user("u_admin").post(
        f"/v1/admin/requests/{rid}/reassign", json={"reviewer_id": "rev_doc", "reason": "Balance"}
    )
    assert r.status_code == 200, r.text
    assert decide(as_user, rid, [approve(p["97110"]), approve(p["97140"])]).status_code == 404
    assert decided_events(seeded, rid) == []


def test_reassignment_between_load_and_lock_is_caught(as_user, seeded, frozen_now, monkeypatch):
    """Simulates the race: the row is reassigned after decide() loaded it but before the lock.
    A Core update bypasses the identity map, so the loaded object still says rev_nurse."""
    from sqlalchemy import update

    rid, p = claimed_request(as_user)
    real_errors = review.validate_decision

    def reassign_meanwhile(found, body, known_reasons):
        seeded.execute(
            update(PriorAuthRequest.__table__)
            .where(PriorAuthRequest.__table__.c.id == uuid.UUID(rid))
            .values(assigned_reviewer_id="rev_doc")
        )
        return real_errors(found, body, known_reasons)

    monkeypatch.setattr(review, "validate_decision", reassign_meanwhile)
    nurse = CurrentUser("u_rev_nurse", Role.reviewer, None, None, "rev_nurse")
    with pytest.raises(Forbidden) as exc:
        service(seeded, nurse, frozen_now).decide_request(
            uuid.UUID(rid), body(approve(p["97110"]), approve(p["97140"]))
        )
    assert exc.value.code == "NOT_ASSIGNEE"
    assert decided_events(seeded, rid) == []
