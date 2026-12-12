"""Put a registration checkout's first month into the ledger (2026-12-12).

Online registration charges the first month through a Stripe Checkout Session
that only writes the legacy ``payments`` row. Approval then stamps the paid
month into ``enrollments.skip_periods`` so no run bills it again (#506), so the
money never reached the ledger: the family billing page showed $0 paid, no
invoice and no last payment for families Stripe had charged.

This runs the moment the enrollment exists (registration approval, or a
paid-then-waitlisted registration whose offer was confirmed). It writes the
same three rows the invoice pay-link path writes: a first-month tuition
invoice for the enrollment and the snapshot's period, a succeeded ledger
payment carrying the checkout's PaymentIntent, and the allocation between
them. Every write is keyed by the legacy payment id, so a retry, a webhook
replay or the repair script converges on the same rows.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Literal, Protocol

from pydantic import BaseModel

from backend.v2.contexts.billing.application.checkout_paid_period import PaymentSnapshotReader
from backend.v2.contexts.billing.application.ports import LedgerRepository
from backend.v2.contexts.billing.application.use_cases.add_invoice_line import AddInvoiceLine
from backend.v2.contexts.billing.application.use_cases.bill_enrollment_period import (
    BillEnrollmentPeriod,
    BillEnrollmentPeriodCommand,
    EnrollmentBillingTarget,
)
from backend.v2.contexts.billing.application.use_cases.checkout_allocation import (
    allocate_checkout_payment_across_invoices,
)
from backend.v2.contexts.billing.domain.billing_audit import BillingAuditEntry
from backend.v2.contexts.billing.domain.ledger import (
    LedgerInvoice,
    LedgerPayment,
    finalize,
    invoice_holds_tuition,
)
from backend.v2.shared.ids import new_ulid

#: A refunded or partly refunded checkout needs a person: recording the full
#: amount would show money the academy no longer holds.
_RECORDABLE_STATUSES = frozenset({"succeeded", "paid"})
_LIVE_INVOICE_STATUSES = {"draft", "open", "partially_paid", "paid", "uncollectible"}

Outcome = Literal["recorded", "already_recorded", "skipped"]


class BillingAuditWriter(Protocol):
    async def append(self, entry: BillingAuditEntry) -> None: ...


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


def ledger_payment_id_for(payment_id: str) -> str:
    return f"ledger-pay-reg:{payment_id}"


class _OneTarget:
    def __init__(self, target: EnrollmentBillingTarget) -> None:
        self._target = target

    async def load(self, enrollment_id: str, period: str) -> EnrollmentBillingTarget | None:
        return self._target if enrollment_id == self._target.enrollment_id else None


class RecordRegistrationCheckoutPayment:
    def __init__(
        self,
        *,
        payments: PaymentSnapshotReader,
        ledger: LedgerRepository,
        add_line: AddInvoiceLine,
        audit: BillingAuditWriter | None = None,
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
        if payment.status not in _RECORDABLE_STATUSES:
            return _skip(f"payment_{payment.status}")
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
        own_ids = {payment.payment_id, ledger_payment_id_for(payment.payment_id)}
        if recorded is not None and recorded.payment_id not in own_ids:
            # Another path (pay link, reconciler, a hand-confirmed legacy match)
            # already holds this charge; allocating it here would count it twice.
            return _skip("payment_intent_already_in_ledger")
        if recorded is not None and await self._ledger.list_allocations_for_payment(
            recorded.payment_id
        ):
            return RecordRegistrationCheckoutResult(
                outcome="already_recorded",
                period=period,
                amount_cents=amount,
                ledger_payment_id=recorded.payment_id,
            )

        # Money side first: if anything below fails, the family is left with
        # an unapplied payment (account credit), never an open invoice for a
        # month they already paid. A retry converges on the same rows.
        now = self._now()
        if recorded is not None and recorded.payment_id == payment.payment_id:
            # Since the Phase 5 freeze the checkout's own row lives in
            # ledger_payments (payment_origin legacy_payment) with nothing
            # allocatable; the PaymentIntent index allows no second row.
            ledger_payment = await self._ledger.arm_legacy_checkout_payment(
                payment.payment_id, paid_at=payment.updated_at, now=now
            )
            if ledger_payment is None:
                raise LookupError(f"ledger row for payment {payment.payment_id} vanished")
        else:
            # An older checkout that only ever reached the legacy collection.
            ledger_payment = await self._ledger.record_payment(
                LedgerPayment(
                    payment_id=ledger_payment_id_for(payment.payment_id),
                    academy_id=payment.academy_id,
                    parent_id=payment.parent_id,
                    amount_cents=amount,
                    unapplied_amount_cents=amount,
                    currency=payment.currency,
                    status="succeeded",
                    payment_method="stripe_checkout",
                    stripe_payment_intent_id=payment.stripe_payment_intent_id,
                    stripe_account_id=payment.stripe_account_id,
                    paid_at=payment.updated_at,
                    metadata={
                        "source": "registration_checkout",
                        "legacy_payment_id": payment.payment_id,
                    },
                    created_at=now,
                    updated_at=now,
                ),
                idempotency_key=f"registration-checkout:{payment.payment_id}",
            )
        if ledger_payment.unapplied_amount_cents < amount:
            # Refunded or spent since the checks above; a person decides.
            return _skip("payment_not_allocatable")
        invoice = await self._first_month_invoice(
            cmd, period=period, amount=amount, academy_id=payment.academy_id
        )
        await allocate_checkout_payment_across_invoices(
            ledger=self._ledger,
            payment=ledger_payment,
            invoices=[invoice],
            amount_cents=amount,
            allocation_key_prefix=f"registration-checkout-alloc:{payment.payment_id}",
        )
        if self._audit is not None:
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
                        "legacy_payment_id": payment.payment_id,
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

    async def _first_month_invoice(
        self, cmd: RecordRegistrationCheckoutCommand, *, period: str, amount: int, academy_id: str
    ) -> LedgerInvoice:
        """The month's live tuition invoice if one exists, else a new one at
        the amount the checkout charged (the snapshot's net, already
        prorated and discounted)."""
        existing = await self._live_tuition_invoice(cmd.enrollment_id, period)
        if existing is None:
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
                    ledger=self._ledger, enrollments=_OneTarget(target), add_line=self._add_line
                ).execute(
                    # The default due window, not the paid date: if the
                    # allocation below fails, a past-due open invoice would be
                    # picked up by autopay and late fees before anyone looks.
                    BillEnrollmentPeriodCommand(enrollment_id=cmd.enrollment_id, period=period)
                )
            except ValueError:
                # A concurrent run invoiced the month between the read above
                # and the write; allocate to that invoice instead.
                existing = await self._live_tuition_invoice(cmd.enrollment_id, period)
                if existing is None:
                    raise
            else:
                existing = await self._ledger.get_invoice(str(created["invoice_id"]))
                if existing is None:
                    raise LookupError("first-month invoice vanished after creation")
        if existing.status == "draft":
            existing = await self._ledger.save_invoice(finalize(existing, now=self._now()))
        return existing

    async def _live_tuition_invoice(self, enrollment_id: str, period: str) -> LedgerInvoice | None:
        lister = getattr(self._ledger, "list_invoices_for_enrollment_period", None)
        live: list[LedgerInvoice]
        if lister is not None:
            live = await lister(enrollment_id, period, statuses=_LIVE_INVOICE_STATUSES)
        else:
            newest = await self._ledger.get_invoice_for_enrollment_period(
                enrollment_id, period, statuses=_LIVE_INVOICE_STATUSES
            )
            live = [newest] if newest is not None else []
        for invoice in live:
            lines = await self._ledger.get_lines_for_invoice(invoice.invoice_id)
            if invoice_holds_tuition(
                (line.line_type for line in lines), total_cents=invoice.total_cents
            ):
                return invoice
        return None


def _skip(reason: str) -> RecordRegistrationCheckoutResult:
    return RecordRegistrationCheckoutResult(outcome="skipped", reason=reason)
