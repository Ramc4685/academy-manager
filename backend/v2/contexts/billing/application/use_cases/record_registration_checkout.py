"""Put a registration checkout's first month into the ledger (2026-12-12).

Online registration charges the first month through a Stripe Checkout Session.
Since the Phase 5 freeze the payment row lands in ``ledger_payments`` as
``payment_origin: legacy_payment`` with nothing allocatable, and approval
stamps the paid month into ``enrollments.skip_periods`` so no run bills it
again (#506). So the money never reached an invoice: the family billing page
showed $0 paid, no invoice and no last payment for families Stripe had charged.

This runs the moment the enrollment exists (registration approval, or a
paid-then-waitlisted registration whose offer was confirmed) and writes what
the invoice pay-link path writes: a first-month tuition invoice at the amount
charged, paid by the checkout's own ledger row. The allocation lands while the
invoice is still a draft, so a failure part-way leaves a draft (never emailed,
never charged), and a retry converges on the same rows through the same keys.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel

from backend.v2.contexts.billing.application.checkout_paid_period import PaymentSnapshotReader
from backend.v2.contexts.billing.application.ports import LedgerRepository
from backend.v2.contexts.billing.application.use_cases.add_invoice_line import AddInvoiceLine
from backend.v2.contexts.billing.application.use_cases.bill_enrollment_period import (
    BillEnrollmentPeriod,
    BillEnrollmentPeriodCommand,
    EnrollmentBillingTarget,
    KnownBillingTarget,
    live_period_invoices,
)
from backend.v2.contexts.billing.application.use_cases.invoice_prefix import (
    BillingAuditAppender,
)
from backend.v2.contexts.billing.domain.billing_audit import BillingAuditEntry
from backend.v2.contexts.billing.domain.ledger import LedgerInvoice, invoice_holds_tuition
from backend.v2.shared.ids import new_ulid

log = logging.getLogger(__name__)

#: Statuses of an attempt that never took the parent's money, so a caller may
#: try the application's other (superseded) attempts.
UNPAID_SKIPS = frozenset(
    {"payment_not_found", "payment_pending", "payment_failed", "payment_expired"}
)

Outcome = Literal["recorded", "already_recorded", "skipped"]


class RecordRegistrationCheckoutCommand(BaseModel):
    model_config = {"frozen": True}

    payment_id: str
    enrollment_id: str
    student_id: str
    parent_id: str
    actor_id: str = "system"


class RecordRegistrationCheckoutResult(BaseModel):
    model_config = {"frozen": True}

    outcome: Outcome
    reason: str | None = None
    period: str | None = None
    amount_cents: int = 0
    invoice_id: str | None = None
    ledger_payment_id: str | None = None


class RecordRegistrationCheckoutPayment:
    def __init__(
        self,
        *,
        payments: PaymentSnapshotReader,
        ledger: LedgerRepository,
        add_line: AddInvoiceLine,
        audit: BillingAuditAppender,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._payments = payments
        self._ledger = ledger
        self._add_line = add_line
        self._audit = audit
        self._now = clock

    async def execute(
        self, cmd: RecordRegistrationCheckoutCommand
    ) -> RecordRegistrationCheckoutResult:
        payment = await self._payments.get(cmd.payment_id)
        if payment is None:
            return _skip("payment_not_found")
        if payment.status not in ("succeeded", "paid"):
            return _skip(f"payment_{payment.status}")
        if payment.refunded_cents > 0:
            # Recording the full amount would show money the academy no longer holds.
            return _skip("payment_partly_refunded")
        if payment.parent_id != cmd.parent_id:
            return _skip("parent_mismatch")
        if payment.amount_cents <= 0:
            return _skip("zero_amount")
        snapshot = (
            await self._payments.get_snapshot(payment.calculation_snapshot_id)
            if payment.calculation_snapshot_id
            else None
        )
        if snapshot is None or snapshot.calculation_type != "FIRST_MONTH_PRORATION":
            return _skip("no_first_month_snapshot")
        period = snapshot.billing_period_label
        amount = payment.amount_cents
        if not payment.stripe_payment_intent_id:
            return _skip("no_payment_intent")
        recorded = await self._ledger.get_payment_by_stripe_payment_intent_id(
            payment.stripe_payment_intent_id
        )
        if recorded is None:
            # A checkout from before ledger payments existed: the repair script
            # lists it for a person rather than minting a second payment row.
            return _skip("payment_not_in_ledger")
        if recorded.payment_id != payment.payment_id:
            # Another path (pay link, reconciler, a hand-confirmed legacy match)
            # already holds this charge; allocating it here would count it twice.
            return _skip("payment_intent_already_in_ledger")

        key_prefix = f"registration-checkout-alloc:{payment.payment_id}"
        existing = await self._tuition_invoice(cmd.enrollment_id, period)
        ours = None
        if existing is not None:
            ours = await self._ledger.get_payment_allocation_by_idempotency_key(
                f"{key_prefix}:{existing.invoice_id}"
            )
            if ours is None and (
                existing.total_cents != amount or existing.balance_due_cents != amount
            ):
                # Paying a month billed at another figure would leave a balance
                # due or an unasked-for credit for a family that paid: a person
                # decides.
                return _skip("month_already_invoiced")
            if ours is not None and existing.status == "paid":
                return RecordRegistrationCheckoutResult(
                    outcome="already_recorded",
                    period=period,
                    amount_cents=amount,
                    invoice_id=existing.invoice_id,
                    ledger_payment_id=recorded.payment_id,
                )

        now = self._now()
        ledger_payment = await self._ledger.arm_legacy_checkout_payment(
            payment.payment_id, paid_at=payment.created_at, now=now
        )
        if ledger_payment is None:
            return _skip("payment_not_in_ledger")
        invoice = existing or await self._new_draft(
            cmd, period=period, amount=amount, academy_id=payment.academy_id
        )
        if invoice is None:
            return _skip("month_already_invoiced")
        if ours is None and ledger_payment.unapplied_amount_cents < amount:
            # Spent or refunded since the checks above; a person decides.
            return _skip("payment_not_allocatable")
        # allocate_payment, not a lookup by key: a claim left pending by a crash
        # is only settled (or taken over past its lease) by allocating again.
        await self._ledger.allocate_payment(
            payment_id=ledger_payment.payment_id,
            invoice_id=invoice.invoice_id,
            amount_cents=amount,
            idempotency_key=f"{key_prefix}:{invoice.invoice_id}",
        )
        paid = await self._ledger.get_invoice(invoice.invoice_id)
        if paid is None or paid.status != "paid":
            log.warning(
                "registration_checkout_invoice_not_paid",
                extra={"enrollment_id": cmd.enrollment_id, "invoice_id": invoice.invoice_id},
            )
            return _skip("allocation_unsettled")
        if paid.finalized_at is None:
            await self._ledger.save_invoice(
                paid.model_copy(update={"finalized_at": now, "updated_at": now})
            )
        await self._audit.append(
            BillingAuditEntry(
                audit_id=new_ulid(),
                academy_id=payment.academy_id,
                action="registration_checkout_recorded",
                actor_id=cmd.actor_id,
                at=now,
                invoice_id=invoice.invoice_id,
                payment_id=ledger_payment.payment_id,
                parent_id=payment.parent_id,
                reason="first month paid at registration checkout",
                after={
                    "enrollment_id": cmd.enrollment_id,
                    "period": period,
                    "amount_cents": amount,
                },
            )
        )
        return RecordRegistrationCheckoutResult(
            outcome="recorded",
            period=period,
            amount_cents=amount,
            invoice_id=invoice.invoice_id,
            ledger_payment_id=ledger_payment.payment_id,
        )

    async def _new_draft(
        self, cmd: RecordRegistrationCheckoutCommand, *, period: str, amount: int, academy_id: str
    ) -> LedgerInvoice | None:
        """A draft first-month invoice at the amount the checkout charged (the
        snapshot's net, already prorated and discounted). None when a
        concurrent run billed the month first."""
        target = EnrollmentBillingTarget(
            enrollment_id=cmd.enrollment_id,
            academy_id=academy_id,
            student_id=cmd.student_id,
            parent_id=cmd.parent_id,
            monthly_price_cents=amount,
            tuition_description=f"Monthly tuition {period} (paid at registration)",
        )
        try:
            created = await BillEnrollmentPeriod(
                ledger=self._ledger, enrollments=KnownBillingTarget(target), add_line=self._add_line
            ).execute(BillEnrollmentPeriodCommand(enrollment_id=cmd.enrollment_id, period=period))
        except ValueError:
            log.info(
                "registration_checkout_month_billed_concurrently",
                extra={"enrollment_id": cmd.enrollment_id},
            )
            return None
        return await self._ledger.get_invoice(str(created["invoice_id"]))

    async def _tuition_invoice(self, enrollment_id: str, period: str) -> LedgerInvoice | None:
        for invoice in await live_period_invoices(self._ledger, enrollment_id, period):
            lines = await self._ledger.get_lines_for_invoice(invoice.invoice_id)
            if invoice_holds_tuition(
                (line.line_type for line in lines), total_cents=invoice.total_cents
            ):
                return invoice
        return None


def _skip(reason: str) -> RecordRegistrationCheckoutResult:
    return RecordRegistrationCheckoutResult(outcome="skipped", reason=reason)
