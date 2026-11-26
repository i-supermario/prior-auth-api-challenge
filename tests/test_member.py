from sqlalchemy import event, func, select

from app.db.models import PhiAccessLog

SUBMIT = "/v1/provider/requests"
REVIEW = "/v1/reviewer/requests"
MEMBER = "/v1/member/requests"
NOTE = "SYNTHETIC-NOTE-XYZ"
RATIONALE = "SYNTHETIC-RATIONALE-XYZ"
CODE = "NOT_MEDICALLY_NECESSARY"
FORBIDDEN_KEYS = {
    "clinical_note",
    "rationale",
    "assigned_reviewer_id",
    "decided_by_reviewer_id",
    "denial_reason_code",
}


def submit(as_user, office, member):
    r = as_user(office).post(
        SUBMIT,
        json={
            "member_id": member,
            "diagnosis_code": "J45.909",
            "date_of_service": "2026-12-10",
            "procedures": [{"code": "97110", "units": 4}, {"code": "97140", "units": 2}],
            "clinical_note": NOTE,
        },
    )
    assert r.status_code == 201, r.text
    return r.json()


def decided_request(as_user):
    """alice's request, one approved and one denied with a rationale."""
    body = submit(as_user, "u_maine_1", "mem_alice")
    rid = body["id"]
    assert as_user("u_rev_nurse").post(f"{REVIEW}/{rid}/claim").status_code == 200
    first, second = [p["id"] for p in body["procedures"]]
    r = as_user("u_rev_nurse").post(
        f"{REVIEW}/{rid}/decision",
        json={
            "decisions": [
                {"procedure_id": first, "outcome": "approved"},
                {
                    "procedure_id": second,
                    "outcome": "denied",
                    "denial_reason_code": CODE,
                    "rationale": RATIONALE,
                },
            ]
        },
    )
    assert r.status_code == 200, r.text
    return rid


def keys(node):
    if isinstance(node, dict):
        for k, v in node.items():
            yield k
            yield from keys(v)
    elif isinstance(node, list):
        for item in node:
            yield from keys(item)


def test_member_sees_own_requests_only(as_user, seeded):
    own = submit(as_user, "u_maine_1", "mem_alice")["id"]
    bobs = submit(as_user, "u_denver_1", "mem_bob")["id"]
    alice = as_user("u_alice")
    assert [x["id"] for x in alice.get(MEMBER).json()] == [own]
    assert alice.get(f"{MEMBER}/{own}").status_code == 200
    r = alice.get(f"{MEMBER}/{bobs}")
    assert r.status_code == 404
    assert r.json()["type"] == "urn:priorauth:error:NOT_FOUND"


def test_member_sees_per_procedure_outcome_and_label(as_user, seeded):
    rid = decided_request(as_user)
    body = as_user("u_alice").get(f"{MEMBER}/{rid}").json()
    assert body["status"] == "partially_approved"
    assert body["practice_name"] == "Maine Family Clinic"
    assert [(p["code"], p["outcome"], p["denial_reason"]) for p in body["procedures"]] == [
        ("97110", "approved", None),
        ("97140", "denied", "Not medically necessary"),
    ]


def test_member_payload_never_contains_internal_fields(as_user, seeded):
    rid = decided_request(as_user)
    alice = as_user("u_alice")
    for r in (alice.get(MEMBER), alice.get(f"{MEMBER}/{rid}")):
        assert r.status_code == 200
        assert FORBIDDEN_KEYS.isdisjoint(keys(r.json()))
        for secret in (NOTE, RATIONALE, CODE):
            assert secret not in r.text


def test_member_reads_log_phi_access(as_user, seeded):
    rid = decided_request(as_user)
    before = seeded.scalar(select(func.count()).select_from(PhiAccessLog))
    as_user("u_alice").get(MEMBER)
    as_user("u_alice").get(f"{MEMBER}/{rid}")
    assert seeded.scalar(select(func.count()).select_from(PhiAccessLog)) == before + 2
    routes = seeded.scalars(select(PhiAccessLog.route).order_by(PhiAccessLog.id)).all()[-2:]
    assert routes == [MEMBER, f"{MEMBER}/{{request_id}}"]


def test_non_member_role_cannot_use_member_routes(as_user, seeded):
    assert as_user("u_maine_1").get(MEMBER).status_code == 403


def count_statements(db, call):
    seen = []
    engine = db.get_bind()

    def listener(conn, cursor, statement, *args):
        seen.append(statement)

    event.listen(engine, "before_cursor_execute", listener)
    try:
        call()
    finally:
        event.remove(engine, "before_cursor_execute", listener)
    return len(seen)


def test_member_list_query_count_does_not_grow_with_rows(as_user, seeded):
    alice = as_user("u_alice")
    submit(as_user, "u_maine_1", "mem_alice")
    one = count_statements(seeded, lambda: alice.get(MEMBER))
    submit(as_user, "u_maine_1", "mem_alice")
    submit(as_user, "u_maine_1", "mem_alice")
    three = count_statements(seeded, lambda: alice.get(MEMBER))
    assert three == one
