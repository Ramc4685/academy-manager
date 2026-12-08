"""``GET /api/v2/public/directory``: the cross-academy directory (academy picker).

The one public route that is NOT tenant-resolved: it lists academies, so it
must answer the same on every host, including ``academy.courtmastr.com``
(the product host, also a verified BLNO alias) and the host of a suspended
academy. ``TenancyMiddleware`` lets this exact path through without resolving
a tenant (``TENANT_INDEPENDENT_PATHS``) and the route reads no
``request.state`` tenant at all.

Only academies that opted in, are published and are active appear; each row
is the allow-listed ``PublicDirectoryEntryDto``. Rate limited per client IP
(``shared/http/rate_limit.py``) and cacheable for 60 s; the body does not
vary by host.
"""

from __future__ import annotations

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import JSONResponse

from backend.v2.composition.public_page_read import PublicPageRead
from backend.v2.contexts.identity.application.academy_directory import (
    DEFAULT_LIMIT,
    MAX_CURSOR_CHARS,
    MAX_LIMIT,
    MAX_QUERY_CHARS,
    InvalidDirectoryCursor,
    InvalidDirectoryQuery,
)
from backend.v2.interfaces.public.dtos import PublicDirectoryEntryDto, PublicDirectoryPageDto

router = APIRouter()

CACHE_CONTROL = "public, max-age=60"


@router.get(
    "/directory",
    response_model=PublicDirectoryPageDto,
    responses={400: {"description": "The cursor is not one this endpoint issued."}},
)
async def get_public_directory(
    request: Request,
    response: Response,
    q: str | None = Query(default=None, max_length=MAX_QUERY_CHARS),
    limit: int = Query(default=DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
    cursor: str | None = Query(default=None, max_length=MAX_CURSOR_CHARS),
) -> PublicDirectoryPageDto | JSONResponse:
    public_page: PublicPageRead = request.app.state.public_page
    try:
        page = await public_page.list_directory.execute(q=q, cursor=cursor, limit=limit)
    except InvalidDirectoryCursor:
        return JSONResponse(status_code=400, content={"detail": "Invalid cursor"})
    except InvalidDirectoryQuery:
        return JSONResponse(status_code=422, content={"detail": "Invalid search text"})
    response.headers["Cache-Control"] = CACHE_CONTROL
    return PublicDirectoryPageDto(
        items=[
            PublicDirectoryEntryDto(
                slug=e.slug,
                name=e.name,
                logo_url=e.logo_url,
                sport=e.sport,
                city=e.city,
                host=e.host,
            )
            for e in page.items
        ],
        next_cursor=page.next_cursor,
    )
