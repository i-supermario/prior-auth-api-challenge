from datetime import UTC, date, datetime, timedelta

import jwt
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.auth import Principal, Role, require_role
from app.config import get_settings
from app.db.models import Coverage, Member
from app.db.session import get_db
from app.errors import DomainError
from app.main import domain_error_handler, request_context_middleware
from scripts.make_token import make_token
from scripts.seed import seed

ADMIN_ONLY = Depends(require_role(Role.admin))
OFFICE_ONLY = Depends(require_role(Role.provider_office))


@pytest.fixture
def guarded(seeded):
    """A throwaway app with one admin-only route, sharing the test session."""
    app = FastAPI()
    app.middleware("http")(request_context_middleware)
    app.add_exception_handler(DomainError, domain_error_handler)

    @app.get("/admin-only")
    def admin_only(principal: Principal = ADMIN_ONLY):
        return {"user_id": principal.user_id, "practice_id": principal.practice_id}

    @app.get("/office-only")
    def office_only(principal: Principal = OFFICE_ONLY):
        return {"user_id": principal.user_id, "practice_id": principal.practice_id}

    app.dependency_overrides[get_db] = lambda: seeded
    return TestClient(app)


def bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def test_valid_token_yields_principal(guarded):
    r = guarded.get("/office-only", headers=bearer(make_token("u_maine_1", "provider_office")))
    assert r.status_code == 200
    assert r.json() == {"user_id": "u_maine_1", "practice_id": "prac_maine"}


def test_missing_header_401(guarded):
    r = guarded.get("/admin-only")
    assert r.status_code == 401
    assert r.json()["errors"] == []
    assert r.json()["type"].endswith("UNAUTHENTICATED")


def test_malformed_header_401(guarded):
    r = guarded.get("/admin-only", headers={"Authorization": "Token abc"})
    assert r.status_code == 401


def test_expired_token_401(guarded):
    token = make_token("u_admin", "admin", hours=-1)
    r = guarded.get("/admin-only", headers=bearer(token))
    assert r.status_code == 401


def test_bad_signature_401(guarded):
    claims = {"sub": "u_admin", "role": "admin", "exp": datetime.now(UTC) + timedelta(hours=1)}
    token = jwt.encode(
        claims, "a-different-secret-that-is-long-enough-for-hs256", algorithm="HS256"
    )
    r = guarded.get("/admin-only", headers=bearer(token))
    assert r.status_code == 401


def test_token_without_exp_401(guarded):
    token = jwt.encode({"sub": "u_admin", "role": "admin"}, get_settings().JWT_SECRET, "HS256")
    r = guarded.get("/admin-only", headers=bearer(token))
    assert r.status_code == 401


def test_unknown_user_401(guarded):
    r = guarded.get("/admin-only", headers=bearer(make_token("u_nobody", "admin")))
    assert r.status_code == 401


def test_role_mismatch_with_db_401(guarded):
    r = guarded.get("/admin-only", headers=bearer(make_token("u_alice", "admin")))
    assert r.status_code == 401


def test_wrong_role_403(guarded):
    r = guarded.get("/admin-only", headers=bearer(make_token("u_alice", "member")))
    assert r.status_code == 403
    assert r.json()["type"].endswith("WRONG_ROLE")


def test_seed_is_idempotent(db):
    seed(db, date(2026, 11, 25))
    seed(db, date(2026, 11, 25))
    assert db.scalar(select(func.count()).select_from(Member)) == 6


def test_reseeding_later_day_refreshes_coverage(db):
    seed(db, date(2026, 11, 25))
    seed(db, date(2026, 12, 25))
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(Coverage)) == 5
    assert db.get(Coverage, "cov_bob").end_date == date(2027, 1, 24)


def test_as_user_fixture_authenticates(as_user):
    # Real app, no admin route yet: an authenticated call to health still works.
    assert as_user("u_alice").get("/v1/health").status_code == 200
