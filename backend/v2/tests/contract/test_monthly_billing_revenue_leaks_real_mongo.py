"""Monthly invoice generation revenue leaks (review 2026-12-08), on a real mongod.

G2: a first month is counted from the join date, not from when the run happens.
G3: a gear-only invoice does not stop tuition; a blank draft does not hide the
    row from the unbilled count.
G4: one bad enrollment row is counted and logged, not fatal to the run.
G5: a row resumed (or back from hold) after the month was skipped is billed
    for the rest of the month by the daily sweep.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from backend.v2.contexts.billing.application.use_cases.admin_payment_ops import (
    NewEnrollmentScope,
)
from backend.v2.contexts.billing.infrastructure import mongo_monthly_billing
from backend.v2.contexts.billing.infrastructure.mongo_billing_ledger_repo import (
    MongoBillingLedgerRepository,
)
from backend.v2.contexts.billing.infrastructure.mongo_monthly_billing import (
    MongoMonthlyBillingGenerator,
)
from backend.v2.contexts.billing.infrastructure.mongo_payment_repo import MongoPaymentRepository

pytestmark = pytest.mark.asyncio

ACAD = "test-academy"
PERIOD = "2026-12"
#: December 2026 has five Tuesdays (1, 8, 15, 22, 29), billed as four.
PRICE = 10_000
BILLING_DAY = datetime(2026, 12, 1, 15, tzinfo=UTC)
#: Noon in Chicago, Wednesday Dec 16: the 22nd and 29th are left (2/4).
MID_MONTH = datetime(2026, 12, 16, 18, tzinfo=UTC)
LONG_AGO = datetime(2026, 1, 1, tzinfo=UTC)


async def _seed(db: Any) -> None:
    await db["academies"].insert_one(
        {"academy_id": ACAD, "display_name": "Test", "timezone": "America/Chicago"}
    )
    await db["sessions"].insert_one(
        {
            "academy_id": ACAD,
            "session_id": "sess-1",
            "title": "Juniors",
            "monthly_price_cents": PRICE,
            "days_of_week": ["Tue"],
            "start_time": "17:00",
            "end_time": "18:00",
            "start_date": "2026-01-01",
            "end_date": "2027-12-31",
            "status": "active",
            "timezone": "America/Chicago",
        }
    )


async def _enroll(db: Any, enrollment_id: str, **fields: Any) -> None:
    student_id = f"kid-{enrollment_id}"
    await db["students"].insert_one(
        {
            "academy_id": ACAD,
            "student_id": student_id,
            "parent_id": f"parent-{enrollment_id}",
            "full_name": f"Kid {enrollment_id}",
        }
    )
    await db["enrollments"].insert_one(
        {
            "academy_id": ACAD,
            "enrollment_id": enrollment_id,
            "student_id": student_id,
            "session_id": "sess-1",
            "parent_id": f"parent-{enrollment_id}",
            "status": "active",
            **fields,
        }
    )


def _repo(db: Any, at: datetime) -> MongoPaymentRepository:
    return MongoPaymentRepository(
        db, clock=lambda: at, ledger_repo=MongoBillingLedgerRepository(db)
    )


async def _tuition_totals(db: Any, enrollment_id: str) -> list[int]:
    return [
        int(doc["total_cents"])
        async for doc in db["invoices"].find(
            {
                "academy_id": ACAD,
                "enrollment_id": enrollment_id,
                "period": PERIOD,
                "invoice_id": {"$regex": "^inv-monthly-"},
            }
        )
    ]


async def _hand_invoice(db: Any, enrollment_id: str, *, lines: list[tuple[str, int]]) -> None:
    total = sum(amount for _, amount in lines)
    invoice_id = f"inv-hand-{enrollment_id}"
    await db["invoices"].insert_one(
        {
            "academy_id": ACAD,
            "invoice_id": invoice_id,
            "parent_id": f"parent-{enrollment_id}",
            "student_id": f"kid-{enrollment_id}",
            "enrollment_id": enrollment_id,
            "period": PERIOD,
            "status": "draft",
            "subtotal_cents": total,
            "discount_cents": 0,
            "total_cents": total,
            "balance_due_cents": total,
            "currency": "usd",
            "created_at": BILLING_DAY,
            "updated_at": BILLING_DAY,
        }
    )
    for index, (line_type, amount) in enumerate(lines):
        await db["invoice_lines"].insert_one(
            {
                "academy_id": ACAD,
                "invoice_id": invoice_id,
                "line_id": f"line-{invoice_id}-{index}",
                "line_type": line_type,
                "description": line_type,
                "quantity": 1,
                "unit_amount_cents": amount,
                "amount_cents": amount,
                "created_at": BILLING_DAY,
            }
        )


# --- G2 -----------------------------------------------------------------------


async def test_a_join_is_billed_from_the_join_date_whatever_day_the_run_is(real_db, acad) -> None:
    """Joined Wednesday Dec 2: the 8th, 15th, 22nd and 29th are owed, a full
    month. A sweep on the 30th used to bill $0 (every class was behind it)."""
    await _seed(real_db)
    joined = datetime(2026, 12, 2, 18, tzinfo=UTC)
    await _enroll(real_db, "enr-dec2", created_at=joined, enrolled_at=joined)

    late = datetime(2026, 12, 30, 18, tzinfo=UTC)
    result = await _repo(real_db, late).generate_monthly_payments(
        PERIOD, scope=NewEnrollmentScope()
    )

    assert result.created == 1
    assert await _tuition_totals(real_db, "enr-dec2") == [PRICE]


# --- G3 -----------------------------------------------------------------------


async def test_a_gear_only_invoice_does_not_stop_tuition(real_db, acad) -> None:
    await _seed(real_db)
    await _enroll(real_db, "enr-gear", billing_start_at=LONG_AGO, created_at=LONG_AGO)
    await _hand_invoice(real_db, "enr-gear", lines=[("equipment", 2_500)])
    generator = MongoMonthlyBillingGenerator(_repo(real_db, BILLING_DAY))

    assert await generator.count_unbilled_enrollments(PERIOD) == 1
    result = await _repo(real_db, BILLING_DAY).generate_monthly_payments(PERIOD)

    assert result.created == 1
    assert await _tuition_totals(real_db, "enr-gear") == [PRICE]
    assert await generator.count_unbilled_enrollments(PERIOD) == 0


async def test_a_blank_draft_holds_the_month_but_still_shows_as_unbilled(real_db, acad) -> None:
    """#723 kept: an admin opened the draft to fill in, so the run does not bill
    the month on top of it. G3: the dashboard still counts the row unbilled,
    so a draft left blank is seen."""
    await _seed(real_db)
    await _enroll(real_db, "enr-blank", billing_start_at=LONG_AGO, created_at=LONG_AGO)
    await _hand_invoice(real_db, "enr-blank", lines=[])
    generator = MongoMonthlyBillingGenerator(_repo(real_db, BILLING_DAY))

    result = await _repo(real_db, BILLING_DAY).generate_monthly_payments(PERIOD)

    assert result.created == 0
    assert await _tuition_totals(real_db, "enr-blank") == []
    assert await generator.count_unbilled_enrollments(PERIOD) == 1


async def test_a_real_tuition_invoice_still_blocks_a_second_one(real_db, acad) -> None:
    await _seed(real_db)
    await _enroll(real_db, "enr-hand", billing_start_at=LONG_AGO, created_at=LONG_AGO)
    await _hand_invoice(real_db, "enr-hand", lines=[("tuition", PRICE), ("equipment", 2_500)])

    result = await _repo(real_db, BILLING_DAY).generate_monthly_payments(PERIOD)

    assert result.created == 0
    assert await _tuition_totals(real_db, "enr-hand") == []


# --- G4 -----------------------------------------------------------------------


async def test_one_bad_row_is_counted_and_the_rest_are_billed(
    real_db, acad, monkeypatch, caplog
) -> None:
    await _seed(real_db)
    await _enroll(real_db, "enr-a", billing_start_at=LONG_AGO, created_at=LONG_AGO)
    await _enroll(
        real_db, "enr-bad", billing_start_at=LONG_AGO, created_at=datetime(2026, 1, 2, tzinfo=UTC)
    )
    await _enroll(
        real_db, "enr-c", billing_start_at=LONG_AGO, created_at=datetime(2026, 1, 3, tzinfo=UTC)
    )
    real_charge = mongo_monthly_billing.resolve_monthly_charge

    async def _charge(**kwargs: Any) -> Any:
        if kwargs["enrollment"]["enrollment_id"] == "enr-bad":
            raise ValueError("unreadable session")
        return await real_charge(**kwargs)

    monkeypatch.setattr(mongo_monthly_billing, "resolve_monthly_charge", _charge)

    result = await _repo(real_db, BILLING_DAY).generate_monthly_payments(PERIOD)

    assert result.created == 2
    assert result.failed_rows == 1
    assert await _tuition_totals(real_db, "enr-c") == [PRICE]
    failed = [r for r in caplog.records if r.getMessage() == "monthly_invoice_enrollment_failed"]
    assert [getattr(r, "enrollment_id", None) for r in failed] == ["enr-bad"]

    # The next run (the period is left unrecorded) bills the row once fixed.
    monkeypatch.setattr(mongo_monthly_billing, "resolve_monthly_charge", real_charge)
    retry = await _repo(real_db, BILLING_DAY).generate_monthly_payments(PERIOD)
    assert retry.created == 1
    assert retry.failed_rows == 0
    assert await _tuition_totals(real_db, "enr-bad") == [PRICE]


# --- G5 -----------------------------------------------------------------------


async def test_paused_on_billing_day_and_resumed_is_billed_the_rest_of_the_month(
    real_db, acad
) -> None:
    await _seed(real_db)
    await _enroll(
        real_db, "enr-paused", billing_start_at=LONG_AGO, created_at=LONG_AGO, status="paused"
    )
    full = await _repo(real_db, BILLING_DAY).generate_monthly_payments(PERIOD)
    assert full.created == 0 and full.skipped_paused == 1

    # ResumeEnrollment / ReturnFromHold stamp resumed_at.
    await real_db["enrollments"].update_one(
        {"enrollment_id": "enr-paused"},
        {"$set": {"status": "active", "resumed_at": MID_MONTH}},
    )
    swept = await _repo(real_db, MID_MONTH).generate_monthly_payments(
        PERIOD, scope=NewEnrollmentScope()
    )

    assert swept.created == 1
    assert await _tuition_totals(real_db, "enr-paused") == [PRICE // 2]
    # The daily sweep re-runs: no second invoice.
    again = await _repo(real_db, MID_MONTH).generate_monthly_payments(
        PERIOD, scope=NewEnrollmentScope()
    )
    assert again.created == 0


async def test_a_month_invoiced_before_the_pause_is_not_billed_again(real_db, acad) -> None:
    await _seed(real_db)
    await _enroll(real_db, "enr-billed", billing_start_at=LONG_AGO, created_at=LONG_AGO)
    full = await _repo(real_db, BILLING_DAY).generate_monthly_payments(PERIOD)
    assert full.created == 1

    await real_db["enrollments"].update_one(
        {"enrollment_id": "enr-billed"}, {"$set": {"resumed_at": MID_MONTH}}
    )
    swept = await _repo(real_db, MID_MONTH).generate_monthly_payments(
        PERIOD, scope=NewEnrollmentScope()
    )

    assert swept.created == 0
    assert await _tuition_totals(real_db, "enr-billed") == [PRICE]


async def test_a_resume_in_an_earlier_month_is_left_to_the_billing_day_run(real_db, acad) -> None:
    await _seed(real_db)
    await _enroll(
        real_db,
        "enr-nov",
        billing_start_at=LONG_AGO,
        created_at=LONG_AGO,
        resumed_at=datetime(2026, 11, 20, 18, tzinfo=UTC),
    )

    swept = await _repo(real_db, MID_MONTH).generate_monthly_payments(
        PERIOD, scope=NewEnrollmentScope()
    )

    assert swept.created == 0
