"""Billing Health's ledger integrity check (2026-12-12): each gap is found,
and each legitimate case is left alone."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from backend.v2.contexts.billing.infrastructure.mongo_ledger_integrity import (
    count_ledger_integrity_gaps,
    find_ledger_integrity_gaps,
)
from backend.v2.tests.contract.test_monthly_billing_revenue_leaks_real_mongo import (
    ACAD,
    LONG_AGO,
    MID_MONTH,
    _enroll,
    _hand_invoice,
    _seed,
)

pytestmark = pytest.mark.asyncio

NOW = MID_MONTH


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


async def test_a_priced_first_month_with_no_payment_and_no_sent_invoice_is_a_gap(
    real_db, acad
) -> None:
    await _seed(real_db)
    for enrollment_id, billing_type in (
        ("enr-unpaid", "Standard"),
        ("enr-invoiced", "Standard"),
        ("enr-coach-kid", "not_billed"),
    ):
        await _enroll(real_db, enrollment_id, billing_type=billing_type, created_at=LONG_AGO)
        await real_db["billing_calculation_snapshots"].insert_one(
            {
                "academy_id": ACAD,
                "snapshot_id": f"snap-{enrollment_id}",
                "calculation_type": "FIRST_MONTH_PRORATION",
                "status": "CONSUMED",
                "enrollment_id": enrollment_id,
                "billing_period_label": "2026-09",
                "final_amount_cents": 7_000,
            }
        )
    # An abandoned checkout's quote has no enrollment: it bills nothing.
    await real_db["billing_calculation_snapshots"].insert_one(
        {
            "academy_id": ACAD,
            "snapshot_id": "snap-abandoned",
            "calculation_type": "FIRST_MONTH_PRORATION",
            "status": "CONSUMED",
            "enrollment_id": None,
            "billing_period_label": "2026-09",
            "final_amount_cents": 7_000,
        }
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

    gaps = await _gaps(real_db)

    assert gaps.get("first_month_unpaid") == {"enr-unpaid"}


async def test_a_billed_enrollment_with_no_invoice_after_the_run_is_a_gap(real_db, acad) -> None:
    await _seed(real_db)
    await _enroll(real_db, "enr-gear", billing_start_at=LONG_AGO, created_at=LONG_AGO)
    await _enroll(real_db, "enr-coach-kid", billing_type="not_billed", billing_start_at=LONG_AGO)

    assert "unbilled_enrollment" not in await _gaps(real_db)  # the month's run has not happened

    await _hand_invoice(real_db, "enr-gear", lines=[("equipment", 2_500)])

    gaps = await _gaps(real_db)
    assert gaps.get("unbilled_enrollment") == {"enr-gear"}
    found = await find_ledger_integrity_gaps(real_db, now=NOW)
    (row,) = [r for r in found["rows"] if r["kind"] == "unbilled_enrollment"]
    assert row["parent_id"] == "parent-enr-gear"


async def test_the_digest_counts_every_academy(real_db) -> None:
    from backend.v2.shared.tenancy.context import tenant_scope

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

    assert await count_ledger_integrity_gaps(real_db, now=NOW) == {"ledger_integrity_gaps": 2}
