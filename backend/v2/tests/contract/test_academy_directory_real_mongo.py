"""The academy directory read on a real ``mongod`` (Lane A, PR #1261 review).

mongomock answers queries Mongo itself refuses (a NUL byte in a ``$regex``)
and does not run the real regex engine, so the listing filter, the slug
shape filter, the search and pagination are pinned here.
"""

from __future__ import annotations

from typing import Any

import pytest

from backend.v2.contexts.identity.application.academy_directory import (
    InvalidDirectoryQuery,
    ListAcademyDirectory,
)
from backend.v2.contexts.identity.infrastructure.mongo_academy_directory_repo import (
    MongoAcademyDirectoryRepository,
)

BASE = "courtmastr.test"


def _academy(slug: str, name: str, **overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "academy_id": f"acad-{slug}",
        "slug": slug,
        "display_name": name,
        "status": "active",
        "contact_email": f"owner@{slug}.example",
        "public_page": {"directory_listed": True, "published": True},
    }
    row.update(overrides)
    return row


ROWS = [
    _academy("alpha", "Alpha Shuttle Club"),
    _academy("bravo", "Bravo Racquets"),
    _academy("charlie", "Charlie Shuttle Academy"),
    _academy("delta", "Delta Club", public_page={"directory_listed": False, "published": True}),
    _academy("echo", "Echo Club", public_page={"directory_listed": True, "published": False}),
    _academy(
        "fresh",
        "Fresh Club",
        public_page={"directory_listed": True},
        directory_listing_independent=True,
    ),
    _academy("foxtrot", "Foxtrot Club", status="suspended"),
    _academy("golf", "Golf Club", public_page={"published": True}),  # key absent: hidden
    # Legacy slugs: filtered in the query, so they never empty a page.
    _academy("Acad_Legacy", "Legacy Upper Club"),
    _academy("legacy-academy\n", "Legacy Newline Club"),
    _academy("india", "India Shuttle Club"),
]


def _use_case(real_db: Any) -> ListAcademyDirectory:
    return ListAcademyDirectory(MongoAcademyDirectoryRepository(real_db), platform_base_domain=BASE)


@pytest.mark.asyncio
async def test_lists_only_listed_active_slug_shaped_rows(real_db: Any) -> None:
    await real_db["academies"].insert_many([dict(r) for r in ROWS])
    page = await _use_case(real_db).execute(q=None, cursor=None, limit=50)
    assert [e.slug for e in page.items] == ["alpha", "bravo", "charlie", "fresh", "india"]
    assert page.items[0].host == "alpha.courtmastr.test"
    assert page.items[0].city is None
    assert page.next_cursor is None


@pytest.mark.asyncio
async def test_pagination_returns_full_pages_and_visits_each_row_once(real_db: Any) -> None:
    await real_db["academies"].insert_many([dict(r) for r in ROWS])
    use_case = _use_case(real_db)
    seen: list[str] = []
    cursor: str | None = None
    while True:
        page = await use_case.execute(q=None, cursor=cursor, limit=1)
        assert len(page.items) == 1
        seen += [e.slug for e in page.items]
        cursor = page.next_cursor
        if cursor is None:
            break
    assert seen == ["alpha", "bravo", "charlie", "fresh", "india"]


@pytest.mark.asyncio
async def test_search_is_literal_and_case_insensitive(real_db: Any) -> None:
    await real_db["academies"].insert_many([dict(r) for r in ROWS])
    use_case = _use_case(real_db)
    page = await use_case.execute(q="SHUTTLE", cursor=None, limit=50)
    assert [e.slug for e in page.items] == ["alpha", "charlie", "india"]
    assert (await use_case.execute(q=".*", cursor=None, limit=50)).items == []
    # A search never surfaces an unlisted academy.
    assert (await use_case.execute(q="Delta", cursor=None, limit=50)).items == []


@pytest.mark.asyncio
@pytest.mark.parametrize("q", ["\x00", "a\x00b"])
async def test_nul_in_search_is_rejected_before_mongo(real_db: Any, q: str) -> None:
    await real_db["academies"].insert_many([dict(r) for r in ROWS])
    with pytest.raises(InvalidDirectoryQuery):
        await _use_case(real_db).execute(q=q, cursor=None, limit=20)


@pytest.mark.asyncio
async def test_search_finds_a_new_academy_outside_initial_results(real_db: Any) -> None:
    rows = [_academy(f"club-{i:03}", f"Club {i}") for i in range(120)]
    rows.append(
        _academy(
            "z-new",
            "Z Shuttle Academy",
            public_page={"directory_listed": True},
            directory_listing_independent=True,
        )
    )
    await real_db["academies"].insert_many(rows)
    use_case = _use_case(real_db)

    initial = await use_case.execute(q=None, cursor=None, limit=10)
    assert len(initial.items) == 10
    assert initial.next_cursor is not None
    result = await use_case.execute(q="z shuttle", cursor=None, limit=10)
    assert [entry.slug for entry in result.items] == ["z-new"]
