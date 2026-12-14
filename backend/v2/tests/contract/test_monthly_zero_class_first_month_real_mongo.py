"""A staff-added first month with nothing scheduled is left unbilled, not frozen at $0.

Staff roster adds ("send payment link", "enroll free") price the first month
through ``resolve_monthly_charge``, the monthly run's own pricing. When the
class had no date in that month it used to persist a CONSUMED
``FIRST_MONTH_PRORATION`` snapshot at 0/0 and $0, and every later run replayed
it, so the month stayed free even after staff fixed the schedule.

Real mongod: whether a month has classes comes from the template synthesis and
its date bounds in ``MongoPaymentRepository``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from backend.v2.contexts.billing.application.use_cases.admin_payment_ops import (
    NewEnrollmentScope,
)
from backend.v2.contexts.billing.infrastructure.mongo_billing_ledger_repo import (
    MongoBillingLedgerRepository,
)
from backend.v2.contexts.billing.infrastructure.mongo_enrollment_billing_target import (
    MongoEnrollmentBillingTargetReader,
)
from backend.v2.contexts.billing.infrastructure.mongo_payment_repo import MongoPaymentRepository

pytestmark = pytest.mark.asyncio

ACAD = "test-academy"
PERIOD = "2026-12"
PRICE = 10_000
#: Wednesday Dec 2, noon Chicago: the 8th, 15th, 22nd and 29th are left, a full month.
JOINED = datetime(2026, 12, 2, 18, tzinfo=UTC)
RUN_AT = datetime(2026, 12, 3, 18, tzinfo=UTC)
#: The term was never extended into December.
ENDS_IN_NOVEMBER = "2026-11-24"


async def _seed_class(db: Any, session_id: str, *, end_date: str, price: int = PRICE) -> None:
    if await db["academies"].count_documents({"academy_id": ACAD}) == 0:
        await db["academies"].insert_one(
            {"academy_id": ACAD, "display_name": "Test", "timezone": "America/Chicago"}
        )
    await db["sessions"].insert_one(
        {
            "academy_id": ACAD,
            "session_id": session_id,
            "title": session_id,
            "monthly_price_cents": price,
            "days_of_week": ["Tue"],
            "start_time": "17:00",
            "end_time": "18:00",
            "start_date": "2026-09-01",
            "end_date": end_date,
            "status": "active",
            "timezone": "America/Chicago",
        }
    )


async def _enroll(db: Any, enrollment_id: str, session_id: str) -> None:
    await db["students"].insert_one(
        {
            "academy_id": ACAD,
            "student_id": f"kid-{enrollment_id}",
            "parent_id": f"parent-{enrollment_id}",
            "full_name": f"Kid {enrollment_id}",
        }
    )
    await db["enrollments"].insert_one(
        {
            "academy_id": ACAD,
            "enrollment_id": enrollment_id,
            "student_id": f"kid-{enrollment_id}",
            "session_id": session_id,
            "parent_id": f"parent-{enrollment_id}",
            "status": "active",
            "created_at": JOINED,
            "enrolled_at": JOINED,
        }
    )


async def _run(db: Any) -> Any:
    repo = MongoPaymentRepository(
        db, clock=lambda: RUN_AT, ledger_repo=MongoBillingLedgerRepository(db)
    )
    return await repo.generate_monthly_payments(PERIOD, scope=NewEnrollmentScope())


async def _tuition_totals(db: Any, enrollment_id: str) -> list[int]:
    return [
        int(doc["total_cents"])
        async for doc in db["invoices"].find(
            {"academy_id": ACAD, "enrollment_id": enrollment_id, "period": PERIOD}
        )
    ]


async def _first_month_snapshots(db: Any, enrollment_id: str) -> list[dict[str, Any]]:
    return [
        doc
        async for doc in db["billing_calculation_snapshots"].find(
            {
                "academy_id": ACAD,
                "enrollment_id": enrollment_id,
                "calculation_type": "FIRST_MONTH_PRORATION",
            }
        )
    ]


async def test_an_empty_first_month_is_not_frozen_and_the_rest_are_billed(real_db, acad) -> None:
    await _seed_class(real_db, "no-dec", end_date=ENDS_IN_NOVEMBER)
    await _seed_class(real_db, "full", end_date="2027-06-30")
    await _enroll(real_db, "enr-empty", "no-dec")
    await _enroll(real_db, "enr-ok", "full")

    result = await _run(real_db)

    # One class with no schedule never stops the academy's run.
    assert result.created == 1
    assert result.failed_rows == 0
    assert await _tuition_totals(real_db, "enr-ok") == [PRICE]
    assert await _tuition_totals(real_db, "enr-empty") == []
    assert await _first_month_snapshots(real_db, "enr-empty") == []


async def test_fixing_the_schedule_prices_the_month_on_the_next_run(real_db, acad) -> None:
    await _seed_class(real_db, "no-dec", end_date=ENDS_IN_NOVEMBER)
    await _enroll(real_db, "enr-empty", "no-dec")
    await _run(real_db)

    await real_db["sessions"].update_one(
        {"session_id": "no-dec"}, {"$set": {"end_date": "2027-06-30"}}
    )
    result = await _run(real_db)

    assert result.created == 1
    assert await _tuition_totals(real_db, "enr-empty") == [PRICE]
    [snapshot] = await _first_month_snapshots(real_db, "enr-empty")
    assert snapshot["proration_ratio"] == "4/4"


async def test_a_zero_ratio_snapshot_frozen_by_an_older_run_is_repriced(real_db, acad) -> None:
    """Rows already in production: the 0/0 snapshot is not replayed as the price."""
    await _seed_class(real_db, "fixed", end_date="2027-06-30")
    await _enroll(real_db, "enr-stale", "fixed")
    await real_db["billing_calculation_snapshots"].insert_one(
        {
            "academy_id": ACAD,
            "snapshot_id": "snap-stale",
            "enrollment_id": "enr-stale",
            "session_id": "fixed",
            "student_id": "kid-enr-stale",
            "status": "CONSUMED",
            "calculation_type": "FIRST_MONTH_PRORATION",
            "billing_period_label": PERIOD,
            "monthly_price_cents": PRICE,
            "discount_cents": 0,
            "total_eligible_classes": 0,
            "billable_remaining_classes": 0,
            "proration_ratio": "0/0",
            "final_amount_cents": 0,
            "calculated_at": JOINED,
        }
    )

    result = await _run(real_db)

    assert result.created == 1
    assert await _tuition_totals(real_db, "enr-stale") == [PRICE]


async def test_a_genuinely_free_class_stays_free(real_db, acad) -> None:
    await _seed_class(real_db, "free", end_date="2027-06-30", price=0)
    await _enroll(real_db, "enr-free", "free")

    first = await _run(real_db)
    second = await _run(real_db)

    assert first.created == 0 and second.created == 0
    assert await _tuition_totals(real_db, "enr-free") == []
    # Priced once with its classes counted, at $0, and that price holds.
    [snapshot] = await _first_month_snapshots(real_db, "enr-free")
    assert snapshot["proration_ratio"] == "4/4"
    assert snapshot["final_amount_cents"] == 0


async def test_a_staff_roster_add_prices_an_empty_month_without_storing_anything(
    real_db, acad
) -> None:
    """The pay-first hold's pricing call: $0 is "nothing due", and nothing is frozen."""
    await _seed_class(real_db, "no-dec", end_date=ENDS_IN_NOVEMBER)
    reader = MongoEnrollmentBillingTargetReader(real_db, clock=lambda: RUN_AT)

    target = await reader.load_unsaved(
        enrollment_id="enr-held",
        session_id="no-dec",
        student_id="kid-held",
        parent_id="parent-held",
        joined_at=JOINED,
        period=PERIOD,
    )

    assert target.monthly_price_cents == 0
    assert await _first_month_snapshots(real_db, "enr-held") == []
