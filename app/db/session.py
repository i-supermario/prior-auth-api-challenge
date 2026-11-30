from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.config import get_settings

# One engine (connection pool) per process; disposed when the app shuts down.
engine = create_engine(get_settings().DATABASE_URL, pool_pre_ping=True)


def get_db() -> Iterator[Session]:
    """One session per request, closed (rolling back anything uncommitted) when it ends.
    expire_on_commit=False: routes build the response from objects the service committed."""
    with Session(engine, expire_on_commit=False) as session:
        yield session


SessionDep = Annotated[Session, Depends(get_db)]
