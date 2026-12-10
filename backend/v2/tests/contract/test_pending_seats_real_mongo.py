"""Pay-first seat holds on a real mongod (2026-12-08).

The hold repo's compare-and-set and its one-open-hold index, and the billing
adapter: the first month is invoiced under the enrollment id the row will get
on payment, a paid checkout for the month is never charged twice, and the
ledger status maps to the hold's view of "paid".
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pymongo.errors import DuplicateKeyError

from backend.v2.composition.pending_seat_billing import compose_pending_seats
from backend.v2.contexts.billing.infrastructure.fake_stripe_gateway import FakeStripeGateway
from backend.v2.contexts.enrollment.application.use_cases.pending_seats import HoldSeatCommand
from backend.v2.contexts.enrollment.domain.pending_seat import PendingSeat
from backend.v2.contexts.enrollment.infrastructure.mongo_pending_seat_repo import (
    MongoPendingSeatRepository,
)

pytestmark = pytest.mark.asyncio

ACAD = "test-academy"
PRICE = 10_000
NOW = datetime.now(UTC)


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
            "amount_cents": PRICE,
            "days_of_week": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
            "start_time": "17:00",
            "end_time": "18:00",
            "start_date": "2026-01-01",
            "end_date": "2030-12-31",
            "status": "active",
            "capacity": 4,
            "reserved_seats": 1,
            "timezone": "America/Chicago",
        }
    )


def _hold(hold_id: str = "hold-1", **fields: Any) -> PendingSeat:
    return PendingSeat(
        hold_id=hold_id,
        academy_id=ACAD,
        session_id="sess-1",
        student_id="st-1",
        parent_id="parent-1",
        source="roster_add",
        enrollment_id=f"enr-{hold_id}",
        expires_at=NOW + timedelta(hours=48),
        created_at=NOW,
        **fields,
    )


def _services(db: Any, sent: list[str], voided: list[str], stripe: Any = None) -> Any:
    async def send(invoice_id: str) -> dict[str, Any]:
        sent.append(invoice_id)
        return {}

    async def void(*, invoice_id: str, reason: str, actor_id: str | None = None) -> None:
        voided.append(invoice_id)
        await db["invoices"].update_one(
            {"academy_id": ACAD, "invoice_id": invoice_id}, {"$set": {"status": "void"}}
        )

    class _Promote:
        async def execute(self, session_id: str) -> None:
            return None

    return compose_pending_seats(
        db, send_invoice=send, void_invoice=void, promote=_Promote(), stripe=stripe
    )


async def test_one_open_hold_per_child_and_class(real_db, acad) -> None:
    repo = MongoPendingSeatRepository(real_db)
    await repo.add(_hold("hold-1"))

    with pytest.raises(DuplicateKeyError):
        await repo.add(_hold("hold-2"))

    assert await repo.transition("hold-1", expected="pending", to="expired")
    await repo.add(_hold("hold-3"))  # a closed hold no longer blocks
    assert not await repo.transition("hold-1", expected="pending", to="cancelled")
    found = await repo.find_pending_for_session_student("sess-1", "st-1")
    assert found is not None and found.hold_id == "hold-3"
    assert [h.hold_id for h in await repo.list_open()] == ["hold-3"]


async def test_hold_invoices_the_first_month_under_the_future_enrollment_id(real_db, acad) -> None:
    await _seed(real_db)
    sent: list[str] = []
    voided: list[str] = []
    services = _services(real_db, sent, voided)

    result = await services.hold.execute(
        HoldSeatCommand(
            session_id="sess-1", student_id="st-1", parent_id="parent-1", source="roster_add"
        )
    )

    hold = result.hold
    assert result.activated_enrollment_id is None
    invoice = await real_db["invoices"].find_one(
        {"academy_id": ACAD, "invoice_id": hold.invoice_id}
    )
    assert invoice is not None
    assert invoice["enrollment_id"] == hold.enrollment_id
    assert 0 < invoice["total_cents"] <= PRICE
    assert hold.amount_cents == invoice["total_cents"]
    assert sent == [hold.invoice_id]
    assert await real_db["enrollments"].count_documents({}) == 0

    # Paid: the sweep activates the row under the invoiced id.
    await real_db["invoices"].update_one(
        {"invoice_id": hold.invoice_id}, {"$set": {"status": "paid", "balance_due_cents": 0}}
    )
    totals = await services.process.execute()
    assert totals["activated"] == 1
    row = await real_db["enrollments"].find_one({"enrollment_id": hold.enrollment_id})
    assert row is not None and row["status"] == "active"


async def test_a_month_paid_at_checkout_is_not_charged_again(real_db, acad) -> None:
    await _seed(real_db)
    period = NOW.astimezone().strftime("%Y-%m")
    await real_db["billing_calculation_snapshots"].insert_one(
        {
            "academy_id": ACAD,
            "snapshot_id": "snap-checkout",
            "billing_period_label": period,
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
            "created_at": NOW,
            "updated_at": NOW,
        }
    )
    # The payment is found through st-1's own registration, never by parent.
    await real_db["onboarding_applications"].insert_one(
        {
            "academy_id": ACAD,
            "application_id": "app-1",
            "status": "WAITLISTED",
            "student_id": "st-1",
            "selected_session_id": "sess-1",
            "payment_id": "pay-1",
            "waitlist_id": "wl-1",
        }
    )
    services = _services(real_db, [], [])

    result = await services.hold.execute(
        HoldSeatCommand(
            session_id="sess-1",
            student_id="st-1",
            parent_id="parent-1",
            source="waitlist_offer",
            waitlist_id="wl-1",
        )
    )

    assert result.hold.invoice_id is None
    assert result.activated_enrollment_id == result.hold.enrollment_id
    assert await real_db["invoices"].count_documents({}) == 0
    row = await real_db["enrollments"].find_one({"enrollment_id": result.hold.enrollment_id})
    assert period in row["skip_periods"]  # no later run bills it again

    # A sibling in the same class never rides on st-1's payment.
    second = await services.hold.execute(
        HoldSeatCommand(
            session_id="sess-1",
            student_id="st-2",
            parent_id="parent-1",
            source="waitlist_offer",
            waitlist_id="wl-2",
        )
    )
    assert second.hold.invoice_id is not None


async def test_expired_hold_voids_and_frees_the_seat(real_db, acad) -> None:
    await _seed(real_db)
    voided: list[str] = []
    services = _services(real_db, [], voided)
    result = await services.hold.execute(
        HoldSeatCommand(
            session_id="sess-1", student_id="st-1", parent_id="parent-1", source="roster_add"
        )
    )
    await real_db["pending_seats"].update_one(
        {"hold_id": result.hold.hold_id},
        {"$set": {"expires_at": NOW - timedelta(minutes=1)}},
    )

    totals = await services.process.execute()

    assert totals["expired"] == 1
    assert voided == [result.hold.invoice_id]
    session = await real_db["sessions"].find_one({"session_id": "sess-1"})
    assert session["reserved_seats"] == 0


async def test_a_hold_is_not_expired_while_the_family_is_on_the_payment_page(real_db, acad) -> None:
    await _seed(real_db)
    voided: list[str] = []
    services = _services(real_db, [], voided)
    result = await services.hold.execute(
        HoldSeatCommand(
            session_id="sess-1", student_id="st-1", parent_id="parent-1", source="roster_add"
        )
    )
    await real_db["pending_seats"].update_one(
        {"hold_id": result.hold.hold_id},
        {"$set": {"expires_at": NOW - timedelta(minutes=1)}},
    )
    # The parent opened Stripe Checkout a minute ago; no attempt row exists yet.
    await real_db["invoices"].update_one(
        {"invoice_id": result.hold.invoice_id},
        {
            "$set": {
                "checkout_hold_session_id": "cs_live",
                "checkout_hold_started_at": NOW - timedelta(minutes=1),
            }
        },
    )

    totals = await services.process.execute()

    assert totals["expired"] == 0
    assert voided == []
    hold = await real_db["pending_seats"].find_one({"hold_id": result.hold.hold_id})
    assert hold["status"] == "pending"


async def _held_with_open_page(db: Any, services: Any) -> Any:
    result = await services.hold.execute(
        HoldSeatCommand(
            session_id="sess-1", student_id="st-1", parent_id="parent-1", source="roster_add"
        )
    )
    # The emailed link opened a Stripe page a minute ago.
    await db["invoices"].update_one(
        {"invoice_id": result.hold.invoice_id},
        {
            "$set": {
                "checkout_hold_session_id": "cs_live",
                "checkout_hold_started_at": NOW - timedelta(minutes=1),
            }
        },
    )
    return result.hold


@pytest.mark.parametrize("closable", [True, False])
async def test_a_staff_cancel_closes_the_open_payment_page_before_voiding(
    real_db, acad, closable: bool
) -> None:
    await _seed(real_db)
    stripe = FakeStripeGateway()
    if not closable:
        stripe.unexpirable_checkouts.add("cs_live")  # completed: money may be arriving
    voided: list[str] = []
    services = _services(real_db, [], voided, stripe=stripe)
    hold = await _held_with_open_page(real_db, services)

    cancelled = await services.cancel.execute(hold.hold_id, reason="cancelled_by_staff")

    doc = await real_db["pending_seats"].find_one({"hold_id": hold.hold_id})
    invoice = await real_db["invoices"].find_one({"invoice_id": hold.invoice_id})
    if closable:
        assert cancelled is True and stripe.expired_checkouts == ["cs_live"]
        assert voided == [hold.invoice_id] and doc["status"] == "cancelled"
        assert invoice.get("checkout_hold_session_id") is None
    else:
        assert cancelled is False and voided == [] and doc["status"] == "pending"
        assert invoice["checkout_hold_session_id"] == "cs_live"


async def test_a_reused_enrollment_id_is_priced_again_after_its_invoice_was_voided(
    real_db, acad
) -> None:
    await _seed(real_db)
    voided: list[str] = []
    services = _services(real_db, [], voided)
    cmd = HoldSeatCommand(
        session_id="sess-1",
        student_id="st-1",
        parent_id="parent-1",
        source="waitlist_offer",
        existing_enrollment_id="enr-old",
    )
    first = await services.hold.execute(cmd)
    assert await services.cancel.execute(first.hold.hold_id) is True
    assert voided == [first.hold.invoice_id]

    again = await services.hold.execute(cmd)

    assert again.hold.invoice_id is not None
    assert again.hold.amount_cents == first.hold.amount_cents > 0
