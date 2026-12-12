"""Billing Health's ledger integrity check (2026-12-12): each gap is found,
and each legitimate case is left alone."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from backend.v2.contexts.billing.infrastructure.mongo_ledger_integrity import (
    count_ledger_integrity_gaps,
    find_ledger_integrity_gaps,
)
from backend.v2.contexts.billing.infrastructure.mongo_monthly_billing import (
    MONTHLY_GENERATION_RUNS_COLLECTION,
)
from backend.v2.shared.billing_type import NOT_BILLED_BILLING_TYPE
from backend.v2.shared.tenancy.context import tenant_scope
from backend.v2.tests.contract.test_monthly_billing_revenue_leaks_real_mongo import (
    ACAD,
    BILLING_DAY,
    LONG_AGO,
    MID_MONTH,
    PERIOD,
    _enroll,
    _hand_invoice,
    _seed,
)

pytestmark = pytest.mark.asyncio

NOW = MID_MONTH
SEPT = datetime(2026, 9, 1, 17, tzinfo=UTC)


async def _gaps(db: Any) -> dict[str, set[str]]:
    found = await find_ledger_integrity_gaps(db, now=NOW)
    by_kind: dict[str, set[str]] = {}
    for row in found["rows"]:
        by_kind.setdefault(row["kind"], set()).add(row["reference_id"])
    return by_kind


async def _ledger_payment(db: Any, payment_id: str, **fields: Any) -> None:
    await db["ledger_payments"].insert_one(
        {
            "academy_id": ACAD,
            "payment_id": payment_id,
            "parent_id": "parent-x",
            "amount_cents": 7_000,
            "unapplied_amount_cents": 0,
            "refunded_cents": 0,
            "status": "succeeded",
            "currency": "usd",
            "stripe_payment_intent_id": f"pi_{payment_id}",
            "created_at": NOW - timedelta(hours=3),
            "updated_at": NOW - timedelta(hours=3),
            **fields,
        }
    )


async def test_a_settled_payment_that_pays_no_invoice_is_a_gap(real_db, acad) -> None:
    await _ledger_payment(real_db, "pay-stuck")
    await _ledger_payment(real_db, "pay-fresh", created_at=NOW - timedelta(minutes=10))
    await _ledger_payment(real_db, "pay-refunded", status="refunded", refunded_cents=7_000)
    await _ledger_payment(real_db, "pay-allocated")
    await real_db["payment_allocations"].insert_one(
        {
            "allocation_id": "alloc-1",
            "academy_id": ACAD,
            "payment_id": "pay-allocated",
            "invoice_id": "inv-1",
            "amount_cents": 7_000,
            "created_at": NOW,
        }
    )
    # A checkout from before ledger payments existed.
    await real_db["payments"].insert_one(
        {
            "academy_id": ACAD,
            "payment_id": "pay-old",
            "parent_id": "parent-y",
            "status": "paid",
            "amount_cents": 7_000,
            "calculation_snapshot_id": "snap-old",
            "stripe_payment_intent_id": "pi_old",
            "created_at": NOW - timedelta(days=90),
        }
    )

    gaps = await _gaps(real_db)

    assert gaps.get("unallocated_payment") == {"pay-stuck", "pay-old"}


async def _quote(db: Any, enrollment_id: str, *, cents: int = 7_000) -> None:
    """A consumed first-month checkout quote, as production stores it: keyed
    by family and month, with no enrollment."""
    await db["billing_calculation_snapshots"].insert_one(
        {
            "academy_id": ACAD,
            "snapshot_id": f"snap-{enrollment_id}",
            "calculation_type": "FIRST_MONTH_PRORATION",
            "status": "CONSUMED",
            "parent_id": f"parent-{enrollment_id}",
            "enrollment_id": None,
            "billing_period_label": "2026-09",
            "final_amount_cents": cents,
        }
    )


async def test_a_priced_first_month_never_paid_or_invoiced_is_a_gap(real_db, acad) -> None:
    await _seed(real_db)
    for enrollment_id, fields in (
        ("enr-unpaid", {}),
        ("enr-paid", {}),
        ("enr-free", {}),
        ("enr-invoiced", {}),
        ("enr-coach-kid", {"billing_type": NOT_BILLED_BILLING_TYPE}),
        ("enr-paused-later", {"skip_periods": ["2026-11"]}),
        ("enr-old", {"created_at": SEPT - timedelta(days=400), "skip_periods": ["2025-07"]}),
    ):
        await _enroll(
            real_db,
            enrollment_id,
            **{
                "billing_type": "Standard",
                "created_at": SEPT,
                "skip_periods": ["2026-09"],
                **fields,
            },
        )
        await _quote(real_db, enrollment_id, cents=0 if enrollment_id == "enr-free" else 7_000)
    # Registration rows carry no parent: it comes from the student.
    await real_db["enrollments"].update_one(
        {"enrollment_id": "enr-unpaid"}, {"$unset": {"parent_id": ""}}
    )
    # Paid but never recorded is unallocated_payment's row, not this one.
    await _ledger_payment(
        real_db,
        "pay-enr-paid",
        parent_id="parent-enr-paid",
        calculation_snapshot_id="snap-enr-paid",
    )
    await real_db["invoices"].insert_one(
        {
            "academy_id": ACAD,
            "invoice_id": "inv-sent",
            "enrollment_id": "enr-invoiced",
            "parent_id": "parent-enr-invoiced",
            "period": "2026-09",
            "status": "open",
            "total_cents": 7_000,
            "balance_due_cents": 7_000,
            "currency": "usd",
            "created_at": NOW,
            "updated_at": NOW,
        }
    )

    found = await find_ledger_integrity_gaps(real_db, now=NOW)

    rows = [r for r in found["rows"] if r["kind"] == "first_month_unpaid"]
    assert [(r["reference_id"], r["parent_id"], r["period"]) for r in rows] == [
        ("enr-unpaid", "parent-enr-unpaid", "2026-09")
    ]


async def test_a_billed_enrollment_with_no_invoice_after_the_run_is_a_gap(real_db, acad) -> None:
    await _seed(real_db)
    await _enroll(real_db, "enr-gear", billing_start_at=LONG_AGO, created_at=LONG_AGO)
    await _enroll(
        real_db, "enr-coach-kid", billing_type=NOT_BILLED_BILLING_TYPE, billing_start_at=LONG_AGO
    )

    # A gear invoice for the month is not the month's run: still no gap.
    await _hand_invoice(real_db, "enr-gear", lines=[("equipment", 2_500)])
    assert "unbilled_enrollment" not in await _gaps(real_db)

    await real_db[MONTHLY_GENERATION_RUNS_COLLECTION].insert_one(
        {"academy_id": ACAD, "period": PERIOD, "completed_at": BILLING_DAY}
    )

    gaps = await _gaps(real_db)
    assert gaps.get("unbilled_enrollment") == {"enr-gear"}
    found = await find_ledger_integrity_gaps(real_db, now=NOW)
    (row,) = [r for r in found["rows"] if r["kind"] == "unbilled_enrollment"]
    assert row["parent_id"] == "parent-enr-gear"


async def test_the_digest_counts_every_academy(real_db) -> None:
    await real_db["academies"].insert_many(
        [
            {"academy_id": ACAD, "display_name": "A"},
            {"academy_id": "other-academy", "display_name": "B"},
        ]
    )
    with tenant_scope(ACAD):
        await _ledger_payment(real_db, "pay-a")
    await real_db["ledger_payments"].insert_one(
        {
            "academy_id": "other-academy",
            "payment_id": "pay-b",
            "parent_id": "parent-b",
            "amount_cents": 5_000,
            "unapplied_amount_cents": 0,
            "currency": "usd",
            "status": "succeeded",
            "created_at": NOW - timedelta(hours=3),
            "updated_at": NOW - timedelta(hours=3),
        }
    )

    counted = await count_ledger_integrity_gaps(
        real_db, academy_ids=[ACAD, "other-academy"], now=NOW
    )

    assert counted == {"ledger_integrity_gaps": 2}


async def _application(db: Any, payment_id: str, status: str) -> None:
    await db["onboarding_applications"].insert_one(
        {
            "academy_id": ACAD,
            "application_id": f"app-{payment_id}",
            "status": status,
            "payment_id": payment_id,
        }
    )


async def test_a_paid_registration_still_waiting_for_its_enrollment_is_not_a_gap(
    real_db, acad
) -> None:
    for payment_id, status in (
        ("pay-pending", "PENDING_APPROVAL"),
        ("pay-waitlisted", "WAITLISTED"),
        ("pay-approved", "APPROVED"),
    ):
        await _ledger_payment(real_db, payment_id)
        await _application(real_db, payment_id, status)

    gaps = await _gaps(real_db)

    # Approved means the enrollment exists: its money should be on an invoice.
    assert gaps.get("unallocated_payment") == {"pay-approved"}


async def test_a_withdrawal_credit_accounts_for_an_old_checkout(real_db, acad) -> None:
    await real_db["payments"].insert_one(
        {
            "academy_id": ACAD,
            "payment_id": "pay-withdrawn",
            "parent_id": "parent-y",
            "status": "paid",
            "amount_cents": 7_000,
            "calculation_snapshot_id": "snap-withdrawn",
            "stripe_payment_intent_id": "pi_withdrawn",
            "created_at": NOW - timedelta(days=60),
        }
    )
    await real_db["account_credit_ledger"].insert_one(
        {
            "academy_id": ACAD,
            "credit_id": "cred-1",
            "type": "EARLY_WITHDRAWAL_CREDIT",
            "calculation_snapshot_id": "snap-withdrawn",
            "parent_id": "parent-y",
            "amount_cents": 3_500,
            "remaining_amount_cents": 3_500,
            "currency": "usd",
            "status": "APPROVED",
            "created_at": NOW,
            "updated_at": NOW,
        }
    )

    assert "unallocated_payment" not in await _gaps(real_db)


async def test_a_voided_or_finished_first_month_is_not_a_gap(real_db, acad) -> None:
    await _seed(real_db)
    for enrollment_id in ("enr-voided", "enr-dropped", "enr-unpaid"):
        await _enroll(
            real_db,
            enrollment_id,
            created_at=SEPT,
            skip_periods=["2026-09"],
            status="dropped" if enrollment_id == "enr-dropped" else "active",
        )
        await _quote(real_db, enrollment_id)
    await real_db["invoices"].insert_one(
        {
            "academy_id": ACAD,
            "invoice_id": "inv-voided",
            # Keyed by the student only, as a hand-made invoice may be: the
            # owner waived the month by voiding it.
            "student_id": "kid-enr-voided",
            "parent_id": "parent-enr-voided",
            "period": "2026-09",
            "status": "void",
            "total_cents": 7_000,
            "balance_due_cents": 0,
            "currency": "usd",
            "created_at": NOW,
            "updated_at": NOW,
        }
    )

    assert (await _gaps(real_db)).get("first_month_unpaid") == {"enr-unpaid"}


async def test_an_invoice_for_one_class_does_not_settle_the_sibling_class(real_db, acad) -> None:
    await _seed(real_db)
    for enrollment_id in ("enr-tue", "enr-thu"):
        await _enroll(real_db, enrollment_id, created_at=SEPT, skip_periods=["2026-09"])
        await _quote(real_db, enrollment_id)
    # Both classes are the same child's.
    await real_db["enrollments"].update_many({}, {"$set": {"student_id": "kid-one"}})
    await real_db["invoices"].insert_one(
        {
            "academy_id": ACAD,
            "invoice_id": "inv-tue",
            "enrollment_id": "enr-tue",
            "student_id": "kid-one",
            "parent_id": "parent-enr-tue",
            "period": "2026-09",
            "status": "paid",
            "total_cents": 7_000,
            "balance_due_cents": 0,
            "currency": "usd",
            "created_at": NOW,
            "updated_at": NOW,
        }
    )

    assert (await _gaps(real_db)).get("first_month_unpaid") == {"enr-thu"}


async def test_a_blank_draft_does_not_hide_a_new_enrollments_unbilled_month(real_db, acad) -> None:
    await _seed(real_db)
    await _enroll(real_db, "enr-new", billing_start_at=BILLING_DAY, created_at=BILLING_DAY)
    # Opened by an admin and never filled in.
    await _hand_invoice(real_db, "enr-new", lines=[])
    await real_db[MONTHLY_GENERATION_RUNS_COLLECTION].insert_one(
        {"academy_id": ACAD, "period": PERIOD, "completed_at": BILLING_DAY}
    )

    assert (await _gaps(real_db)).get("unbilled_enrollment") == {"enr-new"}
