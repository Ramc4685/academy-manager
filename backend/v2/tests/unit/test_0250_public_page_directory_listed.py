"""Migration 0250: Demo and BLNO are listed in the directory; every other row is untouched."""

from __future__ import annotations

import importlib

import mongomock_motor

MIGRATION = "backend.v2.migrations.0250_public_page_directory_listed"


async def test_backfill_lists_demo_and_blno_and_leaves_the_rest() -> None:
    db = mongomock_motor.AsyncMongoMockClient()["test"]
    await db.academies.insert_many(
        [
            {"academy_id": "acad_demo_academy"},
            {"academy_id": "acad_blno_badminton", "public_page": {"published": True}},
            {"academy_id": "blno", "public_page": {}},  # local seed: sets it itself
            {"academy_id": "acad-other", "public_page": {"published": True}},
            {"academy_id": "acad-fresh"},
            # An owner already chose: never overridden, either way.
            {"academy_id": "acad-opted-in", "public_page": {"directory_listed": True}},
            {"academy_id": "blno-twin", "public_page": {"directory_listed": False}},
            # Not a subdocument: skipped.
            {"academy_id": "acad-null", "public_page": None},
        ]
    )
    migration = importlib.import_module(MIGRATION)
    await migration.up(db)
    await migration.up(db)  # idempotent

    pages = {d["academy_id"]: d.get("public_page") async for d in db.academies.find()}
    assert pages == {
        "acad_demo_academy": {"directory_listed": True},
        "acad_blno_badminton": {"published": True, "directory_listed": True},
        "blno": {},
        "acad-other": {"published": True},
        "acad-fresh": None,
        "acad-opted-in": {"directory_listed": True},
        "blno-twin": {"directory_listed": False},
        "acad-null": None,
    }
