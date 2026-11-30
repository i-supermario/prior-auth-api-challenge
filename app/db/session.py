from collections.abc import Iterator
from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session

from app.config import get_settings


@lru_cache
def get_engine() -> Engine:
    return create_engine(get_settings().DATABASE_URL, pool_pre_ping=True)


def get_db() -> Iterator[Session]:
    """FastAPI dependency: one session per HTTP request.

    expire_on_commit=False: services commit, then routes build the response from the same
    objects, so they must stay loaded after the commit.
    """
    with Session(get_engine(), expire_on_commit=False) as session:
        yield session
