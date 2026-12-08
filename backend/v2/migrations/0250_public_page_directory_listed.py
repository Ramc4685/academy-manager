"""Backfill ``public_page.directory_listed`` for the academy directory.

The academy picker (``GET /api/v2/public/directory``) lists only academies
whose ``public_page.directory_listed`` is true. Owner decision 2026-12-07:
the Demo Academy and BLNO are listed; every other academy is hidden until
its owner opts in.

``acad_demo_academy`` (Demo) and ``acad_blno_badminton`` (production BLNO)
get ``true``; the local seeds set it themselves. Every other academy is left
alone: an absent key already reads as false.

Only rows that do not carry the key yet are touched, so a re-run never
overrides a choice an owner has made since. A row whose ``public_page`` is
not a subdocument (null, a hand edit) cannot take a dotted ``$set`` and is
skipped. No index: the directory
query is a small scan of the ``academies`` collection.
"""

from __future__ import annotations

import logging
from typing import Any

from motor.motor_asyncio import AsyncIOMotorDatabase

version = "0250_public_page_directory_listed"

log = logging.getLogger(__name__)

LISTED_ACADEMY_IDS: tuple[str, ...] = ("acad_demo_academy", "acad_blno_badminton")
_FIELD = "public_page.directory_listed"
_SETTABLE = {
    _FIELD: {"$exists": False},
    "$or": [{"public_page": {"$exists": False}}, {"public_page": {"$type": "object"}}],
}


async def up(db: AsyncIOMotorDatabase[Any]) -> None:
    academies = db["academies"]
    listed = await academies.update_many(
        {**_SETTABLE, "academy_id": {"$in": list(LISTED_ACADEMY_IDS)}},
        {"$set": {_FIELD: True}},
    )
    log.info("0250: directory_listed true on %d academies", listed.modified_count)
