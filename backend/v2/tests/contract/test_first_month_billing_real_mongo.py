"""First-month billing on a real mongod.

The billing_day run bills each period once, so an enrollment created after it
used to get no invoice until the next month. A scoped run (billing at creation,
and the scheduler's daily sweep) bills enrollments CREATED in the period,
prorated from the join date, and leaves alone rows that predate it and
registrations whose first month checkout already owns.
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
from backend.v2.contexts.billing.infrastructure.mongo_payment_repo import MongoPaymentRepository

pytestmark = pytest.mark.asyncio

ACAD = "test-academy"
PERIOD = "2026-12"
# Noon in Chicago, Wednesday Dec 16: Tuesdays left in December are the 22nd
# and 29th. December has five Tuesdays and is billed as four, so a join today
# is 2/4 of the month.
JOINED = datetime(2026, 12, 16, 18, tzinfo=UTC)
PRICE = 10_000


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
            "parent_id": "parent-1",
            "full_name": f"Kid {enrollment_id}",
        }
    )
    await db["enrollments"].insert_one(
        {
            "academy_id": ACAD,
            "enrollment_id": enrollment_id,
            "student_id": student_id,
            "session_id": "sess-1",
            "parent_id": "parent-1",
            "status": "active",
            **fields,
        }
    )


def _repo(db: Any, at: datetime = JOINED) -> MongoPaymentRepository:
    return MongoPaymentRepository(
        db, clock=lambda: at, ledger_repo=MongoBillingLedgerRepository(db)
    )


async def _invoice_total(db: Any, enrollment_id: str) -> int | None:
    doc = await db["invoices"].find_one(
        {"academy_id": ACAD, "enrollment_id": enrollment_id, "period": PERIOD}
    )
    return None if doc is None else int(doc["total_cents"])


async def test_scoped_run_bills_a_mid_month_roster_add_prorated(real_db, acad) -> None:
    await _seed(real_db)
    await _enroll(real_db, "enr-new", enrolled_at=JOINED, created_at=JOINED)
    # Predates first-month billing: no created_at. The billing_day run owns it.
    await _enroll(real_db, "enr-old", billing_start_at=datetime(2026, 1, 1, tzinfo=UTC))

    result = await _repo(real_db).generate_monthly_payments(PERIOD, scope=NewEnrollmentScope())

    assert result.created == 1
    assert await _invoice_total(real_db, "enr-new") == PRICE // 2
    assert await _invoice_total(real_db, "enr-old") is None
    # Idempotent: the daily sweep re-runs every day.
    again = await _repo(real_db).generate_monthly_payments(PERIOD, scope=NewEnrollmentScope())
    assert again.created == 0


async def test_scoped_run_skips_a_row_created_in_an_earlier_month(real_db, acad) -> None:
    await _seed(real_db)
    nov = datetime(2026, 11, 20, 18, tzinfo=UTC)
    await _enroll(real_db, "enr-nov", enrolled_at=nov, created_at=nov)

    result = await _repo(real_db).generate_monthly_payments(PERIOD, scope=NewEnrollmentScope())

    assert result.created == 0


async def test_registration_first_month_is_left_to_checkout(real_db, acad) -> None:
    await _seed(real_db)
    # Applied Dec 10, approved Dec 16: checkout charged (or $0-quoted) December.
    await _enroll(
        real_db,
        "enr-reg",
        registration_application_id="app-1",
        enrolled_at=datetime(2026, 12, 10, 18, tzinfo=UTC),
        created_at=JOINED,
    )

    result = await _repo(real_db).generate_monthly_payments(PERIOD, scope=NewEnrollmentScope())

    assert result.created == 0
    assert await _invoice_total(real_db, "enr-reg") is None


async def test_registration_approved_a_month_late_is_billed_the_full_month(real_db, acad) -> None:
    await _seed(real_db)
    # Paid November at checkout, approved after December's billing_day.
    await _enroll(
        real_db,
        "enr-late",
        registration_application_id="app-2",
        enrolled_at=datetime(2026, 11, 20, 18, tzinfo=UTC),
        created_at=JOINED,
        skip_periods=["2026-11"],
    )

    result = await _repo(real_db).generate_monthly_payments(PERIOD, scope=NewEnrollmentScope())

    assert result.created == 1
    assert await _invoice_total(real_db, "enr-late") == PRICE


async def test_enrollment_ids_scope_bills_only_the_named_rows(real_db, acad) -> None:
    await _seed(real_db)
    await _enroll(real_db, "enr-a", enrolled_at=JOINED, created_at=JOINED)
    await _enroll(real_db, "enr-b", enrolled_at=JOINED, created_at=JOINED)

    result = await _repo(real_db).generate_monthly_payments(
        PERIOD, scope=NewEnrollmentScope(enrollment_ids=("enr-a",))
    )

    assert result.created == 1
    assert await _invoice_total(real_db, "enr-a") == PRICE // 2
    assert await _invoice_total(real_db, "enr-b") is None


async def test_scoped_run_respects_not_billed(real_db, acad) -> None:
    await _seed(real_db)
    await _enroll(
        real_db, "enr-comp", enrolled_at=JOINED, created_at=JOINED, billing_type="NoCharge"
    )

    result = await _repo(real_db).generate_monthly_payments(PERIOD, scope=NewEnrollmentScope())

    assert result.created == 0


async def test_a_row_with_no_parent_is_billed_once_the_parent_is_linked(real_db, acad) -> None:
    """Review finding 1: pricing used to stamp a CONSUMED first-month snapshot
    before the parent check, and every later run read the month as paid."""
    await _seed(real_db)
    await _enroll(real_db, "enr-orphan", created_at=JOINED)
    await real_db["enrollments"].update_one(
        {"enrollment_id": "enr-orphan"}, {"$set": {"parent_id": ""}}
    )
    await real_db["students"].update_one(
        {"student_id": "kid-enr-orphan"}, {"$set": {"parent_id": ""}}
    )

    first = await _repo(real_db).generate_monthly_payments(PERIOD, scope=NewEnrollmentScope())
    assert first.created == 0

    await real_db["students"].update_one(
        {"student_id": "kid-enr-orphan"}, {"$set": {"parent_id": "parent-1"}}
    )
    second = await _repo(real_db).generate_monthly_payments(PERIOD, scope=NewEnrollmentScope())

    assert second.created == 1
    assert await _invoice_total(real_db, "enr-orphan") == PRICE // 2


async def test_a_priced_but_unwritten_first_month_is_charged_its_frozen_figure(
    real_db, acad
) -> None:
    """A first-month snapshot with no invoice behind it (failed write) is
    charged, not read as paid."""
    await _seed(real_db)
    await _enroll(real_db, "enr-a", created_at=JOINED)
    await _repo(real_db).generate_monthly_payments(PERIOD, scope=NewEnrollmentScope())
    # Simulate the invoice write never landing.
    await real_db["invoices"].delete_many({"enrollment_id": "enr-a"})
    await real_db["invoice_lines"].delete_many({})
    await real_db["billing_invoice_keys"].delete_many({"enrollment_id": "enr-a"})

    later = datetime(2026, 12, 23, 18, tzinfo=UTC)  # one more class has elapsed
    result = await _repo(real_db, later).generate_monthly_payments(
        PERIOD, scope=NewEnrollmentScope()
    )

    assert result.created == 1
    assert await _invoice_total(real_db, "enr-a") == PRICE // 2


async def test_drop_and_re_add_in_the_same_month_is_not_billed_twice(real_db, acad) -> None:
    """Review finding 2: the cancelled row's invoice keeps the month payable."""
    await _seed(real_db)
    await _enroll(
        real_db,
        "enr-old",
        billing_start_at=datetime(2026, 1, 1, tzinfo=UTC),
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    full = await _repo(real_db, datetime(2026, 12, 1, 15, tzinfo=UTC)).generate_monthly_payments(
        PERIOD
    )
    assert full.created == 1
    await real_db["enrollments"].update_one(
        {"enrollment_id": "enr-old"}, {"$set": {"status": "cancelled"}}
    )
    await real_db["enrollments"].insert_one(
        {
            "academy_id": ACAD,
            "enrollment_id": "enr-readd",
            "student_id": "kid-enr-old",
            "session_id": "sess-1",
            "parent_id": "parent-1",
            "status": "active",
            "created_at": JOINED,
        }
    )

    result = await _repo(real_db).generate_monthly_payments(PERIOD, scope=NewEnrollmentScope())

    assert result.created == 0
    assert await _invoice_total(real_db, "enr-readd") is None
    # Generation review finding 4: a full run (admin button, late billing day,
    # retry) applies the same guard.
    full_again = await _repo(real_db).generate_monthly_payments(PERIOD)
    assert full_again.created == 0
    assert await _invoice_total(real_db, "enr-readd") is None


async def test_a_paid_checkout_for_the_class_and_month_is_not_billed_again(real_db, acad) -> None:
    """Review finding 3: a paid registration that was waitlisted becomes a plain
    row on offer confirm, with no skip_periods."""
    await _seed(real_db)
    await real_db["billing_calculation_snapshots"].insert_one(
        {
            "academy_id": ACAD,
            "snapshot_id": "snap-checkout",
            "billing_period_label": PERIOD,
            "calculation_type": "FIRST_MONTH_PRORATION",
            "status": "CONSUMED",
        }
    )
    await real_db["ledger_payments"].insert_one(
        {
            "academy_id": ACAD,
            "payment_id": "pay-1",
            "parent_id": "parent-1",
            "session_id": "sess-1",
            "status": "succeeded",
            "amount_cents": 7_500,
            "calculation_snapshot_id": "snap-checkout",
            "payment_origin": "legacy_payment",
            "unapplied_amount_cents": 0,
            "currency": "usd",
            "created_at": JOINED,
            "updated_at": JOINED,
        }
    )
    await real_db["onboarding_applications"].insert_one(
        {
            "academy_id": ACAD,
            "application_id": "app-wl",
            "status": "WAITLISTED",
            "student_id": "kid-enr-wl",
            "selected_session_id": "sess-1",
            "payment_id": "pay-1",
        }
    )
    await _enroll(real_db, "enr-wl", created_at=JOINED)
    # A sibling in the same class, same parent: kid-enr-wl's payment is not theirs.
    await _enroll(real_db, "enr-sib", created_at=JOINED)

    result = await _repo(real_db).generate_monthly_payments(PERIOD, scope=NewEnrollmentScope())

    assert result.created == 1
    billed = await real_db["invoices"].distinct("enrollment_id", {"academy_id": ACAD})
    assert billed == ["enr-sib"]
    assert (await _repo(real_db).generate_monthly_payments(PERIOD)).created == 0


async def test_the_daily_sweep_does_not_restamp_an_invoiced_month(real_db, acad) -> None:
    """Review finding 7: a fresh snapshot per sweep moved the credit divisor."""
    await _seed(real_db)
    await _enroll(real_db, "enr-a", created_at=JOINED)
    await _repo(real_db).generate_monthly_payments(PERIOD, scope=NewEnrollmentScope())
    before = await real_db["billing_calculation_snapshots"].count_documents(
        {"enrollment_id": "enr-a"}
    )

    for _ in range(3):
        await _repo(real_db).generate_monthly_payments(PERIOD, scope=NewEnrollmentScope())

    after = await real_db["billing_calculation_snapshots"].count_documents(
        {"enrollment_id": "enr-a"}
    )
    assert after == before


async def test_a_full_run_never_bills_a_month_before_the_row_existed(real_db, acad) -> None:
    """Generation review finding 3: a stuck prior-period retry reaching rows
    created the next month must not bill them a full prior month."""
    await _seed(real_db)
    await _enroll(real_db, "enr-jan", created_at=datetime(2027, 1, 6, 18, tzinfo=UTC))

    result = await _repo(real_db, datetime(2027, 1, 7, 15, tzinfo=UTC)).generate_monthly_payments(
        PERIOD
    )

    assert result.created == 0
    assert await _invoice_total(real_db, "enr-jan") is None


async def test_bill_this_month_respects_skip_periods(real_db, acad) -> None:
    """Generation review finding 2: a checkout-paid month in skip_periods prices $0."""
    from backend.v2.contexts.billing.infrastructure.mongo_enrollment_billing_target import (
        MongoEnrollmentBillingTargetReader,
    )

    await _seed(real_db)
    await _enroll(real_db, "enr-skip", created_at=JOINED, skip_periods=[PERIOD])

    target = await MongoEnrollmentBillingTargetReader(real_db, clock=lambda: JOINED).load(
        "enr-skip", PERIOD
    )

    assert target is not None and target.monthly_price_cents == 0


async def test_a_header_left_without_lines_is_repaired_on_the_next_run(real_db, acad) -> None:
    """Codex review: the "already invoiced" shortcut must not hide this run's
    own header that an interrupted run left without its tuition line."""
    await _seed(real_db)
    await _enroll(
        real_db,
        "enr-late2",
        registration_application_id="app-3",
        enrolled_at=datetime(2026, 11, 20, 18, tzinfo=UTC),
        created_at=JOINED,
        skip_periods=["2026-11"],
    )
    first = await _repo(real_db).generate_monthly_payments(PERIOD)
    assert first.created == 1
    invoice = await real_db["invoices"].find_one({"enrollment_id": "enr-late2", "period": PERIOD})
    await real_db["invoice_lines"].delete_many({"invoice_id": invoice["invoice_id"]})
    await real_db["billing_invoice_keys"].update_many(
        {"enrollment_id": "enr-late2"}, {"$set": {"status": "claimed"}}
    )

    await _repo(real_db).generate_monthly_payments(PERIOD)

    lines = await real_db["invoice_lines"].count_documents({"invoice_id": invoice["invoice_id"]})
    assert lines >= 1
