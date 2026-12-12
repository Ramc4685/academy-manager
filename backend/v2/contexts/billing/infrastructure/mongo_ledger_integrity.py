"""Ledger integrity: money and months that fell between the cracks (2026-12-12).

Three gaps, each one a family whose bill is wrong without anything failing:

- ``unallocated_payment``: a payment that settled over an hour ago and pays
  no invoice, so the family page shows it as $0 paid. This is how paid
  registration checkouts sat unseen until 2026-12-12.
- ``first_month_unpaid``: a first month the family was quoted a price for at
  registration and never paid, with the month marked paid on the enrollment
  and no invoice sent, paid or voided for it.
- ``unbilled_enrollment``: an enrollment the monthly run bills that has no
  invoice for the current month, once that month's run has succeeded.

Read-only, and every query is batched: the page that shows it loads it once.
Enrollments that are not billed (coaches' children and the like), paused,
deferred or skipped for the month are exempt by the monthly run's own rules.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any

from backend.v2.contexts.billing.domain.proration import MOVE_SOURCE_TYPE
from backend.v2.contexts.billing.infrastructure.mongo_monthly_billing import (
    _CHECKOUT_PAID_STATUSES,
    MONTHLY_GENERATION_RUNS_COLLECTION,
    MongoMonthlyBillingGenerator,
    academy_local_period,
    resolved_parent_id,
)
from backend.v2.contexts.billing.infrastructure.mongo_payment_repo import MongoPaymentRepository
from backend.v2.shared.billing_type import is_not_billed
from backend.v2.shared.tenancy import current_academy_id
from backend.v2.shared.tenancy.context import tenant_scope

log = logging.getLogger(__name__)

#: A webhook-recorded payment is allocated within a minute; an hour is a gap.
UNALLOCATED_AFTER = timedelta(hours=1)
#: shortcut: payments older than this are not re-checked on every page load;
#: widen it (or add a one-off script run) to audit older history.
LOOKBACK = timedelta(days=365)
_SETTLED = ("succeeded", "partially_refunded")
#: A void invoice is a decision someone made about the month; a draft is not.
_MONTH_DECIDED = ("open", "partially_paid", "paid", "void")
#: Registrations whose payment waits, by design, for an enrollment (approval,
#: a waitlist offer) or for its refund to finish.
_APPLICATION_IN_FLIGHT = (
    "CHECKOUT_PENDING",
    "PENDING_APPROVAL",
    "APPROVING",
    "WAITLISTING",
    "WAITLISTED",
    "DECLINING",
    "CAPACITY_FAILED_REFUNDING",
)


def _row(kind: str, parent_id: Any, reference_id: Any, **detail: Any) -> dict[str, Any]:
    return {
        "kind": kind,
        "parent_id": str(parent_id or ""),
        "reference_id": str(reference_id or ""),
        **detail,
    }


def _ids(values: Iterable[Any]) -> list[str]:
    return sorted({str(v) for v in values if v})


async def _payments_awaiting_enrollment(db: Any, academy_id: str) -> set[str]:
    waiting: set[str] = set()
    async for app in db["onboarding_applications"].find(
        {
            "academy_id": academy_id,
            "status": {"$in": list(_APPLICATION_IN_FLIGHT)},
            "payment_id": {"$nin": [None, ""]},
        },
        {"payment_id": 1, "superseded_payment_ids": 1},
    ):
        waiting.update(_ids([app.get("payment_id"), *(app.get("superseded_payment_ids") or [])]))
    return waiting


async def _snapshots_with_withdrawal_credit(
    db: Any, academy_id: str, snapshot_ids: list[str]
) -> set[str]:
    """A withdrawal turned the checkout's money into account credit."""
    if not snapshot_ids:
        return set()
    return set(
        _ids(
            await db["account_credit_ledger"].distinct(
                "calculation_snapshot_id",
                {
                    "academy_id": academy_id,
                    "type": "EARLY_WITHDRAWAL_CREDIT",
                    "calculation_snapshot_id": {"$in": snapshot_ids},
                },
            )
        )
    )


async def _unallocated_payments(db: Any, academy_id: str, now: datetime) -> list[dict[str, Any]]:
    window = {"$lte": now - UNALLOCATED_AFTER, "$gte": now - LOOKBACK}
    fields = {
        "payment_id": 1,
        "parent_id": 1,
        "amount_cents": 1,
        "refunded_cents": 1,
        "paid_at": 1,
        "created_at": 1,
        "updated_at": 1,
        "stripe_payment_intent_id": 1,
        "calculation_snapshot_id": 1,
    }
    ledger = [
        doc
        async for doc in db["ledger_payments"].find(
            {
                "academy_id": academy_id,
                "status": {"$in": list(_SETTLED)},
                "amount_cents": {"$gt": 0},
                "created_at": window,
            },
            fields,
        )
        if int(doc.get("refunded_cents") or 0) < int(doc.get("amount_cents") or 0)
    ]
    allocated = set(
        _ids(
            await db["payment_allocations"].distinct(
                "payment_id",
                {
                    "academy_id": academy_id,
                    "payment_id": {"$in": _ids(d["payment_id"] for d in ledger)},
                },
            )
        )
    )
    candidates = [d for d in ledger if str(d["payment_id"]) not in allocated]

    # Checkouts paid before ledger payments existed live only in the old collection.
    legacy = [
        doc
        async for doc in db["payments"].find(
            {
                "academy_id": academy_id,
                "status": {"$in": list(_CHECKOUT_PAID_STATUSES)},
                "calculation_snapshot_id": {"$nin": [None, ""]},
                "amount_cents": {"$gt": 0},
                "created_at": window,
            },
            fields,
        )
    ]
    in_ledger = set(
        _ids(
            await db["ledger_payments"].distinct(
                "stripe_payment_intent_id",
                {
                    "academy_id": academy_id,
                    "stripe_payment_intent_id": {
                        "$in": _ids(d.get("stripe_payment_intent_id") for d in legacy)
                    },
                },
            )
        )
    )
    candidates += [
        d for d in legacy if str(d.get("stripe_payment_intent_id") or "") not in in_ledger
    ]

    waiting = await _payments_awaiting_enrollment(db, academy_id)
    credited = await _snapshots_with_withdrawal_credit(
        db, academy_id, _ids(d.get("calculation_snapshot_id") for d in candidates)
    )
    return [
        _row(
            "unallocated_payment",
            doc.get("parent_id"),
            doc["payment_id"],
            amount_cents=int(doc.get("amount_cents") or 0),
            at=doc.get("paid_at") or doc.get("created_at"),
        )
        for doc in candidates
        if str(doc["payment_id"]) not in waiting
        and str(doc.get("calculation_snapshot_id") or "") not in credited
    ]


async def _first_months_unpaid(db: Any, academy_id: str, now: datetime) -> list[dict[str, Any]]:
    """A first month the family was quoted a price for, never paid, and that
    no invoice records, while the child was enrolled with that month marked
    paid at registration. A checkout that was paid but never recorded is a
    settled payment with no allocation, so ``unallocated_payment`` lists it,
    not this; a free (zero-quote) month has no priced quote, so is not listed.

    Checkout quotes never record their enrollment: the link is the family and
    the month, and the enrollment's own ``skip_periods``."""
    enrollments: list[dict[str, Any]] = []
    async for enrollment in db["enrollments"].find(
        {
            "academy_id": academy_id,
            "status": "active",
            "created_at": {"$gte": now - LOOKBACK},
            "skip_periods.0": {"$exists": True},
        },
        {
            "enrollment_id": 1,
            "student_id": 1,
            "parent_id": 1,
            "parent_user_id": 1,
            "created_at": 1,
            "skip_periods": 1,
            "billing_type": 1,
        },
    ):
        # shortcut: the UTC month of approval. A checkout paid in one month and
        # approved in the next is missed here; unallocated_payment still sees
        # a paid one.
        month = enrollment["created_at"].strftime("%Y-%m")
        if month in (enrollment.get("skip_periods") or []) and not is_not_billed(enrollment):
            enrollments.append({**enrollment, "_month": month})
    if not enrollments:
        return []
    students = {
        str(st["student_id"]): st
        async for st in db["students"].find(
            {
                "academy_id": academy_id,
                "student_id": {"$in": _ids(e.get("student_id") for e in enrollments)},
            },
            {"student_id": 1, "parent_id": 1, "parent_user_id": 1},
        )
    }
    for enrollment in enrollments:
        enrollment["_parent"] = resolved_parent_id(
            enrollment, students.get(str(enrollment.get("student_id")))
        )
    quoted: dict[str, tuple[str, str]] = {}
    priced: set[tuple[str, str]] = set()
    async for snap in db["billing_calculation_snapshots"].find(
        {
            "academy_id": academy_id,
            "calculation_type": "FIRST_MONTH_PRORATION",
            "status": "CONSUMED",
            "parent_id": {"$in": _ids(e["_parent"] for e in enrollments)},
            "billing_period_label": {"$in": _ids(e["_month"] for e in enrollments)},
        },
        {"snapshot_id": 1, "parent_id": 1, "billing_period_label": 1, "final_amount_cents": 1},
    ):
        key = (str(snap.get("parent_id")), str(snap.get("billing_period_label")))
        quoted[str(snap["snapshot_id"])] = key
        if int(snap.get("final_amount_cents") or 0) > 0:
            priced.add(key)
    paid: set[tuple[str, str]] = set()
    for collection in ("ledger_payments", "payments"):
        for snapshot_id in await db[collection].distinct(
            "calculation_snapshot_id",
            {
                "academy_id": academy_id,
                "calculation_snapshot_id": {"$in": list(quoted)},
                # Refunded later still means the month was paid for once.
                "status": {"$in": [*_CHECKOUT_PAID_STATUSES, "refunded"]},
            },
        ):
            paid.add(quoted[str(snapshot_id)])
    open_months = [e for e in enrollments if (e["_parent"], e["_month"]) in priced - paid]
    if not open_months:
        return []
    decided: set[tuple[str, str]] = set()
    by_student: set[tuple[str, str]] = set()
    async for inv in db["invoices"].find(
        {
            "academy_id": academy_id,
            "period": {"$in": _ids(e["_month"] for e in open_months)},
            "status": {"$in": list(_MONTH_DECIDED)},
            "is_deleted": {"$ne": True},
            "source_type": {"$ne": MOVE_SOURCE_TYPE},
            # By student too: a hand-made invoice may carry no enrollment.
            "$or": [
                {"enrollment_id": {"$in": _ids(e["enrollment_id"] for e in open_months)}},
                {"student_id": {"$in": _ids(e.get("student_id") for e in open_months)}},
            ],
        },
        {"enrollment_id": 1, "student_id": 1, "period": 1},
    ):
        # An invoice for one class decides only that class; only a hand-made
        # invoice with no enrollment covers the student as a whole.
        if inv.get("enrollment_id"):
            decided.add((str(inv["enrollment_id"]), str(inv.get("period"))))
        elif inv.get("student_id"):
            by_student.add((str(inv["student_id"]), str(inv.get("period"))))
    return [
        _row("first_month_unpaid", e["_parent"], e["enrollment_id"], period=e["_month"])
        for e in open_months
        if (str(e["enrollment_id"]), e["_month"]) not in decided
        and (str(e.get("student_id") or ""), e["_month"]) not in by_student
    ]


async def _unbilled_enrollments(
    db: Any, academy_id: str, period: str, now: datetime
) -> list[dict[str, Any]]:
    # Academies bill on their own day; before that day's run every enrollment
    # is unbilled, which is not a gap.
    if not await db[MONTHLY_GENERATION_RUNS_COLLECTION].count_documents(
        {"academy_id": academy_id, "period": period}, limit=1
    ):
        return []
    generator = MongoMonthlyBillingGenerator(MongoPaymentRepository(db, clock=lambda: now))
    return [
        _row(
            "unbilled_enrollment",
            resolved_parent_id(c.enrollment, c.student_doc),
            c.enrollment_id,
            period=period,
        )
        for c in await generator.list_unbilled_enrollments(period)
    ]


async def find_ledger_integrity_gaps(db: Any, *, now: datetime, limit: int = 50) -> dict[str, Any]:
    """Gaps for the current academy, shaped like the other Billing Health lists;
    ``rows`` holds up to ``limit`` of each kind."""
    academy_id = current_academy_id()
    period = await academy_local_period(db, now)
    by_kind = [
        await _unallocated_payments(db, academy_id, now),
        await _first_months_unpaid(db, academy_id, now),
        await _unbilled_enrollments(db, academy_id, period, now),
    ]
    # Each kind gets its own share, so a backlog of one never hides the others.
    rows = [row for kind_rows in by_kind for row in kind_rows[:limit]]
    count = sum(len(kind_rows) for kind_rows in by_kind)
    return {"count": count, "rows": rows, "truncated": count > len(rows)}


async def count_ledger_integrity_gaps(
    db: Any, *, academy_ids: Iterable[str], now: datetime
) -> dict[str, int]:
    """Gap count across the given academies, for the ops digest. One academy's
    failure is logged and skipped rather than losing every other's count."""
    total = 0
    for academy_id in academy_ids:
        try:
            with tenant_scope(academy_id):
                total += int((await find_ledger_integrity_gaps(db, now=now, limit=0))["count"])
        except Exception:
            log.warning(
                "ledger_integrity_count_failed", extra={"academy_id": academy_id}, exc_info=True
            )
    return {"ledger_integrity_gaps": total}
