from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends


def get_now() -> datetime:
    """The only place the current time is read. Tests override this dependency."""
    return datetime.now(UTC)


NowDep = Annotated[datetime, Depends(get_now)]
