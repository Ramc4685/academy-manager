"""A first month paid at registration checkout reaches the ledger (2026-12-12).

Regression for the 2026-12-11 reconcile: two siblings' registration checkouts
($70 and $60, Dec 2) succeeded in Stripe, approval created both enrollments,
and the family billing page still showed $0 paid with no invoice. The checkout
rows sat in ``ledger_payments`` as ``payment_origin: legacy_payment`` with
nothing allocatable and no invoice to allocate to.

Runs on a real mongod: the PaymentIntent unique index and the allocation
claims are exactly what a permissive fake would hide.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pytest

from backend.v2.composition.registration_checkout_ledger import (
    compose_record_registration_checkout,
)
from backend.v2.contexts.billing.application.use_cases.bill_enrollment_period import (
    BillEnrollmentPeriod,
    BillEnrollmentPeriodCommand,
    EnrollmentBillingTarget,
    KnownBillingTarget,
)
from backend.v2.contexts.billing.application.use_cases.handle_webhook_event import (
    HandleWebhookEvent,
)
from backend.v2.contexts.billing.application.use_cases.record_registration_checkout import (
    RecordRegistrationCheckoutCommand,
)
from backend.v2.contexts.billing.domain.models import Payment
from backend.v2.contexts.billing.domain.proration import BillingCalculationSnapshot
from backend.v2.contexts.billing.infrastructure.fake_stripe_gateway import FakeStripeGateway
from backend.v2.contexts.billing.infrastructure.mongo_billing_ledger_repo import (
    MongoBillingLedgerRepository,
)
from backend.v2.contexts.billing.infrastructure.mongo_payment_repo import MongoPaymentRepository
from backend.v2.tests.contract.test_stripe_webhook_fixture_replay import (
    FakeDedup,
    FakeOutbox,
    FakePaymentRepo,
    FakeSubscriptionRepo,
)

pytestmark = pytest.mark.asyncio

ACAD = "test-academy"
PARENT = "parent-arun"
PAID_AT = datetime(2026, 12, 2, 18, tzinfo=UTC)


async def _snapshot(db: Any, snapshot_id: str, *, cents: int, period: str) -> None:
    year, month = (int(x) for x in period.split("-"))
    start = datetime(year, month, 1, tzinfo=UTC)
    end = datetime(year + month // 12, month % 12 + 1, 1, tzinfo=UTC)
    snapshot = BillingCalculationSnapshot(
        snapshot_id=snapshot_id,
        status="CONSUMED",
        calculation_type="FIRST_MONTH_PRORATION",
        monthly_price_cents=cents * 2,
        billing_period_start=start,
        billing_period_end=end,
        billing_period_label=period,
        timezone="America/Chicago",
        total_eligible_classes=8,
        billable_remaining_classes=4,
        proration_ratio="4/8",
        final_amount_cents=cents,
        included_occurrence_ids=[],
        excluded_occurrences={},
        calculated_at=PAID_AT,
        calculated_by=PARENT,
    )
    await db["billing_calculation_snapshots"].insert_one(
        {**snapshot.model_dump(), "academy_id": ACAD}
    )


async def _checkout(
    db: Any,
    *,
    payment_id: str,
    pi: str,
    cents: int,
    period: str = "2026-12",
    status: str = "succeeded",
    refunded: int = 0,
) -> Payment:
    """A paid registration checkout exactly as production stores it now."""
    snapshot_id = f"snap-{payment_id}"
    await _snapshot(db, snapshot_id, cents=cents, period=period)
    payment = Payment(
        payment_id=payment_id,
        academy_id=ACAD,
        parent_id=PARENT,
        session_id="sess-1",
        stripe_payment_intent_id=pi,
        stripe_checkout_session_id=f"cs_{payment_id}",
        calculation_snapshot_id=snapshot_id,
        amount_cents=cents,
        status=status,  # type: ignore[arg-type]
        refunded_cents=refunded,
        created_at=PAID_AT,
        updated_at=PAID_AT,
    )
    await MongoPaymentRepository(db).save(payment)
    return payment


def _cmd(payment_id: str, enrollment_id: str) -> RecordRegistrationCheckoutCommand:
    return RecordRegistrationCheckoutCommand(
        payment_id=payment_id,
        enrollment_id=enrollment_id,
        student_id=f"kid-{enrollment_id}",
        parent_id=PARENT,
    )


async def _invoice_for(db: Any, enrollment_id: str) -> dict[str, Any]:
    docs = [
        d async for d in db["invoices"].find({"academy_id": ACAD, "enrollment_id": enrollment_id})
    ]
    assert len(docs) == 1, docs
    return docs[0]


async def test_arun_siblings_each_paid_month_lands_on_its_own_invoice(real_db, acad) -> None:
    await _checkout(real_db, payment_id="pay-70", pi="pi_70", cents=7_000)
    await _checkout(real_db, payment_id="pay-60", pi="pi_60", cents=6_000)
    record = compose_record_registration_checkout(real_db)

    first = await record.execute(_cmd("pay-70", "enr-a"))
    second = await record.execute(_cmd("pay-60", "enr-b"))

    assert (first.outcome, first.period, first.amount_cents) == ("recorded", "2026-12", 7_000)
    assert second.outcome == "recorded"
    for enrollment_id, cents, payment_id in (
        ("enr-a", 7_000, "pay-70"),
        ("enr-b", 6_000, "pay-60"),
    ):
        invoice = await _invoice_for(real_db, enrollment_id)
        assert invoice["status"] == "paid"
        assert invoice["total_cents"] == cents
        assert invoice["balance_due_cents"] == 0
        assert invoice["parent_id"] == PARENT
        assert invoice["period"] == "2026-12"
        allocations = [
            a
            async for a in real_db["payment_allocations"].find(
                {"academy_id": ACAD, "invoice_id": invoice["invoice_id"]}
            )
        ]
        # Never cross-allocated: each child's checkout pays only its own month.
        assert [(a["payment_id"], a["amount_cents"]) for a in allocations] == [(payment_id, cents)]
    # The checkout's own row is the ledger payment: no second row per intent.
    assert await real_db["ledger_payments"].count_documents({"academy_id": ACAD}) == 2
    row = await real_db["ledger_payments"].find_one({"payment_id": "pay-70"})
    assert row["unapplied_amount_cents"] == 0
    assert row["paid_at"] is not None
    assert (
        await real_db["billing_audit_log"].count_documents(
            {"action": "registration_checkout_recorded"}
        )
        == 2
    )


async def test_replay_converges_on_the_same_rows(real_db, acad) -> None:
    await _checkout(real_db, payment_id="pay-70", pi="pi_70", cents=7_000)
    record = compose_record_registration_checkout(real_db)

    await record.execute(_cmd("pay-70", "enr-a"))
    again = await record.execute(_cmd("pay-70", "enr-a"))

    assert again.outcome == "already_recorded"
    assert await real_db["invoices"].count_documents({"academy_id": ACAD}) == 1
    assert await real_db["payment_allocations"].count_documents({"academy_id": ACAD}) == 1
    assert (await _invoice_for(real_db, "enr-a"))["status"] == "paid"


async def test_a_checkout_only_in_the_old_payments_collection_is_left_for_a_person(
    real_db, acad
) -> None:
    await _snapshot(real_db, "snap-old", cents=7_000, period="2026-09")
    await real_db["payments"].insert_one(
        {
            "academy_id": ACAD,
            "payment_id": "pay-sept",
            "parent_id": PARENT,
            "session_id": "sess-1",
            "stripe_payment_intent_id": "pi_sept",
            "calculation_snapshot_id": "snap-old",
            "amount_cents": 7_000,
            "status": "paid",
            "created_at": PAID_AT,
            "updated_at": PAID_AT,
        }
    )

    result = await compose_record_registration_checkout(real_db).execute(_cmd("pay-sept", "enr-s"))

    # A second payment row would be invisible to refunds; the repair script lists it.
    assert (result.outcome, result.reason) == ("skipped", "payment_not_in_ledger")
    assert await real_db["invoices"].count_documents({}) == 0
    assert await real_db["ledger_payments"].count_documents({}) == 0


async def test_a_refunded_checkout_is_left_for_a_person(real_db, acad) -> None:
    await _checkout(
        real_db, payment_id="pay-r", pi="pi_r", cents=7_000, status="refunded", refunded=7_000
    )

    result = await compose_record_registration_checkout(real_db).execute(_cmd("pay-r", "enr-r"))

    assert (result.outcome, result.reason) == ("skipped", "payment_refunded")
    assert await real_db["invoices"].count_documents({}) == 0


async def test_a_charge_already_held_by_another_ledger_payment_is_not_counted_twice(
    real_db, acad
) -> None:
    await _snapshot(real_db, "snap-70", cents=7_000, period="2026-12")
    await real_db["payments"].insert_one(
        {
            "academy_id": ACAD,
            "payment_id": "pay-70",
            "parent_id": PARENT,
            "session_id": "sess-1",
            "stripe_payment_intent_id": "pi_70",
            "calculation_snapshot_id": "snap-70",
            "amount_cents": 7_000,
            "status": "paid",
            "created_at": PAID_AT,
            "updated_at": PAID_AT,
        }
    )
    # A hand-confirmed match recorded the same charge under its own id first.
    await real_db["ledger_payments"].insert_one(
        {
            "academy_id": ACAD,
            "payment_id": "legacy-match:ch_1:inv-x",
            "parent_id": PARENT,
            "stripe_payment_intent_id": "pi_70",
            "amount_cents": 7_000,
            "unapplied_amount_cents": 7_000,
            "status": "succeeded",
            "currency": "usd",
            "created_at": PAID_AT,
            "updated_at": PAID_AT,
        }
    )

    result = await compose_record_registration_checkout(real_db).execute(_cmd("pay-70", "enr-a"))

    assert (result.outcome, result.reason) == ("skipped", "payment_intent_already_in_ledger")
    assert await real_db["invoices"].count_documents({}) == 0


async def test_an_existing_tuition_invoice_for_the_month_is_paid_not_duplicated(
    real_db, acad
) -> None:
    await _checkout(real_db, payment_id="pay-70", pi="pi_70", cents=7_000)
    record = compose_record_registration_checkout(real_db)
    # Someone billed the month by hand before the checkout was recorded.
    await BillEnrollmentPeriod(
        ledger=MongoBillingLedgerRepository(real_db),
        enrollments=KnownBillingTarget(
            EnrollmentBillingTarget(
                enrollment_id="enr-a",
                academy_id=ACAD,
                student_id="kid-enr-a",
                parent_id=PARENT,
                monthly_price_cents=7_000,
            )
        ),
        add_line=record._add_line,
    ).execute(BillEnrollmentPeriodCommand(enrollment_id="enr-a", period="2026-12"))

    result = await record.execute(_cmd("pay-70", "enr-a"))

    assert result.outcome == "recorded"
    invoice = await _invoice_for(real_db, "enr-a")
    assert (invoice["status"], invoice["balance_due_cents"]) == ("paid", 0)


async def test_a_refund_after_recording_reaches_the_paid_invoice(real_db, acad) -> None:
    payment = await _checkout(real_db, payment_id="pay-70", pi="pi_70", cents=7_000)
    await compose_record_registration_checkout(real_db).execute(_cmd("pay-70", "enr-a"))
    legacy = FakePaymentRepo()
    legacy.seed(payment)
    outbox = FakeOutbox()
    handler = HandleWebhookEvent(
        stripe=FakeStripeGateway(),
        dedup=FakeDedup(),
        payments=legacy,
        subscriptions=FakeSubscriptionRepo(),
        outbox=outbox,
        academy_id=ACAD,
        billing_ledger=MongoBillingLedgerRepository(real_db),
    )
    event = {
        "id": "evt_refund_reg",
        "type": "charge.refunded",
        "livemode": False,
        "data": {
            "object": {
                "id": "ch_70",
                "object": "charge",
                "payment_intent": "pi_70",
                "amount": 7_000,
                "amount_refunded": 7_000,
                "currency": "usd",
            }
        },
    }

    await handler.execute(json.dumps(event).encode(), "test_signature")
    await handler.execute(json.dumps(event).encode(), "test_signature")

    invoice = await _invoice_for(real_db, "enr-a")
    assert invoice["refunded_cents"] == 7_000
    refunded = [e for e in outbox.events if e.name == "Billing.PaymentRefunded"]
    assert len(refunded) == 1


async def test_a_partly_refunded_checkout_is_left_for_a_person(real_db, acad) -> None:
    await _checkout(real_db, payment_id="pay-p", pi="pi_p", cents=7_000, refunded=2_000)

    result = await compose_record_registration_checkout(real_db).execute(_cmd("pay-p", "enr-p"))

    assert (result.outcome, result.reason) == ("skipped", "payment_partly_refunded")
    assert await real_db["invoices"].count_documents({}) == 0


async def test_a_month_already_billed_at_another_figure_is_left_alone(real_db, acad) -> None:
    await _checkout(real_db, payment_id="pay-70", pi="pi_70", cents=7_000)
    record = compose_record_registration_checkout(real_db)
    await BillEnrollmentPeriod(
        ledger=MongoBillingLedgerRepository(real_db),
        enrollments=KnownBillingTarget(
            EnrollmentBillingTarget(
                enrollment_id="enr-a",
                academy_id=ACAD,
                student_id="kid-enr-a",
                parent_id=PARENT,
                monthly_price_cents=15_000,
            )
        ),
        add_line=record._add_line,
    ).execute(BillEnrollmentPeriodCommand(enrollment_id="enr-a", period="2026-12"))

    result = await record.execute(_cmd("pay-70", "enr-a"))

    # Paying $70 toward $150 would leave a family that paid owing $80.
    assert (result.outcome, result.reason) == ("skipped", "month_already_invoiced")
    invoice = await _invoice_for(real_db, "enr-a")
    assert (invoice["status"], invoice["balance_due_cents"]) == ("draft", 15_000)
    assert await real_db["payment_allocations"].count_documents({}) == 0


async def test_a_failed_allocation_leaves_only_a_draft_and_a_retry_finishes(
    real_db, acad, monkeypatch
) -> None:
    await _checkout(real_db, payment_id="pay-70", pi="pi_70", cents=7_000)
    record = compose_record_registration_checkout(real_db)

    async def boom(**_: object) -> None:
        raise RuntimeError("deploy restart mid-allocation")

    monkeypatch.setattr(record._ledger, "allocate_payment", boom)
    with pytest.raises(RuntimeError):
        await record.execute(_cmd("pay-70", "enr-a"))
    # A draft is never emailed and never charged by autopay.
    assert (await _invoice_for(real_db, "enr-a"))["status"] == "draft"
    monkeypatch.undo()

    retried = await record.execute(_cmd("pay-70", "enr-a"))

    assert retried.outcome == "recorded"
    invoice = await _invoice_for(real_db, "enr-a")
    assert (invoice["status"], invoice["balance_due_cents"]) == ("paid", 0)
    assert invoice["finalized_at"] is not None


async def test_a_claim_left_pending_by_a_crash_is_settled_on_retry(
    real_db, acad, monkeypatch
) -> None:
    """The process died after the allocation claim row was written and before
    the invoice was updated: a retry must settle the claim, not trust it."""
    await _checkout(real_db, payment_id="pay-70", pi="pi_70", cents=7_000)
    record = compose_record_registration_checkout(real_db)
    real_claim = record._ledger._claim_and_apply_allocation

    async def die_after_claim(**kwargs: Any) -> None:
        await real_db["payment_allocations"].insert_one(
            {
                "allocation_id": "alloc-crashed",
                "academy_id": ACAD,
                "payment_id": kwargs["payment_id"],
                "invoice_id": kwargs["invoice_id"],
                "amount_cents": kwargs["amount_cents"],
                "idempotency_key": kwargs["idempotency_key"],
                "allocation_state": "pending",
                "claimed_at": PAID_AT,
                "created_at": PAID_AT,
            }
        )
        raise RuntimeError("process killed after the claim insert")

    monkeypatch.setattr(record._ledger, "_claim_and_apply_allocation", die_after_claim)
    with pytest.raises(RuntimeError):
        await record.execute(_cmd("pay-70", "enr-a"))
    monkeypatch.setattr(record._ledger, "_claim_and_apply_allocation", real_claim)

    retried = await record.execute(_cmd("pay-70", "enr-a"))

    assert retried.outcome == "recorded"
    invoice = await _invoice_for(real_db, "enr-a")
    assert (invoice["status"], invoice["balance_due_cents"]) == ("paid", 0)
    claim = await real_db["payment_allocations"].find_one({"allocation_id": "alloc-crashed"})
    assert claim["allocation_state"] != "pending"


async def test_arming_again_after_recording_mints_no_money(real_db, acad) -> None:
    await _checkout(real_db, payment_id="pay-70", pi="pi_70", cents=7_000)
    await compose_record_registration_checkout(real_db).execute(_cmd("pay-70", "enr-a"))

    again = await MongoBillingLedgerRepository(real_db).arm_legacy_checkout_payment(
        "pay-70", paid_at=PAID_AT, now=PAID_AT
    )

    assert again is not None and again.unapplied_amount_cents == 0


async def test_a_paid_waitlisted_registration_records_its_month_on_activation(
    real_db, acad
) -> None:
    from datetime import timedelta

    from backend.v2.composition.pending_seat_billing import PendingSeatActivationBilling
    from backend.v2.composition.registration_checkout_ledger import LedgerRegistrationCheckout
    from backend.v2.contexts.enrollment.domain.pending_seat import PendingSeat

    await _checkout(real_db, payment_id="pay-70", pi="pi_70", cents=7_000)
    await real_db["enrollments"].insert_one(
        {
            "academy_id": ACAD,
            "enrollment_id": "enr-w",
            "student_id": "kid-w",
            "session_id": "sess-1",
            "status": "active",
        }
    )

    class _SameMonth:
        async def period_now(self, session_id: str) -> str:
            return "2026-12"

    billing = PendingSeatActivationBilling(
        db=real_db,
        invoicer=_SameMonth(),  # type: ignore[arg-type]
        checkout_ledger=LedgerRegistrationCheckout(compose_record_registration_checkout(real_db)),
    )
    await billing.after_activation(
        PendingSeat(
            hold_id="hold-1",
            academy_id=ACAD,
            session_id="sess-1",
            student_id="kid-w",
            parent_id=PARENT,
            source="waitlist_offer",
            enrollment_id="enr-w",
            period="2026-12",
            checkout_payment_id="pay-70",
            status="activated",
            expires_at=PAID_AT + timedelta(days=1),
            created_at=PAID_AT,
        )
    )

    invoice = await _invoice_for(real_db, "enr-w")
    assert (invoice["status"], invoice["total_cents"]) == ("paid", 7_000)
    enrollment = await real_db["enrollments"].find_one({"enrollment_id": "enr-w"})
    assert enrollment["skip_periods"] == ["2026-12"]
