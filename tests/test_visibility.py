import uuid

from sqlalchemy import select

from app.auth import Principal, Role
from app.db.models import PhiAccessLog
from app.domain.visibility import visible_requests

URL = "/v1/provider/requests"


def submit(as_user, user, member="mem_alice"):
    body = {
        "member_id": member,
        "diagnosis_code": "J45.909",
        "date_of_service": "2026-12-10",
        "procedures": [{"code": "97110", "units": 4}],
    }
    r = as_user(user).post(URL, json=body)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def phi_rows(db):
    return list(db.scalars(select(PhiAccessLog).order_by(PhiAccessLog.id)))


def test_office_sees_own_practice_requests_including_colleagues(as_user, seeded):
    rid = submit(as_user, "u_maine_1")
    r = as_user("u_maine_2").get(URL)
    assert [x["id"] for x in r.json()] == [rid]
    assert as_user("u_maine_2").get(f"{URL}/{rid}").status_code == 200


def test_office_cannot_see_other_practice_request_for_shared_patient(as_user, seeded):
    hawaii = submit(as_user, "u_hawaii_1", "mem_dan")
    maine = submit(as_user, "u_maine_1", "mem_dan")
    r = as_user("u_maine_1").get(f"{URL}/{hawaii}")
    assert r.status_code == 404 and r.json()["type"] == "urn:priorauth:error:NOT_FOUND"
    assert [x["id"] for x in as_user("u_maine_1").get(URL).json()] == [maine]
    # a random id looks exactly the same
    assert as_user("u_maine_1").get(f"{URL}/{uuid.uuid4()}").json()["detail"] == r.json()["detail"]


def test_list_logs_one_phi_access_row_with_all_ids(as_user, seeded):
    ids = {submit(as_user, "u_maine_1"), submit(as_user, "u_maine_2")}
    before = len(phi_rows(seeded))
    as_user("u_maine_1").get(URL)
    rows = phi_rows(seeded)
    assert len(rows) == before + 1
    assert {str(i) for i in rows[-1].request_ids} == ids
    assert rows[-1].route == "/v1/provider/requests" and rows[-1].actor_user_id == "u_maine_1"


def test_empty_list_still_logs_a_row(as_user, seeded):
    assert as_user("u_maine_1").get(URL).json() == []
    assert phi_rows(seeded)[-1].request_ids == []


def test_detail_logs_phi_access(as_user, seeded):
    rid = submit(as_user, "u_maine_1")
    as_user("u_maine_2").get(f"{URL}/{rid}")
    row = phi_rows(seeded)[-1]
    assert [str(i) for i in row.request_ids] == [rid]
    assert row.route == "/v1/provider/requests/{request_id}"


def test_list_filter_and_paging_validation(as_user, seeded):
    submit(as_user, "u_maine_1")
    c = as_user("u_maine_1")
    assert c.get(URL, params={"status": "approved"}).json() == []
    assert len(c.get(URL, params={"status": "submitted"}).json()) == 1
    assert c.get(URL, params={"offset": 1}).json() == []
    for bad in ({"status": "bogus"}, {"limit": 0}, {"limit": 101}, {"offset": -1}):
        assert c.get(URL, params=bad).status_code == 422


def test_visible_requests_by_role(as_user, seeded):
    submit(as_user, "u_maine_1")

    def count(p):
        return len(seeded.scalars(visible_requests(p)).all())

    assert count(Principal("a", Role.admin, None, None, None)) == 1
    assert count(Principal("m", Role.member, "mem_alice", None, None)) == 1
    assert count(Principal("m", Role.member, "mem_dan", None, None)) == 0
    assert count(Principal("r", Role.reviewer, None, None, "rev_x")) == 0
    assert count(Principal("x", "weird", None, None, None)) == 0  # unknown role: nothing
