import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.db.models import AuditEvent, Notification, PhiAccessLog

BASE = "/v1/provider/notifications"
SUBMISSION = {
    "member_id": "mem_alice",
    "diagnosis_code": "J45.909",
    "date_of_service": "2026-12-10",
    "procedures": [{"code": "97110", "units": 4}],
}


def decided_request(as_user, member="mem_alice"):
    """Submit as u_maine_1, claim and approve as u_rev_nurse; returns the request id."""
    r = as_user("u_maine_1").post("/v1/provider/requests", json=SUBMISSION | {"member_id": member})
    assert r.status_code == 201, r.text
    rid = r.json()["id"]
    reviewer = as_user("u_rev_nurse")
    assert reviewer.post(f"/v1/reviewer/requests/{rid}/claim").status_code == 200
    body = {"decisions": [{"procedure_id": r.json()["procedures"][0]["id"], "outcome": "approved"}]}
    assert reviewer.post(f"/v1/reviewer/requests/{rid}/decision", json=body).status_code == 200
    return rid


def test_decision_notification_visible_to_submitting_practice(as_user, seeded):
    rid = decided_request(as_user)
    for user in ("u_maine_1", "u_maine_2"):
        r = as_user(user).get(BASE, params={"unacknowledged": "true"})
        assert r.status_code == 200
        [n] = r.json()
        assert (n["kind"], n["request_id"], n["request_status"]) == ("decision", rid, "approved")
        assert n["acknowledged_at"] is None
    log = seeded.scalars(
        select(PhiAccessLog).where(PhiAccessLog.route == BASE).order_by(PhiAccessLog.id)
    ).all()
    assert len(log) == 2 and [str(i) for i in log[0].request_ids] == [rid]


def test_other_practice_cannot_see_or_ack_404(as_user, seeded):
    decided_request(as_user)
    hawaii = as_user("u_hawaii_1")
    assert hawaii.get(BASE).json() == []
    nid = as_user("u_maine_1").get(BASE).json()[0]["id"]
    r = hawaii.post(f"{BASE}/{nid}/ack")
    assert r.status_code == 404 and r.json()["detail"] == "Notification not found."
    assert hawaii.post(f"{BASE}/999999/ack").json()["detail"] == "Notification not found."


def test_ack_removes_from_unacknowledged(as_user, seeded, frozen_now):
    rid = decided_request(as_user)
    maine = as_user("u_maine_1")
    nid = maine.get(BASE).json()[0]["id"]
    r = maine.post(f"{BASE}/{nid}/ack")
    assert r.status_code == 200 and r.json()["acknowledged_at"] is not None
    assert maine.get(BASE, params={"unacknowledged": "true"}).json() == []
    assert len(maine.get(BASE).json()) == 1
    [event] = seeded.scalars(
        select(AuditEvent).where(AuditEvent.action == "notification_acknowledged")
    ).all()
    assert event.request_id == uuid.UUID(rid) and event.details == {"notification_id": nid}


def test_ack_twice_is_ok(as_user, seeded, frozen_now):
    decided_request(as_user)
    maine = as_user("u_maine_1")
    nid = maine.get(BASE).json()[0]["id"]
    first = maine.post(f"{BASE}/{nid}/ack").json()
    frozen_now.value += timedelta(hours=1)  # a re-stamp would now differ
    second = as_user("u_maine_2").post(f"{BASE}/{nid}/ack")
    assert second.status_code == 200
    assert second.json()["acknowledged_at"] == first["acknowledged_at"]
    stored = seeded.get(Notification, nid)
    seeded.refresh(stored)
    assert stored.acknowledged_at == datetime(2026, 11, 25, 18, 0, tzinfo=UTC)
    events = seeded.scalars(
        select(AuditEvent).where(AuditEvent.action == "notification_acknowledged")
    ).all()
    assert len(events) == 1


def test_list_is_oldest_first_and_limited(as_user):
    first, second = decided_request(as_user), decided_request(as_user, "mem_dan")
    maine = as_user("u_maine_1")
    assert [n["request_id"] for n in maine.get(BASE).json()] == [first, second]
    assert [n["request_id"] for n in maine.get(BASE, params={"limit": 1}).json()] == [first]
    assert maine.get(BASE, params={"limit": 0}).status_code == 422
    assert maine.get(BASE, params={"limit": 101}).status_code == 422


def test_unacknowledged_defaults_to_all(as_user):
    decided_request(as_user)
    maine = as_user("u_maine_1")
    nid = maine.get(BASE).json()[0]["id"]
    maine.post(f"{BASE}/{nid}/ack")
    assert len(maine.get(BASE).json()) == 1
    assert maine.get(BASE, params={"unacknowledged": "true"}).json() == []
