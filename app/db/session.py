from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.config import get_settings

# One engine (connection pool) per process, created at import and disposed on app shutdown.
engine = create_engine(get_settings().DATABASE_URL, pool_pre_ping=True)


def get_db() -> Iterator[Session]:
    """One session per HTTP request, closed (and rolled back if uncommitted) when it ends.

    expire_on_commit=False: services commit, then routes build the response from the same
    objects, so they must stay loaded after the commit.
    """
    with Session(engine, expire_on_commit=False) as session:
        yield session


SessionDep = Annotated[Session, Depends(get_db)]
