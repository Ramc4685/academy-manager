"""Ledger integrity: money and months that fell between the cracks (2026-12-12).

Three gaps, each one a family whose bill is wrong without anything failing:

- ``unallocated_payment``: a payment that settled over an hour ago and pays
  no invoice, so the family page shows it as $0 paid. This is how paid
  registration checkouts sat unseen until 2026-12-12.
- ``first_month_unpaid``: a first month priced for an enrollment (its quote
  was consumed) with no payment for it and no invoice sent for that month.
- ``unbilled_enrollment``: an enrollment the monthly run bills that has no
  invoice for the current month, once that month's run has happened.

Read-only. Enrollments that are not billed (coaches' children and the like),
paused, deferred or skipped for the month are exempt by the monthly run's own
rules.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from backend.v2.contexts.billing.infrastructure.mongo_billing_ledger_repo import (
    MongoBillingLedgerRepository,
)
from backend.v2.contexts.billing.infrastructure.mongo_monthly_billing import (
    MongoMonthlyBillingGenerator,
    resolved_parent_id,
)
from backend.v2.contexts.billing.infrastructure.mongo_payment_repo import MongoPaymentRepository
from backend.v2.shared.billing_type import is_not_billed
from backend.v2.shared.tenancy import current_academy_id
from backend.v2.shared.tenancy.context import tenant_scope

#: A webhook-recorded payment is allocated within a minute; an hour is a gap.
UNALLOCATED_AFTER = timedelta(hours=1)
_SETTLED = ("succeeded", "partially_refunded")
_LEGACY_PAID = ("succeeded", "paid", "partially_refunded")
_SENT_INVOICE = ("open", "partially_paid", "paid")


def _row(kind: str, parent_id: Any, reference_id: Any, **detail: Any) -> dict[str, Any]:
    return {
        "kind": kind,
        "parent_id": str(parent_id or ""),
        "reference_id": str(reference_id or ""),
        **detail,
    }


async def _allocated_ids(db: Any, academy_id: str, payment_ids: list[str]) -> set[str]:
    if not payment_ids:
        return set()
    return {
        str(pid)
        for pid in await db["payment_allocations"].distinct(
            "payment_id", {"academy_id": academy_id, "payment_id": {"$in": payment_ids}}
        )
    }


async def _unallocated_payments(db: Any, academy_id: str, now: datetime) -> list[dict[str, Any]]:
    cutoff = now - UNALLOCATED_AFTER
    settled = [
        doc
        async for doc in db["ledger_payments"].find(
            {
                "academy_id": academy_id,
                "status": {"$in": list(_SETTLED)},
                "amount_cents": {"$gt": 0},
                "created_at": {"$lte": cutoff},
            }
        )
        if int(doc.get("refunded_cents") or 0) < int(doc.get("amount_cents") or 0)
    ]
    allocated = await _allocated_ids(db, academy_id, [str(d["payment_id"]) for d in settled])
    rows = [
        _row(
            "unallocated_payment",
            doc.get("parent_id"),
            doc["payment_id"],
            amount_cents=int(doc.get("amount_cents") or 0),
            at=doc.get("paid_at") or doc.get("created_at"),
        )
        for doc in settled
        if str(doc["payment_id"]) not in allocated
    ]
    # Checkouts paid before ledger payments existed live only in the old collection.
    ledger_intents = {
        str(pi)
        for pi in await db["ledger_payments"].distinct(
            "stripe_payment_intent_id", {"academy_id": academy_id}
        )
        if pi
    }
    async for doc in db["payments"].find(
        {
            "academy_id": academy_id,
            "status": {"$in": list(_LEGACY_PAID)},
            "calculation_snapshot_id": {"$nin": [None, ""]},
            "amount_cents": {"$gt": 0},
            "created_at": {"$lte": cutoff},
        }
    ):
        if str(doc.get("stripe_payment_intent_id") or "") in ledger_intents:
            continue
        rows.append(
            _row(
                "unallocated_payment",
                doc.get("parent_id"),
                doc["payment_id"],
                amount_cents=int(doc.get("amount_cents") or 0),
                at=doc.get("updated_at") or doc.get("created_at"),
            )
        )
    return rows


async def _first_months_unpaid(db: Any, academy_id: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    async for snap in db["billing_calculation_snapshots"].find(
        {
            "academy_id": academy_id,
            "calculation_type": "FIRST_MONTH_PRORATION",
            "status": "CONSUMED",
            # A checkout quote has no enrollment: an abandoned one bills nothing.
            "enrollment_id": {"$nin": [None, ""]},
            "final_amount_cents": {"$gt": 0},
        }
    ):
        snapshot_id = snap["snapshot_id"]
        enrollment_id = snap["enrollment_id"]
        period = snap.get("billing_period_label")
        paid_query = {
            "academy_id": academy_id,
            "calculation_snapshot_id": snapshot_id,
            "status": {"$in": list(_LEGACY_PAID)},
        }
        if await db["ledger_payments"].count_documents(paid_query, limit=1):
            continue
        if await db["payments"].count_documents(paid_query, limit=1):
            continue
        if await db["invoices"].count_documents(
            {
                "academy_id": academy_id,
                "enrollment_id": enrollment_id,
                "period": period,
                "status": {"$in": list(_SENT_INVOICE)},
            },
            limit=1,
        ):
            continue
        enrollment = await db["enrollments"].find_one(
            {"academy_id": academy_id, "enrollment_id": enrollment_id}
        )
        if enrollment is None or is_not_billed(enrollment):
            continue
        rows.append(
            _row(
                "first_month_unpaid",
                snap.get("parent_id") or resolved_parent_id(enrollment, None),
                enrollment_id,
                amount_cents=int(snap.get("final_amount_cents") or 0),
                period=period,
                student_id=str(enrollment.get("student_id") or ""),
            )
        )
    return rows


async def _unbilled_enrollments(
    db: Any, academy_id: str, period: str, now: datetime
) -> list[dict[str, Any]]:
    # Before the month's run every enrollment is unbilled; that is not a gap.
    if not await db["invoices"].count_documents(
        {"academy_id": academy_id, "period": period, "status": {"$ne": "void"}}, limit=1
    ):
        return []
    generator = MongoMonthlyBillingGenerator(
        MongoPaymentRepository(db, clock=lambda: now, ledger_repo=MongoBillingLedgerRepository(db))
    )
    return [
        _row(
            "unbilled_enrollment",
            resolved_parent_id(c.enrollment, c.student_doc),
            c.enrollment_id,
            period=period,
            student_id=c.student_id,
        )
        for c in await generator.list_unbilled_enrollments(period)
    ]


async def find_ledger_integrity_gaps(db: Any, *, now: datetime, limit: int = 50) -> dict[str, Any]:
    """Gaps for the current academy, shaped like the other Billing Health lists.

    ``by_kind`` counts every gap; ``rows`` holds the first ``limit``.
    """
    academy_id = current_academy_id()
    # shortcut: the UTC month, like the dashboard's "no invoice" item; within
    # hours of midnight on the 1st the academy's month may differ.
    period = now.strftime("%Y-%m")
    rows = [
        *await _unallocated_payments(db, academy_id, now),
        *await _first_months_unpaid(db, academy_id),
        *await _unbilled_enrollments(db, academy_id, period, now),
    ]
    by_kind: dict[str, int] = {}
    for row in rows:
        by_kind[row["kind"]] = by_kind.get(row["kind"], 0) + 1
    return {
        "count": len(rows),
        "by_kind": by_kind,
        "rows": rows[:limit],
        "truncated": len(rows) > limit,
    }


async def count_ledger_integrity_gaps(db: Any, *, now: datetime) -> dict[str, int]:
    """Every academy's gap count, for the cross-academy ops digest."""
    total = 0
    async for academy in db["academies"].find({}, {"academy_id": 1}):
        academy_id = academy.get("academy_id")
        if not academy_id:
            continue
        with tenant_scope(str(academy_id)):
            total += int((await find_ledger_integrity_gaps(db, now=now, limit=0))["count"])
    return {"ledger_integrity_gaps": total}
