from collections.abc import Callable, Sequence
from typing import Any

from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from jeevora.application.views import PageResponse

DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 200


def clamp(page: int, size: int, max_size: int = MAX_PAGE_SIZE) -> tuple[int, int]:
    """Zero-based page and a page size forced into 1..max_size, so no collection can be requested unbounded."""
    return max(page, 0), min(max(size, 1), max_size)


def paginate_query[Row, Item](
    session: Session,
    stmt: Select[Any],
    page: int,
    size: int,
    to_item: Callable[[Row], Item],
    max_size: int = MAX_PAGE_SIZE,
) -> PageResponse[Item]:
    """Runs a count and a bounded page of an ordered statement. The statement must have a stable ORDER BY.

    It must select one entity, with only WHERE filters (no joins or grouping): the count is rebuilt from them.
    """
    page, size = clamp(page, size, max_size)
    # Count from the entity itself, not a wrapped subquery: the organisation filter (infrastructure/tenancy.py)
    # is only applied to ORM entities, so a subquery would count every organisation's rows.
    entity = stmt.column_descriptions[0]["entity"]
    count_stmt = select(func.count()).select_from(entity)
    if stmt.whereclause is not None:
        count_stmt = count_stmt.where(stmt.whereclause)
    total = session.scalar(count_stmt) or 0
    rows = session.scalars(stmt.limit(size).offset(page * size))
    return PageResponse[Item](items=[to_item(r) for r in rows], page=page, size=size, total=total)


def paginate_list[Row, Item](
    rows: Sequence[Row], page: int, size: int, to_item: Callable[[Row], Item], max_size: int = MAX_PAGE_SIZE
) -> PageResponse[Item]:
    """Pages an in-memory sequence (for small directories that are filtered in Python)."""
    page, size = clamp(page, size, max_size)
    window = rows[page * size : (page + 1) * size]
    return PageResponse[Item](items=[to_item(r) for r in window], page=page, size=size, total=len(rows))
