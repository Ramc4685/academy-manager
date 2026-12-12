"""scripts/prod/repair_registration_checkout_payments.py: records only clean
rows, never touches a month that already has an invoice, and converges."""

from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

from backend.v2.tests.contract.test_registration_checkout_ledger_real_mongo import (
    ACAD,
    PAID_AT,
    PARENT,
    _checkout,
)

_SCRIPT = (
    Path(__file__).resolve().parents[4]
    / "scripts"
    / "prod"
    / "repair_registration_checkout_payments.py"
)
_spec = importlib.util.spec_from_file_location("repair_registration_checkout_payments", _SCRIPT)
assert _spec is not None and _spec.loader is not None
repair = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = repair
_spec.loader.exec_module(repair)

pytestmark = pytest.mark.asyncio


async def _approved(db: Any, payment_id: str, enrollment_id: str, **enrollment: Any) -> None:
    await db["onboarding_applications"].insert_one(
        {
            "academy_id": ACAD,
            "application_id": f"app-{payment_id}",
            "parent_user_id": PARENT,
            "status": "APPROVED",
            "payment_id": payment_id,
            "student_id": f"kid-{enrollment_id}",
            "enrollment_id": enrollment_id,
        }
    )
    await db["enrollments"].insert_one(
        {
            "academy_id": ACAD,
            "enrollment_id": enrollment_id,
            "student_id": f"kid-{enrollment_id}",
            "session_id": "sess-1",
            "status": "active",
            "billing_type": "monthly",
            **enrollment,
        }
    )


def _args(tmp_path: Path, *, apply: bool, ids: tuple[str, ...] = ()) -> argparse.Namespace:
    return argparse.Namespace(
        academy_id=ACAD, out=str(tmp_path / "rows.csv"), apply=apply, payment_id=list(ids)
    )


async def test_clean_rows_are_recorded_and_flagged_rows_left_alone(real_db, acad, tmp_path) -> None:
    await _checkout(real_db, payment_id="pay-70", pi="pi_70", cents=7_000)
    await _approved(real_db, "pay-70", "enr-a")
    await _checkout(real_db, payment_id="pay-60", pi="pi_60", cents=6_000)
    await _approved(real_db, "pay-60", "enr-b")
    # The owner already drafted this child's month by hand: a human call.
    await _checkout(real_db, payment_id="pay-s", pi="pi_s", cents=7_000, period="2026-09")
    await _approved(real_db, "pay-s", "enr-s")
    await real_db["invoices"].insert_one(
        {
            "academy_id": ACAD,
            "invoice_id": "inv-draft",
            "enrollment_id": "enr-s",
            "period": "2026-09",
            "status": "draft",
            "parent_id": PARENT,
            "total_cents": 7_000,
            "balance_due_cents": 7_000,
            "currency": "usd",
            "created_at": PAID_AT,
            "updated_at": PAID_AT,
        }
    )
    # A coach's child is deliberately unbilled.
    await _checkout(real_db, payment_id="pay-c", pi="pi_c", cents=5_000)
    await _approved(real_db, "pay-c", "enr-c", billing_type="not_billed")
    # Paid, still awaiting approval: no enrollment to bill yet.
    await _checkout(real_db, payment_id="pay-w", pi="pi_w", cents=5_000)

    dry = {r["payment_id"]: r for r in await repair.run(real_db, _args(tmp_path, apply=False))}

    assert {p for p, r in dry.items() if r["action"] == "apply"} == {"pay-70", "pay-60"}
    assert "an invoice already exists" in dry["pay-s"]["reasons"]
    assert "not billed" in dry["pay-c"]["reasons"]
    assert "no enrollment" in dry["pay-w"]["reasons"]
    assert await real_db["payment_allocations"].count_documents({}) == 0
    assert (tmp_path / "rows.csv").read_text().count("\n") == 6

    # Only what the owner reviewed and named is written.
    await repair.run(real_db, _args(tmp_path, apply=True, ids=("pay-70", "pay-60", "pay-s")))

    for enrollment_id in ("enr-a", "enr-b"):
        invoice = await real_db["invoices"].find_one({"enrollment_id": enrollment_id})
        assert (invoice["status"], invoice["balance_due_cents"]) == ("paid", 0)
    draft = await real_db["invoices"].find_one({"invoice_id": "inv-draft"})
    assert draft["status"] == "draft"
    assert await real_db["invoices"].count_documents({"enrollment_id": {"$in": ["enr-c"]}}) == 0
    audit = await real_db["billing_audit_log"].find_one(
        {"action": "registration_checkout_recorded"}
    )
    assert audit["actor_id"] == repair.ACTOR_ID

    again = await repair.run(real_db, _args(tmp_path, apply=True, ids=("pay-70", "pay-60")))
    assert {r["payment_id"] for r in again} == {"pay-s", "pay-c", "pay-w"}
    assert await real_db["payment_allocations"].count_documents({}) == 2


async def test_an_amount_that_differs_from_the_snapshot_is_flagged(real_db, acad, tmp_path) -> None:
    await _checkout(real_db, payment_id="pay-70", pi="pi_70", cents=7_000)
    await _approved(real_db, "pay-70", "enr-a")
    await real_db["billing_calculation_snapshots"].update_one(
        {"snapshot_id": "snap-pay-70"}, {"$set": {"final_amount_cents": 6_500}}
    )

    (row,) = await repair.run(real_db, _args(tmp_path, apply=True, ids=("pay-70",)))

    assert row["action"] == "review"
    assert "snapshot says 6500" in row["reasons"]
    assert await real_db["invoices"].count_documents({}) == 0


async def test_a_clean_row_nobody_named_is_not_written(real_db, acad, tmp_path) -> None:
    await _checkout(real_db, payment_id="pay-70", pi="pi_70", cents=7_000)
    await _approved(real_db, "pay-70", "enr-a")

    (row,) = await repair.run(real_db, _args(tmp_path, apply=True, ids=("pay-other",)))

    assert row["action"] == "apply"
    assert await real_db["invoices"].count_documents({}) == 0


async def test_an_owner_draft_keyed_only_by_the_student_is_seen(real_db, acad, tmp_path) -> None:
    await _checkout(real_db, payment_id="pay-70", pi="pi_70", cents=7_000)
    await _approved(real_db, "pay-70", "enr-a")
    await real_db["invoices"].insert_one(
        {
            "academy_id": ACAD,
            "invoice_id": "inv-family-page",
            "student_id": "kid-enr-a",
            "enrollment_id": None,
            "parent_id": PARENT,
            "period": "2026-12",
            "status": "draft",
            "total_cents": 7_000,
            "balance_due_cents": 7_000,
            "currency": "usd",
            "created_at": PAID_AT,
            "updated_at": PAID_AT,
        }
    )

    (row,) = await repair.run(real_db, _args(tmp_path, apply=False))

    assert row["action"] == "review"
    assert "inv-family-page" in row["existing_invoices"]


async def test_two_paid_checkouts_for_one_month_go_to_a_person(real_db, acad, tmp_path) -> None:
    await _checkout(real_db, payment_id="pay-1", pi="pi_1", cents=7_000)
    await _checkout(real_db, payment_id="pay-2", pi="pi_2", cents=7_000)
    await _approved(real_db, "pay-1", "enr-a")
    await real_db["onboarding_applications"].update_one(
        {"application_id": "app-pay-1"}, {"$set": {"superseded_payment_ids": ["pay-2"]}}
    )

    rows = await repair.run(real_db, _args(tmp_path, apply=False))

    assert {r["action"] for r in rows} == {"review"}
    assert all("same month also paid" in r["reasons"] for r in rows)
