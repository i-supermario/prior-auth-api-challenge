"""Guard: every GET that returns PHI writes exactly one phi_access_log row with its route."""

import pytest
from sqlalchemy import func, select

from app.db.models import PhiAccessLog
from app.main import create_app
from tests.test_decide import approve, claimed_request, decide

NOT_PHI = {"/v1/health", "/v1/admin/reviewers/workload"}
USER_FOR_PREFIX = {
    "/v1/provider/": "u_maine_1",
    "/v1/reviewer/": "u_rev_nurse",
    "/v1/member/": "u_alice",
    "/v1/admin/": "u_admin",
}

# From the OpenAPI paths: app.routes nests included routers, the spec lists every operation.
PHI_GETS = sorted(
    path
    for path, operations in create_app().openapi()["paths"].items()
    if "get" in operations and path not in NOT_PHI
)


def test_guard_covers_routes():
    assert len(PHI_GETS) >= 12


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
