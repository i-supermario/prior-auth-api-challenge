from collections.abc import Iterator
from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session

from app.config import get_settings


@lru_cache
def get_engine() -> Engine:
    return create_engine(get_settings().DATABASE_URL, pool_pre_ping=True)


def get_db() -> Iterator[Session]:
    """FastAPI dependency: one session per HTTP request."""
    with Session(get_engine()) as session:
        yield session


def get_attempt_session() -> Iterator[Session]:
    """FastAPI dependency: a second session for submission_attempts.

    It commits on its own, so a rejected attempt is kept even when the main transaction
    rolls back.
    """
    with Session(get_engine()) as session:
        yield session
