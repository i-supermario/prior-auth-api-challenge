from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.config import get_settings
from app.main import create_app


@pytest.fixture
def client():
    return TestClient(create_app())


@pytest.fixture(scope="session")
def migrated_engine():
    """Engine for TEST_DATABASE_URL with the schema at `head`. Built once per test run."""
    url = get_settings().TEST_DATABASE_URL
    config = Config(str(Path(__file__).parent.parent / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", url)
    # Start from an empty schema: append-only tables cannot be truncated between runs.
    command.downgrade(config, "base")
    command.upgrade(config, "head")
    engine = create_engine(url)
    yield engine
    engine.dispose()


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
