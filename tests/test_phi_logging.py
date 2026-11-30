"""Guard: every GET that returns PHI writes exactly one phi_access_log row with its route."""

import pytest
from sqlalchemy import func, select

from app.db.models import PhiAccessLog
from tests.test_decide import approve, claimed_request, decide

USER_FOR_PREFIX = {
    "/v1/office/": "u_maine_1",
    "/v1/reviewer/": "u_rev_nurse",
    "/v1/member/": "u_alice",
    "/v1/admin/": "u_admin",
}

# Every GET that returns PHI. Add new ones here. (/v1/health and the workload count return none.)
PHI_GETS = [
    "/v1/office/requests",
    "/v1/office/requests/{request_id}",
    "/v1/office/notifications",
    "/v1/reviewer/queue",
    "/v1/reviewer/requests",
    "/v1/reviewer/requests/{request_id}",
    "/v1/member/requests",
    "/v1/member/requests/{request_id}",
    "/v1/admin/requests",
    "/v1/admin/requests/{request_id}",
    "/v1/admin/requests/{request_id}/audit",
    "/v1/admin/submission-attempts",
]


@pytest.mark.parametrize("path", PHI_GETS)
def test_phi_get_logs_exactly_one_row(path, as_user, seeded):
    rid, p = claimed_request(as_user)  # one decided request, which also creates a notification
    assert decide(as_user, rid, [approve(p["97110"]), approve(p["97140"])]).status_code == 200
    [user] = [u for prefix, u in USER_FOR_PREFIX.items() if path.startswith(prefix)]
    before = seeded.scalar(select(func.max(PhiAccessLog.id))) or 0

    r = as_user(user).get(path.format(request_id=rid))

    assert r.status_code == 200, r.text
    rows = seeded.scalars(select(PhiAccessLog).where(PhiAccessLog.id > before)).all()
    assert [row.route for row in rows] == [path]
