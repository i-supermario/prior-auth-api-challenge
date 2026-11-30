from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Query


@dataclass(frozen=True)
class Page:
    limit: int
    offset: int


def get_page(limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0)) -> Page:
    """`?limit=&offset=` paging, the same on every list endpoint."""
    return Page(limit=limit, offset=offset)


PageDep = Annotated[Page, Depends(get_page)]
