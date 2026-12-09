"""Indexes for ``pending_seats`` (pay-first activation, 2026-12-08).

A seat held until the family pays: staff "send payment link" roster adds and
waitlist offer confirmations. One open hold per child and class (the unique
partial index is the race backstop for a double-clicked add), and the sweep
reads open holds per academy.

Index-only and idempotent; no data rewrite.
"""

from __future__ import annotations

from motor.motor_asyncio import AsyncIOMotorDatabase

version = "0251_pending_seats"

_OPEN = ["pending", "activating"]


async def up(db: AsyncIOMotorDatabase) -> None:  # type: ignore[type-arg]
    holds = db["pending_seats"]
    await holds.create_index(
        [("academy_id", 1), ("hold_id", 1)], unique=True, name="pending_seats_id_unique"
    )
    await holds.create_index(
        [("academy_id", 1), ("session_id", 1), ("student_id", 1)],
        unique=True,
        partialFilterExpression={"status": {"$in": _OPEN}},
        name="pending_seats_one_open_per_child_class",
    )
    await holds.create_index(
        [("academy_id", 1), ("status", 1), ("expires_at", 1)], name="pending_seats_open"
    )
    # A checkout payment pays one waitlisted seat's month, once.
    await holds.create_index(
        [("academy_id", 1), ("checkout_payment_id", 1)],
        unique=True,
        partialFilterExpression={"checkout_payment_id": {"$gt": ""}},
        name="pending_seats_checkout_payment_once",
    )
