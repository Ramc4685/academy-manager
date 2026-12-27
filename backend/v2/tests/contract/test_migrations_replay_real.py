"""``run_all_migrations`` must replay onto an already-migrated database.

``local_test_stack.sh seed`` replays every migration after the seed reset. On
a DB that was migrated before, later migrations' redefined indexes used to
collide with earlier ones (Mongo IndexOptionsConflict / IndexKeySpecsConflict).
Real ``mongod`` only; skipped when none is reachable.
"""

from __future__ import annotations

import logging

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from backend.v2.migrations.runner import run_all_migrations
from backend.v2.tests.contract.scratch_database import (
    real_mongo_url,
    scratch_database,
    skip_without_mongod,
)

# Two full replays: ~25s alone, past the global 120s cap under full-suite load.
pytestmark = pytest.mark.timeout(300)


async def _indexes(db) -> dict[str, dict]:
    return {
        name: await db[name].index_information()
        for name in sorted(await db.list_collection_names())
    }


@pytest.mark.asyncio
async def test_replay_twice_matches_a_fresh_replay(caplog) -> None:
    caplog.set_level(logging.WARNING)
    url = real_mongo_url()
    skip_without_mongod(url)
    with scratch_database(url, "replay") as name:
        client: AsyncIOMotorClient = AsyncIOMotorClient(url, serverSelectionTimeoutMS=10_000)
        db = client[name]
        try:
            # The first replay onto an empty database IS the fresh replay; snapshot
            # it rather than paying for a third full replay on a second database.
            await run_all_migrations(db)
            fresh = await _indexes(db)
            await run_all_migrations(db)
            assert await _indexes(db) == fresh
        finally:
            client.close()
