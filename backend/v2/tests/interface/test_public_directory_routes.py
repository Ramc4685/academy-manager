"""``GET /api/v2/public/directory`` over HTTP (academy picker, Lane A).

Real route, real composition, real Mongo repository on mongomock and the
real ``TenancyMiddleware``. The directory is tenant-independent: it must
answer the same on every host, list only listed + active
academies, and carry only the allow-listed fields.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.v2.composition.public_page_read import compose_public_page_read
from backend.v2.contexts.identity.application.academy_directory import (
    ListAcademyDirectory,
    decode_cursor,
    encode_cursor,
)
from backend.v2.tests.fixtures.public_page import HOSTS, OTHER, RIVERSIDE_HOST, build_app

URL = "/api/v2/public/directory"
BASE = "courtmastr.test"
LAKESIDE_HOST = "lakeside-academy.courtmastr.test"
ENTRY_FIELDS = {"slug", "name", "logo_url", "sport", "city", "host"}


def _academy(
    academy_id: str,
    slug: str,
    name: str,
    *,
    listed: bool = True,
    published: bool = True,
    status: str = "active",
    **extra: Any,
) -> dict[str, Any]:
    return {
        "academy_id": academy_id,
        "slug": slug,
        "display_name": name,
        "status": status,
        "contact_email": f"owner@{slug}.example",
        "contact_phone": "+1 555 0100",
        "plan_code": "pro",
        "public_page": {"directory_listed": listed, "published": published},
        **extra,
    }


ROWS = [
    _academy(
        "acad-riverside",
        "riverside-academy",
        "Riverside Shuttle Club",
        logo_url="https://cdn.example/r.png",
        sport="badminton",
        city="Riverside",
    ),
    _academy("acad-lakeside", "lakeside-academy", "Lakeside Racquet Club"),
    _academy("acad-hidden", "hidden-academy", "Hidden Club", listed=False),
    _academy("acad-draft", "draft-academy", "Draft Club", published=False),
    _academy(
        "acad-fresh",
        "fresh-academy",
        "Fresh Club",
        published=False,
        directory_listing_independent=True,
    ),
    _academy("acad-paused", "paused-academy", "Paused Club", status="suspended"),
    _academy("acad-new", "new-academy", "Brand New Club", status="provisioning"),
    # Listed key missing: the default is hidden.
    {
        "academy_id": "acad-legacy",
        "slug": "legacy-academy",
        "display_name": "Legacy Club",
        "status": "active",
        "public_page": {"published": True},
    },
    _academy("acad-dot", "dot-academy", "A.B (Club)+"),
]


def _db(rows: list[dict[str, Any]] = ROWS) -> Any:
    mongomock_motor = pytest.importorskip("mongomock_motor")
    db = mongomock_motor.AsyncMongoMockClient()["public-directory"]
    asyncio.run(db["academies"].insert_many([dict(r) for r in rows]))
    return db


def _app(db: Any, **kwargs: Any) -> Any:
    app = build_app(db, **kwargs)
    app.state.public_page = compose_public_page_read(db, platform_base_domain=BASE)
    return app


def _get(app: Any, host: str = RIVERSIDE_HOST, **params: Any) -> Any:
    return TestClient(app).get(URL, headers={"host": host}, params=params)


def _slugs(body: dict[str, Any]) -> list[str]:
    return [item["slug"] for item in body["items"]]


def test_lists_only_listed_active_academies() -> None:
    response = _get(_app(_db()))
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "public, max-age=60"
    body = response.json()
    assert _slugs(body) == ["dot-academy", "fresh-academy", "lakeside-academy", "riverside-academy"]
    assert body["next_cursor"] is None
    riverside = body["items"][-1]
    assert riverside == {
        "slug": "riverside-academy",
        "name": "Riverside Shuttle Club",
        "logo_url": "https://cdn.example/r.png",
        "sport": "badminton",
        "city": "Riverside",
        "host": "riverside-academy.courtmastr.test",
    }


def test_response_carries_only_the_allow_listed_fields() -> None:
    response = _get(_app(_db()))
    body = response.json()
    assert set(body) == {"items", "next_cursor"}
    for item in body["items"]:
        assert set(item) == ENTRY_FIELDS
    raw = response.text
    for secret in ("acad-", "owner@", "555 0100", "pro", "active", "directory_listed"):
        assert secret not in raw, secret


@pytest.mark.parametrize(
    "host",
    [RIVERSIDE_HOST, LAKESIDE_HOST, "academy.courtmastr.test", "unknown.example"],
)
def test_same_answer_on_every_host(host: str) -> None:
    app = _app(_db())
    baseline = _get(app).json()
    response = _get(app, host=host)
    assert response.status_code == 200, response.text
    assert response.json() == baseline


def test_host_of_a_suspended_tenant_still_gets_the_directory() -> None:
    async def lakeside_suspended(academy_id: str) -> tuple[bool, str | None]:
        return (academy_id != OTHER, None if academy_id != OTHER else "tenant_status_suspended")

    app = _app(_db(), check_tenant_servable=lakeside_suspended)
    response = _get(app, host=LAKESIDE_HOST)
    assert response.status_code == 200, response.text
    # The tenant gate still applies to every other public route on that host.
    assert (
        TestClient(app).get("/api/v2/public/academy", headers={"host": LAKESIDE_HOST}).status_code
        == 404
    )


def test_single_academy_mode_does_not_tie_the_directory_to_the_primary() -> None:
    app = _app(_db(), tenancy_mode="single_academy", primary_academy_id="acad-riverside")
    response = _get(app, host=LAKESIDE_HOST)
    assert response.status_code == 200, response.text
    assert "lakeside-academy" in _slugs(response.json())


def test_anonymous_and_a_bearer_token_is_ignored() -> None:
    calls: list[str] = []

    async def resolver(request: Any) -> str | None:
        calls.append(request.url.path)
        return HOSTS.get(request.headers.get("host", ""))

    app = _app(_db(), resolve_tenant=resolver)
    response = TestClient(app).get(
        URL, headers={"host": RIVERSIDE_HOST, "authorization": "Bearer not-a-real-token"}
    )
    assert response.status_code == 200, response.text
    assert calls == []  # never resolved a tenant


def test_pagination_walks_every_listed_academy_once() -> None:
    rows = [_academy(f"acad-{i:02d}", f"club-{i:02d}", f"Club {i:02d}") for i in range(7)]
    app = _app(_db(rows))
    seen: list[str] = []
    cursor: str | None = None
    pages = 0
    while True:
        params: dict[str, Any] = {"limit": 3}
        if cursor:
            params["cursor"] = cursor
        body = _get(app, **params).json()
        seen.extend(_slugs(body))
        pages += 1
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert pages == 3
    assert seen == [f"club-{i:02d}" for i in range(7)]


@pytest.mark.parametrize("limit", [0, 51, -1])
def test_limit_is_capped(limit: int) -> None:
    assert _get(_app(_db()), limit=limit).status_code == 422


def test_bad_cursor_is_400() -> None:
    response = _get(_app(_db()), cursor="!!!not-base64!!!")
    assert response.status_code == 400


def test_query_is_case_insensitive_substring_on_name() -> None:
    app = _app(_db())
    assert _slugs(_get(app, q="shuttle").json()) == ["riverside-academy"]
    assert _slugs(_get(app, q="RACQUET").json()) == ["lakeside-academy"]
    # Unlisted academies never match, even by exact name.
    assert _slugs(_get(app, q="Hidden Club").json()) == []


@pytest.mark.parametrize("q", [".*", "(", "A.B", "+", "[a-z]", "\\"])
def test_query_regex_metacharacters_are_literal(q: str) -> None:
    response = _get(_app(_db()), q=q)
    assert response.status_code == 200, response.text
    slugs = _slugs(response.json())
    if q in {"A.B", "(", "+"}:
        assert slugs == ["dot-academy"]
    else:
        assert slugs == []


def test_query_length_is_capped() -> None:
    assert _get(_app(_db()), q="x" * 65).status_code == 422


@pytest.mark.parametrize("q", ["\x00", "a\x00b", "a\tb"])
def test_non_printable_query_is_422_not_a_mongo_error(q: str) -> None:
    response = _get(_app(_db()), q=q)
    assert response.status_code == 422
    assert response.json() == {"detail": "Invalid search text"}


def test_cursor_length_is_capped() -> None:
    assert _get(_app(_db()), cursor="A" * 201).status_code == 422


def test_legacy_slug_rows_never_appear() -> None:
    rows = [
        _academy("acad-a", "alpha", "Alpha"),
        _academy("acad-legacy-id", "Acad_Legacy_ID", "Legacy Id Slug"),
        _academy("acad-b", "beta", "Beta"),
    ]
    body = _get(_app(_db(rows)), limit=1).json()
    assert _slugs(body) == ["alpha"]
    second = _get(_app(_db(rows)), limit=1, cursor=body["next_cursor"]).json()
    assert _slugs(second) == ["beta"] and second["next_cursor"] is None


def test_host_falls_back_to_primary_domain_without_a_base_domain() -> None:
    rows = [
        _academy("acad-a", "alpha", "Alpha", primary_domain="Alpha.Example."),
        _academy("acad-b", "beta", "Beta", primary_domain="https://evil.example/path"),
        _academy("acad-c", "gamma", "Gamma"),
    ]
    app = build_app(_db(rows))  # compose_public_page_read(db): no base domain
    body = _get(app).json()
    assert [(i["slug"], i["host"]) for i in body["items"]] == [("alpha", "alpha.example")]


def test_cursor_round_trip() -> None:
    assert decode_cursor(encode_cursor("blno-academy")) == "blno-academy"


async def test_use_case_escapes_query_and_asks_for_one_extra_row() -> None:
    seen: dict[str, Any] = {}

    class _Repo:
        async def list_listed(
            self, *, name_pattern: str | None, after_slug: str | None, limit: int
        ) -> list[dict[str, Any]]:
            seen.update(name_pattern=name_pattern, after_slug=after_slug, limit=limit)
            return []

    use_case = ListAcademyDirectory(_Repo(), platform_base_domain=BASE)
    await use_case.execute(q="  a.b*  ", cursor=None, limit=20)
    assert seen == {"name_pattern": r"a\.b\*", "after_slug": None, "limit": 21}
