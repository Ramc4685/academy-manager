"""The cross-academy directory behind the app's academy picker.

``GET /api/v2/public/directory`` (anonymous, tenant-independent). Lists only
academies that opted in (``public_page.directory_listed``), whose public page
is published and whose tenant is servable (``status == "active"``, the same
rule as ``Tenant.is_servable``). Each row is name, logo, sport, city and the
host to open: never ids, contact details or settings.

``host`` is ``<slug>.<platform_base_domain>`` when the platform base domain
is configured (production: ``courtmastr.com``), the tenant host ADR-0007
resolves and the native bridge allows; without it, the academy's
``primary_domain``. A row with no usable host is left out.

Keyset pagination on the unique ``slug``: the cursor is the last slug seen,
base64url-encoded so clients treat it as opaque. Only slug-shaped rows
(``SLUG_PATTERN``) are read, so a legacy slug can neither empty a page nor
leak into a cursor.

``city`` is always null for now: nothing writes ``academies.city`` yet.

Length and limit bounds live on the route's ``Query`` parameters; this use
case only rejects what those cannot express (a non-printable search or
cursor, which Mongo would refuse as an embedded null byte).
"""

from __future__ import annotations

import base64
import binascii
import re
from dataclasses import dataclass
from typing import Any, Final, Protocol

from backend.v2.contexts.identity.application.get_academy_use_case import DEFAULT_ACADEMY_SPORT
from backend.v2.contexts.identity.application.public_academy_profile import (
    http_url_or_none,
    public_name,
)
from backend.v2.contexts.identity.application.public_page_settings import bare_host

DEFAULT_LIMIT: Final = 20
MAX_LIMIT: Final = 50
MAX_QUERY_CHARS: Final = 64
MAX_CURSOR_CHARS: Final = 200
#: Shape of a servable slug, as a Mongo ``$regex`` (the repo filters on it).
#: ``(?!\n)`` because PCRE's ``$`` also matches before a trailing newline.
SLUG_PATTERN: Final = r"^[a-z0-9][a-z0-9-]{0,62}(?!\n)$"
_SLUG: Final = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")


class AcademyDirectoryRepo(Protocol):
    async def list_listed(
        self, *, name_pattern: str | None, after_slug: str | None, limit: int
    ) -> list[dict[str, Any]]:
        """Listed, published, active academies with a ``SLUG_PATTERN`` slug,
        ordered by slug, slug > ``after_slug``, at most ``limit``. ``name_pattern`` is an already
        escaped regex matched case-insensitively against the name or slug."""
        ...


@dataclass(frozen=True)
class DirectoryEntry:
    slug: str
    name: str
    logo_url: str | None
    sport: str
    city: str | None
    host: str


@dataclass(frozen=True)
class DirectoryPage:
    items: list[DirectoryEntry]
    next_cursor: str | None


class InvalidDirectoryCursor(ValueError):
    pass


class InvalidDirectoryQuery(ValueError):
    pass


def encode_cursor(slug: str) -> str:
    return base64.urlsafe_b64encode(slug.encode()).decode().rstrip("=")


def decode_cursor(cursor: str) -> str:
    try:
        slug = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
    except (binascii.Error, UnicodeDecodeError, ValueError) as exc:
        raise InvalidDirectoryCursor(cursor) from exc
    # Only ever compared as a plain string (``slug > cursor``), never parsed.
    if not slug or not slug.isprintable():
        raise InvalidDirectoryCursor(cursor)
    return slug


class ListAcademyDirectory:
    def __init__(self, repo: AcademyDirectoryRepo, *, platform_base_domain: str | None) -> None:
        self._repo = repo
        self._base = (platform_base_domain or "").strip().strip(".").lower() or None

    async def execute(
        self, *, q: str | None, cursor: str | None, limit: int = DEFAULT_LIMIT
    ) -> DirectoryPage:
        text = (q or "").strip()
        if not text.isprintable():
            raise InvalidDirectoryQuery(q)
        after = decode_cursor(cursor) if cursor else None
        # One extra row tells whether another page exists.
        rows = await self._repo.list_listed(
            name_pattern=re.escape(text) if text else None, after_slug=after, limit=limit + 1
        )
        more = len(rows) > limit
        rows = rows[:limit]
        items = [entry for row in rows if (entry := self._entry(row)) is not None]
        last_slug = str(rows[-1].get("slug")) if rows else None
        return DirectoryPage(
            items=items, next_cursor=encode_cursor(last_slug) if more and last_slug else None
        )

    def _entry(self, doc: dict[str, Any]) -> DirectoryEntry | None:
        slug = doc.get("slug")
        if not isinstance(slug, str) or not _SLUG.fullmatch(slug):
            return None
        host = self._host(slug, doc)
        if host is None:
            return None
        academy_id = str(doc.get("academy_id") or "")
        return DirectoryEntry(
            slug=slug,
            name=public_name(doc, academy_id),
            logo_url=http_url_or_none(doc.get("logo_url")),
            sport=_short_text(doc.get("sport")) or DEFAULT_ACADEMY_SPORT,
            city=_short_text(doc.get("city")),
            host=host,
        )

    def _host(self, slug: str, doc: dict[str, Any]) -> str | None:
        if self._base is not None:
            return f"{slug}.{self._base}"
        raw = doc.get("primary_domain")
        return bare_host(raw) if isinstance(raw, str) else None


def _short_text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    return value.strip()[:80] or None
