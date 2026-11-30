from datetime import UTC, datetime, timedelta

import jwt
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app.api.errors import domain_error_handler
from app.api.middleware import request_context_middleware
from app.auth import CurrentUser, Role, require_role
from app.db.session import get_db
from app.errors import DomainError
from scripts.make_token import make_token

ADMIN_ONLY = Depends(require_role(Role.admin))
OFFICE_ONLY = Depends(require_role(Role.office))


@pytest.fixture
def guarded(seeded):
    """A throwaway app with one admin-only route, sharing the test session."""
    app = FastAPI()
    app.middleware("http")(request_context_middleware)
    app.add_exception_handler(DomainError, domain_error_handler)

    @app.get("/admin-only")
    def admin_only(current_user: CurrentUser = ADMIN_ONLY):
        return {"user_id": current_user.user_id, "practice_id": current_user.practice_id}

    @app.get("/office-only")
    def office_only(current_user: CurrentUser = OFFICE_ONLY):
        return {"user_id": current_user.user_id, "practice_id": current_user.practice_id}

    app.dependency_overrides[get_db] = lambda: seeded
    return TestClient(app)


def bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def test_missing_header_401(guarded):
    r = guarded.get("/admin-only")
    assert r.status_code == 401
    assert r.json()["errors"] == []
    assert r.json()["type"].endswith("UNAUTHENTICATED")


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


def test_wrong_role_403(guarded):
    r = guarded.get("/admin-only", headers=bearer(make_token("u_alice", "member")))
    assert r.status_code == 403
    assert r.json()["type"].endswith("WRONG_ROLE")
