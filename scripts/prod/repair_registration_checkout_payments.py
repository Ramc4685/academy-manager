#!/usr/bin/env python3
"""Find — and, only when explicitly told to, record — registration checkout
payments that never reached the family's ledger.

Until 2026-12-12 a parent who paid the first month at online registration was
charged by Stripe, but approval created the enrollment with no invoice for that
month and left the payment unallocated, so the family page showed $0 paid.

Read-only by default: it prints a summary and writes a CSV of proposals to
``--out``, which must sit outside the repository (the CSV holds family data and
is never committed).

A payment is a candidate when it succeeded, carries a first-month snapshot, and
no allocation spends it. Each candidate is mapped to its enrollment through the
registration application (``payment_id`` or a superseded attempt) or an
activated waitlist hold (``checkout_payment_id``); when neither exists (production
keeps no row for an approved application) it falls back to the family's active
enrollment that started in the paid month with that month marked paid at
registration, preferring the class paid for. A row is ``apply`` only
when all of these hold; anything else is ``review`` with the reasons listed:

- exactly one enrollment, which exists and is billed monthly
- the snapshot is a FIRST_MONTH_PRORATION whose amount equals the payment
- nothing refunded
- no invoice of any status exists for that child and month, keyed by the
  enrollment or only by the student (an existing one, including an unsent
  draft, is a human call)
- the payment is the checkout's own ledger row, and no other ledger payment
  holds the same PaymentIntent
- no other paid checkout maps to the same enrollment and month

``--apply`` records only the payments named with ``--payment-id`` (the rows
the owner reviewed), and only while each is still ``apply``. It runs
``RecordRegistrationCheckoutPayment``, the code approval now runs: it makes the
payment allocatable, writes a paid first-month invoice at the amount charged,
allocates with ledger idempotency keys and writes a
``registration_checkout_recorded`` audit row. A re-run finds the recorded rows
paid and skips them.

    # read-only proposal against a copy/staging restore
    scripts/prod/repair_registration_checkout_payments.py --mongo-url mongodb://127.0.0.1:27017 \\
        --db-name academy_manager_saas_staging --academy-id blno --out /tmp/checkouts.csv

    # after review, record the clean rows
    scripts/prod/repair_registration_checkout_payments.py ... --apply \\
        --payment-id PAYMENT_ID [--payment-id ...] --i-know-this-is-production
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import os
import sys
from datetime import UTC
from typing import Any
from zoneinfo import ZoneInfo

_REPO_ROOT = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from backend.v2.shared.billing_type import is_not_billed  # noqa: E402

ACTOR_ID = "repair-script:registration-checkout"
_PAID = ("succeeded", "paid", "partially_refunded", "refunded")


async def _candidates(db: Any, academy_id: str) -> dict[str, dict[str, Any]]:
    """Paid checkout payments by id; the ledger row wins over the old one."""
    query = {
        "academy_id": academy_id,
        "status": {"$in": list(_PAID)},
        "calculation_snapshot_id": {"$nin": [None, ""]},
    }
    found: dict[str, dict[str, Any]] = {}
    async for doc in db["payments"].find(query):
        if doc.get("payment_id"):
            found[str(doc["payment_id"])] = {**doc, "_source": "payments"}
    async for doc in db["ledger_payments"].find(query):
        if doc.get("payment_id"):
            found[str(doc["payment_id"])] = {**doc, "_source": "ledger_payments"}
    return found


async def _enrollment_refs(
    db: Any, academy_id: str, payment_id: str
) -> list[dict[str, str]]:
    refs: dict[str, dict[str, str]] = {}
    async for app in db["onboarding_applications"].find(
        {
            "academy_id": academy_id,
            "$or": [{"payment_id": payment_id}, {"superseded_payment_ids": payment_id}],
        }
    ):
        if app.get("enrollment_id"):
            refs[str(app["enrollment_id"])] = {
                "enrollment_id": str(app["enrollment_id"]),
                "student_id": str(app.get("student_id") or ""),
                "parent_id": str(app.get("parent_user_id") or ""),
                "via": f"application {app.get('application_id')} ({app.get('status')})",
            }
        else:
            refs.setdefault(
                f"pending:{app.get('application_id')}",
                {
                    "enrollment_id": "",
                    "via": f"application {app.get('application_id')} "
                    f"({app.get('status')}, no enrollment yet)",
                },
            )
    async for hold in db["pending_seats"].find(
        {
            "academy_id": academy_id,
            "checkout_payment_id": payment_id,
            "status": "activated",
        }
    ):
        refs[str(hold["enrollment_id"])] = {
            "enrollment_id": str(hold["enrollment_id"]),
            "student_id": str(hold.get("student_id") or ""),
            "parent_id": str(hold.get("parent_id") or ""),
            "via": f"waitlist hold {hold.get('hold_id')}",
        }
    return list(refs.values())


async def _ledger_holder(db: Any, academy_id: str, pi: str) -> dict[str, Any] | None:
    if not pi:
        return None
    return await db["ledger_payments"].find_one(
        {"academy_id": academy_id, "stripe_payment_intent_id": pi}
    )


async def _settled_allocation(db: Any, academy_id: str, payment_id: str) -> bool:
    """A finished allocation spends this payment. A claim still ``pending``
    is a run that died mid-allocation; the use case resumes it, so the row
    stays listed."""
    return (
        await db["payment_allocations"].count_documents(
            {
                "academy_id": academy_id,
                "payment_id": payment_id,
                "allocation_state": {"$ne": "pending"},
            },
            limit=1,
        )
        > 0
    )


def _month_in(instant: Any, timezone_name: str) -> str:
    """The month of a stored instant in the quote's own zone; Mongo hands
    back naive UTC."""
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=UTC)
    return str(instant.astimezone(ZoneInfo(timezone_name)).strftime("%Y-%m"))


async def _start_month_refs(
    db: Any, academy_id: str, pay: dict[str, Any], period: str, timezone_name: str
) -> list[dict[str, str]]:
    """Approval leaves no application row behind in production, so fall back to
    the family's enrollments that started in the paid month and had that month
    marked paid (``skip_periods``) at registration. The class paid for wins;
    a lone match in another class means the child was moved after checkout."""
    parent_id = str(pay.get("parent_id") or "")
    if not parent_id or not period:
        return []
    student_ids = [
        str(st["student_id"])
        async for st in db["students"].find(
            {"academy_id": academy_id, "parent_id": parent_id}, {"student_id": 1}
        )
    ]
    matches = [
        e
        async for e in db["enrollments"].find(
            {
                "academy_id": academy_id,
                "status": "active",
                "skip_periods": period,
                "$or": [{"parent_id": parent_id}, {"student_id": {"$in": student_ids}}],
            }
        )
        if e.get("created_at") and _month_in(e["created_at"], timezone_name) == period
    ]
    same_class = [e for e in matches if e.get("session_id") == pay.get("session_id")]
    chosen = same_class if len(same_class) == 1 else matches
    return [
        {
            "enrollment_id": str(e["enrollment_id"]),
            "student_id": str(e.get("student_id") or ""),
            "parent_id": str(e.get("parent_id") or parent_id),
            "via": "start month marked paid"
            + (
                ""
                if e.get("session_id") == pay.get("session_id")
                else " (class changed after checkout)"
            ),
        }
        for e in chosen
    ]


async def _row(db: Any, academy_id: str, pay: dict[str, Any]) -> dict[str, str] | None:
    """One proposal, or None when the payment is already in the ledger."""
    pid = str(pay["payment_id"])
    pi = str(pay.get("stripe_payment_intent_id") or "")
    holder = await _ledger_holder(db, academy_id, pi)
    holder_id = str(holder["payment_id"]) if holder else ""
    if await _settled_allocation(db, academy_id, holder_id or pid):
        return None
    reasons: list[str] = []
    if holder is None:
        reasons.append("not in ledger_payments (checkout from before the ledger)")
    elif holder_id != pid:
        reasons.append(f"payment intent already held by ledger payment {holder_id}")
    refunded = int(pay.get("refunded_cents") or 0)
    if refunded or pay.get("status") in ("refunded", "partially_refunded"):
        reasons.append(f"refunded {refunded} cents ({pay.get('status')})")
    if not pi:
        reasons.append("no payment intent")

    snapshot = await db["billing_calculation_snapshots"].find_one(
        {"academy_id": academy_id, "snapshot_id": pay.get("calculation_snapshot_id")}
    )
    period = str((snapshot or {}).get("billing_period_label") or "")
    snap_cents = (snapshot or {}).get("final_amount_cents")
    amount = int(pay.get("amount_cents") or 0)
    if snapshot is None:
        reasons.append("snapshot missing")
    elif snapshot.get("calculation_type") != "FIRST_MONTH_PRORATION":
        reasons.append(
            f"snapshot is {snapshot.get('calculation_type')}, not a first month"
        )
    elif snap_cents != amount:
        reasons.append(f"payment {amount} cents but snapshot says {snap_cents}")
    if amount <= 0:
        reasons.append("zero amount")

    refs = await _enrollment_refs(db, academy_id, pid)
    if not any(r.get("enrollment_id") for r in refs):
        refs += await _start_month_refs(
            db, academy_id, pay, period, str((snapshot or {}).get("timezone") or "UTC")
        )
    enrolled = [r for r in refs if r.get("enrollment_id")]
    ref = enrolled[0] if len(enrolled) == 1 else {}
    if not enrolled:
        reasons.append(
            "no enrollment: "
            + ("; ".join(r["via"] for r in refs) or "no application or hold")
        )
    elif len(enrolled) > 1:
        reasons.append(
            "several enrollments: " + ", ".join(r["enrollment_id"] for r in enrolled)
        )

    existing = ""
    enrollment_status = ""
    if ref:
        enrollment = await db["enrollments"].find_one(
            {"academy_id": academy_id, "enrollment_id": ref["enrollment_id"]}
        )
        if enrollment is None:
            reasons.append("enrollment row missing")
        else:
            enrollment_status = str(enrollment.get("status") or "")
            if is_not_billed(enrollment):
                reasons.append(
                    f"enrollment not billed ({enrollment.get('billing_type')})"
                )
        if ref.get("parent_id") and ref["parent_id"] != str(pay.get("parent_id") or ""):
            reasons.append("payment parent differs from the enrollment's parent")
        invoices = [
            inv
            async for inv in db["invoices"].find(
                {
                    "academy_id": academy_id,
                    "period": period,
                    "status": {"$ne": "void"},
                    # An invoice made from the family page may carry only the student.
                    "$or": [
                        {"enrollment_id": ref["enrollment_id"]},
                        *(
                            [{"student_id": ref["student_id"]}]
                            if ref.get("student_id")
                            else []
                        ),
                    ],
                }
            )
        ]
        existing = "; ".join(
            f"{i.get('invoice_id')} {i.get('status')} {i.get('total_cents')}c"
            for i in invoices
        )
        if invoices:
            reasons.append("an invoice already exists for this month")

    return {
        "action": "review" if reasons else "apply",
        "reasons": "; ".join(reasons),
        "payment_id": pid,
        "source": str(pay["_source"]),
        "parent_id": str(pay.get("parent_id") or ""),
        "paid_at": str(
            pay.get("paid_at") or pay.get("updated_at") or pay.get("created_at") or ""
        ),
        "amount_cents": str(amount),
        "status": str(pay.get("status") or ""),
        "payment_intent": pi,
        "period": period,
        "snapshot_cents": "" if snap_cents is None else str(snap_cents),
        "enrollment_id": ref.get("enrollment_id", ""),
        "enrollment_status": enrollment_status,
        "student_id": ref.get("student_id", ""),
        "found_via": "; ".join(r["via"] for r in refs),
        "existing_invoices": existing,
    }


async def scan(db: Any, academy_id: str) -> list[dict[str, str]]:
    rows = []
    for pay in (await _candidates(db, academy_id)).values():
        row = await _row(db, academy_id, pay)
        if row is not None:
            rows.append(row)
    # Two paid checkouts for one child-month: recording both would turn the
    # second into an overpayment credit nobody chose.
    months: dict[tuple[str, str], list[dict[str, str]]] = {}
    for row in rows:
        if row["enrollment_id"]:
            months.setdefault((row["enrollment_id"], row["period"]), []).append(row)
    for same in months.values():
        if len(same) > 1:
            for row in same:
                others = ", ".join(r["payment_id"] for r in same if r is not row)
                row["action"] = "review"
                row["reasons"] = "; ".join(
                    filter(None, [row["reasons"], f"same month also paid by {others}"])
                )
    return sorted(rows, key=lambda r: (r["action"], r["paid_at"], r["payment_id"]))


def _write_csv(path: str, rows: list[dict[str, str]]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(
            handle, fieldnames=list(rows[0]) if rows else ["payment_id"]
        )
        writer.writeheader()
        writer.writerows(rows)


async def _apply(db: Any, args: argparse.Namespace, rows: list[dict[str, str]]) -> None:
    from backend.v2.composition.registration_checkout_ledger import (
        compose_record_registration_checkout,
    )
    from backend.v2.contexts.billing.application.use_cases.record_registration_checkout import (
        RecordRegistrationCheckoutCommand,
    )

    record = compose_record_registration_checkout(db)
    for row in rows:
        result = await record.execute(
            RecordRegistrationCheckoutCommand(
                payment_id=row["payment_id"],
                enrollment_id=row["enrollment_id"],
                student_id=row["student_id"],
                parent_id=row["parent_id"],
                actor_id=ACTOR_ID,
            )
        )
        row["applied"] = f"{result.outcome} {result.reason or ''}".strip()
        invoice = (
            await db["invoices"].find_one(
                {"academy_id": args.academy_id, "invoice_id": result.invoice_id}
            )
            or {}
        )
        if (
            result.outcome == "recorded"
            and int(invoice.get("balance_due_cents") or 0) != 0
        ):
            # The one thing a repair must never do: leave a paying family owing.
            row["applied"] += f" WARNING balance_due={invoice.get('balance_due_cents')}"
        print(
            f"  {row['payment_id']}: {row['applied']} invoice={result.invoice_id or '-'}"
        )


async def run(db: Any, args: argparse.Namespace) -> list[dict[str, str]]:
    """Scan, write the CSV, and with ``args.apply`` record the clean rows."""
    from backend.v2.shared.tenancy.context import tenant_scope

    with tenant_scope(args.academy_id):
        rows = await scan(db, args.academy_id)
        clean = [r for r in rows if r["action"] == "apply"]
        print(f"\nPaid checkouts not in the ledger : {len(rows)}")
        print(f"Clean, would be recorded         : {len(clean)}")
        print(f"Left for a human                 : {len(rows) - len(clean)}")
        for row in rows:
            print(
                f"  [{row['action']}] {row['payment_id']} {row['amount_cents']}c {row['period']} "
                f"enrollment={row['enrollment_id'] or '-'} {row['reasons']}"
            )
        if args.apply:
            chosen = set(args.payment_id)
            for missing in sorted(chosen - {r["payment_id"] for r in clean}):
                print(f"  NOT RECORDED {missing}: not a clean row in this scan")
            print("\nRecording the reviewed clean rows:")
            await _apply(db, args, [r for r in clean if r["payment_id"] in chosen])
        else:
            print(
                "\nNothing was written. Re-run with --apply and --payment-id for each "
                "reviewed row to record it."
            )
    _write_csv(args.out, rows)
    print(f"CSV : {args.out}")
    return rows


async def main_async(args: argparse.Namespace) -> int:
    from motor.motor_asyncio import AsyncIOMotorClient

    client = AsyncIOMotorClient(args.mongo_url)
    print(f"Mongo : {args.mongo_url.rsplit('@', 1)[-1]}")
    print(f"DB    : {args.db_name}   academy: {args.academy_id}")
    print(f"Mode  : {'APPLY (writes)' if args.apply else 'READ-ONLY proposal'}")
    try:
        await run(client[args.db_name], args)
    finally:
        client.close()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--mongo-url", default=os.environ.get("MONGO_URL", "mongodb://127.0.0.1:27017")
    )
    parser.add_argument(
        "--db-name", default=os.environ.get("DB_NAME", "academy_manager_local")
    )
    parser.add_argument("--academy-id", required=True)
    parser.add_argument(
        "--out", required=True, help="CSV path; must be outside the repository"
    )
    parser.add_argument(
        "--apply", action="store_true", help="record rows (default: report)"
    )
    parser.add_argument(
        "--payment-id",
        action="append",
        default=[],
        help="a reviewed clean row to record; repeat for each (required with --apply)",
    )
    parser.add_argument(
        "--i-know-this-is-production",
        action="store_true",
        help="required with --apply (a port-forwarded production Mongo looks local)",
    )
    args = parser.parse_args()

    out = os.path.realpath(args.out)
    if out == os.path.realpath(_REPO_ROOT) or out.startswith(
        os.path.realpath(_REPO_ROOT) + os.sep
    ):
        raise SystemExit(
            "REFUSING: --out is inside the repository; the CSV holds family data."
        )
    if args.apply and not args.payment_id:
        raise SystemExit(
            "REFUSING: --apply records only the rows named with --payment-id."
        )
    if args.apply and not args.i_know_this_is_production:
        raise SystemExit(
            "REFUSING: --apply also requires --i-know-this-is-production. Take a backup first."
        )
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    raise SystemExit(main())
