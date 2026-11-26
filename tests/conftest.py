import os

# Before any app import: JWT_SECRET has no default. Same value as .env.example.
os.environ.setdefault("JWT_SECRET", "dev-only-change-me-not-for-production-use")

from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.clock import get_now
from app.config import get_settings
from app.db.models import User
from app.db.session import get_attempt_session, get_db
from app.main import create_app
from scripts.make_token import make_token
from scripts.seed import seed


@pytest.fixture
def client():
    return TestClient(create_app())


def reset_schema() -> None:
    """Drop and rebuild the test schema: append-only tables cannot be truncated."""
    config = Config(str(Path(__file__).parent.parent / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", get_settings().TEST_DATABASE_URL)
    command.downgrade(config, "base")
    command.upgrade(config, "head")


@pytest.fixture(scope="session")
def migrated_engine():
    """Engine for TEST_DATABASE_URL with the schema at `head`. Built once per test run."""
    reset_schema()
    engine = create_engine(get_settings().TEST_DATABASE_URL)
    yield engine
    engine.dispose()


@pytest.fixture
def committing_engine(migrated_engine):
    """For tests that must really commit. Rebuilds the schema afterwards so later tests
    don't see the committed rows."""
    yield migrated_engine
    migrated_engine.dispose()  # drop pooled connections before DROP TABLE
    reset_schema()


@pytest.fixture
def db(migrated_engine):
    """A Session whose work is rolled back after the test.

    The outer transaction is never committed; session.commit() only releases a savepoint.
    """
    connection = migrated_engine.connect()
    outer = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    yield session
    session.close()
    outer.rollback()
    connection.close()


@pytest.fixture
def seeded(db):
    seed(db, date(2026, 11, 25))
    # Releases the savepoint only (see `db`), so a handler's rollback keeps the seed rows.
    db.commit()
    return db


class FrozenNow:
    """Tests can change `.value` mid-test; the get_now override returns the current value."""

    def __init__(self):
        self.value = datetime(2026, 11, 25, 18, 0, tzinfo=UTC)


@pytest.fixture
def frozen_now():
    return FrozenNow()


@pytest.fixture
def as_user(seeded, frozen_now):
    """Factory: as_user("u_alice") -> TestClient sending that user's bearer token."""
    app = create_app()
    app.dependency_overrides[get_db] = lambda: seeded
    app.dependency_overrides[get_attempt_session] = lambda: seeded
    app.dependency_overrides[get_now] = lambda: frozen_now.value

    def make(user_id: str) -> TestClient:
        role = seeded.get(User, user_id).role
        token = make_token(user_id, role)
        return TestClient(app, headers={"Authorization": f"Bearer {token}"})

    return make
