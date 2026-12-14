"""Mongo read for the cross-academy directory (``application/academy_directory.py``).

Deliberately NOT tenant-scoped: it reads the platform-wide ``academies``
collection, the one place where listing academies across tenants is the
point. It returns only listed, active rows and projects only the
fields the directory may show.
"""

from __future__ import annotations

from typing import Any

from motor.motor_asyncio import AsyncIOMotorDatabase

from backend.v2.contexts.identity.application.academy_directory import SLUG_PATTERN

_PROJECTION = {
    "_id": 0,
    "academy_id": 1,
    "slug": 1,
    "display_name": 1,
    "name": 1,
    "logo_url": 1,
    "sport": 1,
    "city": 1,
    "primary_domain": 1,
}


class MongoAcademyDirectoryRepository:
    def __init__(self, db: AsyncIOMotorDatabase[Any]) -> None:
        self._collection = db["academies"]

    async def list_listed(
        self, *, name_pattern: str | None, after_slug: str | None, limit: int
    ) -> list[dict[str, Any]]:
        slug: dict[str, Any] = {"$regex": SLUG_PATTERN}
        if after_slug:
            slug["$gt"] = after_slug
        query: dict[str, Any] = {
            "public_page.directory_listed": True,
            "status": "active",
            "slug": slug,
            # Existing listings were conditional on the class page being published.
            "$or": [
                {"public_page.published": True},
                {"directory_listing_independent": True},
            ],
        }
        if name_pattern:
            # shortcut: unanchored regex scans the listed rows; fine while the
            # directory is small, add a normalised-name index if it grows.
            regex = {"$regex": name_pattern, "$options": "i"}
            query["$and"] = [{"$or": [{"display_name": regex}, {"name": regex}, {"slug": regex}]}]
        cursor = self._collection.find(query, _PROJECTION).sort("slug", 1).limit(limit)
        return [doc async for doc in cursor]
