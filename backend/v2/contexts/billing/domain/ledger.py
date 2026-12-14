"""Billing ledger domain objects.

The ledger separates invoice truth from payment truth. Payments can be
allocated partially, and any overpayment becomes an account credit entry.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

from backend.v2.contexts.billing.domain.models import CreditLedgerEntry

InvoiceStatus = Literal["draft", "open", "partially_paid", "paid", "void"]

#: ``InvoiceLine.source_type`` of a recurring tuition discount line (#244). The
#: monthly generator also mirrors that amount in the header's ``discount_cents``.
TUITION_DISCOUNT_SOURCE_TYPE = "tuition_discount"

#: ``InvoiceLine.source_type`` of account credit spent on an invoice (a negative
#: line). Credit settles part of the charge rather than repricing it, so
#: ``recompute_totals`` keeps it out of the subtotal and takes it off the total,
#: the same place ``discount_cents`` comes off.
ACCOUNT_CREDIT_SOURCE_TYPE = "account_credit"
LedgerPaymentStatus = Literal[
    "pending", "succeeded", "failed", "refunded", "partially_refunded", "voided"
]
#: Statuses that mean real money settled against this payment. Voiding one of
#: these is only a correction when no provider ever moved funds — see
#: :func:`void_payment`.
SETTLED_PAYMENT_STATUSES: frozenset[str] = frozenset(
    {"succeeded", "refunded", "partially_refunded"}
)
# Which parent-facing message a successful delivery actually was. Stamped at
# send time (issue #692) because the enrollment's autopay status drifts: a
# family emailed a pay link in March and switched autopay on in April would
# otherwise re-read as an April-style autopay notice in March's Month close.
DeliveryKind = Literal["invoice_email", "autopay_notice"]


class LedgerInvoice(BaseModel):
    model_config = {"frozen": True}

    invoice_id: str
    academy_id: str
    parent_id: str
    student_id: str | None = None
    enrollment_id: str | None = None
    period: str
    status: InvoiceStatus = "open"
    subtotal_cents: int = Field(ge=0)
    discount_cents: int = Field(default=0, ge=0)
    total_cents: int = Field(ge=0)
    balance_due_cents: int = Field(ge=0)
    # cumulative amount refunded against this invoice; single source of truth, written only
    # by MongoBillingLedgerRepository.apply_invoice_refund
    refunded_cents: int = Field(default=0, ge=0)
    currency: str = Field(default="usd", min_length=3, max_length=3)
    due_date: date
    # The day autopay first charges this invoice (L8). Only the monthly
    # generator stamps it; None means "on the due date" (see ``charge_date``),
    # so a creation path that forgets charges on the due date, never not at all.
    autopay_charge_date: date | None = None
    # Human-facing invoice number, e.g. "BLNO-202606-001". Minted once at invoice-creation
    # time via MongoBillingCounterRepository (atomic per academy+month counter) — see
    # format_invoice_number() below. None for invoices created before Slice D (not
    # backfilled; see migration 0138 docstring for the backfill decision). Gaps in the
    # sequence ARE allowed: a voided/failed invoice still consumes a counter value, and
    # that number is never reused or reassigned. This is intentional — gapless numbering
    # would require serializing invoice creation across the whole academy+month, which is
    # unnecessary for this use case (unlike, say, government-mandated sequential invoicing).
    invoice_number: str | None = None
    pdf_artifact_id: str | None = None
    stripe_invoice_id: str | None = None
    source_type: str | None = None
    source_id: str | None = None
    # delivery tracking (separate axis from financial status)
    delivery_status: Literal["not_sent", "sent", "delivery_failed"] = "not_sent"
    # #1035: a monthly invoice minted at net $0 over positive tuition (a full
    # waiver, or credit covering it) that the send pass should still deliver
    # with "No payment required". Stamped only at mint, so $0 invoices from
    # before the change are never swept up and emailed by surprise.
    zero_net_notice: bool = False
    sent_at: datetime | None = None
    last_sent_at: datetime | None = None
    # Resend provider message id from the most recent successful send. Lets the
    # admin panel deep-link to the Resend record (open/click/bounce lives only
    # in the Resend dashboard). Only overwritten on a successful send; a later
    # delivery_failed leaves the last good id in place so the link still works.
    email_provider_message_id: str | None = None
    # What the most recent successful send actually was (issue #692). None on
    # invoices delivered before the field existed, and on any invoice whose
    # kind the 0176 backfill could not infer: readers treat that as unknown
    # and fall back to the old approximation rather than guessing.
    delivery_kind: DeliveryKind | None = None
    # In-flight Stripe Checkout Session for this invoice. Set while a parent is paying
    # manually, cleared by the session's terminal webhook. Autopay refuses to charge a
    # held invoice so a manual payment and a dunning tick cannot both collect the same
    # balance — see contexts.billing.domain.checkout_hold.
    checkout_hold_session_id: str | None = None
    checkout_hold_started_at: datetime | None = None
    # audit
    finalized_at: datetime | None = None
    # Why/when the invoice was voided (issue #651): "admin_void", or the
    # enrollment transition ("enrollment_cancelled", "enrollment_paused", ...).
    void_reason: str | None = None
    voided_at: datetime | None = None
    # optimistic-concurrency token; bumped by the repository on each persisted write
    version: int = Field(default=0, ge=0)
    created_at: datetime
    updated_at: datetime


#: ``InvoiceLine.line_type`` values that never carry a month's tuition: the
#: product catalog's non-tuition types plus discount and credit lines.
#: A custom type counts as tuition, so an unusual hand-written tuition line
#: still stops the monthly run from billing the month a second time.
#: "fee" is NOT here: the student-page add-line dialog defaults to it, so
#: hand-billed tuition is often typed "fee" and must keep holding the month.
NON_TUITION_LINE_TYPES = frozenset(
    {"equipment", "adjustment", "discount", "ach_discount", "credit"}
)


def invoice_holds_tuition(line_types: Iterable[str], *, total_cents: int) -> bool:
    """Whether an invoice for an enrollment-month bills that month's tuition.

    A blank $0 draft or a gear-only invoice does not, so it must not stop the
    monthly run from billing tuition (G3). A line-less invoice that still
    carries money predates invoice lines and counts as tuition.
    """
    types = list(line_types)
    if not types:
        return total_cents != 0
    return any(line_type not in NON_TUITION_LINE_TYPES for line_type in types)


def charge_date(due_date: date, autopay_charge_date: date | None) -> date:
    """The day autopay charges an invoice: its stamp, else its due date (L8)."""
    return autopay_charge_date or due_date


class InvoiceLine(BaseModel):
    model_config = {"frozen": True}

    line_id: str
    academy_id: str
    invoice_id: str
    line_type: str
    description: str
    quantity: int = Field(ge=1)
    unit_amount_cents: int
    amount_cents: int
    source_type: str | None = None
    source_id: str | None = None
    category: str | None = None
    category_label: str | None = None
    discount_kind: str | None = None
    gross_cents: int | None = None
    net_cents: int | None = None
    created_at: datetime


class LedgerPayment(BaseModel):
    model_config = {"frozen": True}

    payment_id: str
    academy_id: str
    parent_id: str
    amount_cents: int = Field(ge=0)
    unapplied_amount_cents: int = Field(ge=0)
    currency: str = Field(default="usd", min_length=3, max_length=3)
    status: LedgerPaymentStatus = "pending"
    refunded_cents: int = Field(default=0, ge=0)
    payment_method: str | None = None
    stripe_payment_intent_id: str | None = None
    #: The connected Stripe account the charge lives on (a DIRECT charge on a
    #: non-house academy's account). None = the platform account: the house
    #: academy, and every legacy destination charge. Refunds go to this account.
    stripe_account_id: str | None = None
    stripe_invoice_id: str | None = None
    #: The CourtMastr processing fee Stripe took on this charge
    #: (``application_fee_amount``), recorded by the webhook. None = unknown:
    #: a row written before Phase 2 A1, or a path that does not report it;
    #: month close estimates those from the current rate.
    application_fee_cents: int | None = None
    paid_at: datetime | None = None
    recorded_by: str | None = None
    notes: str | None = None
    metadata: dict[str, str] | None = None
    # Why/when/by whom the payment was voided (issue #619) — the mirror of
    # LedgerInvoice.void_reason/voided_at. A void is a soft, terminal state: the
    # row is kept for audit, its allocations are reversed, and every reader that
    # sums money uses a status allow-list that "voided" is not on.
    void_reason: str | None = None
    voided_at: datetime | None = None
    voided_by: str | None = None
    created_at: datetime
    updated_at: datetime


class PaymentAllocation(BaseModel):
    model_config = {"frozen": True}

    allocation_id: str
    academy_id: str
    payment_id: str
    invoice_id: str
    amount_cents: int = Field(ge=0)
    created_at: datetime
    #: The handle ``reverse_payment_allocation`` reverses by; None on pre-0130 rows.
    idempotency_key: str | None = None


class LedgerAllocationResult(BaseModel):
    model_config = {"frozen": True}

    invoice: LedgerInvoice
    payment: LedgerPayment
    allocation: PaymentAllocation
    overpayment_credit: CreditLedgerEntry | None = None


def format_invoice_number(*, prefix: str, yyyymm: str, seq: int) -> str:
    """Format a human-facing invoice number: ``{prefix}-{YYYY}-{MM}-{seq:04d}``.

    Owner decision 2026-09-12 (issue #659): the tuition month must be readable
    at a glance, so the period is split (``BLNO-2026-09-0042``) rather than run
    together as ``BLNO-202609-042`` — parents read the dashed form as a date.

    Pure formatting only — the caller supplies the already-minted, race-safe
    sequence value (from ``MongoBillingCounterRepository.next_value``) and the
    tenant's configured prefix (from ``BillingSettings.invoice_number_prefix``).
    ``seq`` is zero-padded to 4 digits but never truncated: sequences beyond
    9999 simply widen the field (e.g. ``BLNO-2026-06-12345``) rather than
    wrapping or colliding with an earlier number.
    """
    if not prefix:
        raise ValueError("prefix must not be blank")
    if len(yyyymm) != 6 or not yyyymm.isdigit():
        raise ValueError("yyyymm must be 6 digits (YYYYMM)")
    if seq <= 0:
        raise ValueError("seq must be positive")
    return f"{prefix}-{yyyymm[:4]}-{yyyymm[4:]}-{seq:04d}"


#: Month names, indexed 1-12. Spelled out rather than taken from ``strftime``
#: so the rendering never depends on the process locale — a parent-facing
#: email must say "September 2026" on every host.
_MONTH_NAMES = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)


def format_tuition_month(period: str) -> str:
    """Render a ``YYYY-MM`` billing period as ``"September 2026"`` (issue #659).

    Every parent-facing surface says which month's tuition it is, in words: the
    2026-09-05 incident was nine families reading "$70.00 ... for 2026-09" as a
    duplicate of the August charge they had just paid. An unparseable period
    degrades to the raw string rather than raising — a malformed period must
    never be the reason a parent's invoice is not delivered.
    """
    text = (period or "").strip()
    year, _, month = text.partition("-")
    if len(year) == 4 and year.isdigit() and len(month) == 2 and month.isdigit():
        index = int(month)
        if 1 <= index <= 12:
            return f"{_MONTH_NAMES[index - 1]} {year}"
    return text


def format_charge_date(value: date) -> str:
    """Render a charge date as ``"September 3"`` (issue #659).

    Spelled from ``_MONTH_NAMES`` rather than ``strftime`` for the same reason
    ``format_tuition_month`` is: a parent-facing email must read the same on
    every host regardless of the process locale. The year is omitted on
    purpose — this only ever renders a charge inside the last 45 days.
    """
    return f"{_MONTH_NAMES[value.month - 1]} {value.day}"


def format_session_label(
    *,
    name: str | None,
    days_of_week: list[str] | tuple[str, ...] | None = None,
    start_time: str | None = None,
) -> str | None:
    """A compact class label for emails, e.g. ``"Mon/Wed 18:00 Junior Badminton"``.

    Two children in one family are billed separately (issue #659: a parent paid
    $120 for one child and was auto-charged $70 for the other on the same
    weekend); naming the class is what lets them tell the two invoices apart.
    Returns ``None`` when there is nothing worth showing.
    """
    days = "/".join(str(d).strip() for d in (days_of_week or []) if str(d).strip())
    parts = [part for part in (days, (start_time or "").strip(), (name or "").strip()) if part]
    return " ".join(parts) or None


def allocate_payment_to_invoice(
    *,
    invoice: LedgerInvoice,
    payment: LedgerPayment,
    lines: list[InvoiceLine],
    requested_amount_cents: int,
    allocation_id: str,
    now: datetime,
) -> LedgerAllocationResult:
    """Apply a payment to an invoice without mutating the inputs."""
    if invoice.academy_id != payment.academy_id:
        raise ValueError("invoice and payment belong to different academies")
    if invoice.parent_id != payment.parent_id:
        raise ValueError("invoice and payment belong to different parents")
    if requested_amount_cents <= 0:
        raise ValueError("allocation amount must be positive")
    if invoice.status == "void":
        raise ValueError("void invoices cannot receive payments")

    usable_from_payment = min(requested_amount_cents, payment.unapplied_amount_cents)
    if usable_from_payment <= 0:
        raise ValueError("no payable invoice balance or payment amount")
    allocated_cents = max(0, min(usable_from_payment, invoice.balance_due_cents))

    # Zero-balance invoice with real money in hand (e.g. an ACH autopay debit that
    # settles days after an admin recorded a manual payment on the same invoice):
    # instead of raising — which stranded the settled funds as a permanently
    # unapplied ledger payment in webhook quarantine (#533) — the full usable
    # amount becomes an overpayment credit and the invoice is left untouched.
    overpayment_cents = usable_from_payment - allocated_cents
    new_balance = invoice.balance_due_cents - allocated_cents
    if allocated_cents == 0:
        new_status: InvoiceStatus = invoice.status
    elif new_balance == 0:
        new_status = "paid"
    elif new_balance < invoice.total_cents:
        new_status = "partially_paid"
    else:
        new_status = "open"

    allocation = PaymentAllocation(
        allocation_id=allocation_id,
        academy_id=invoice.academy_id,
        payment_id=payment.payment_id,
        invoice_id=invoice.invoice_id,
        amount_cents=allocated_cents,
        created_at=now,
    )
    updated_invoice = invoice.model_copy(
        update={
            "balance_due_cents": new_balance,
            "status": new_status,
            "updated_at": now,
        }
    )
    updated_payment = payment.model_copy(
        update={
            "unapplied_amount_cents": payment.unapplied_amount_cents - usable_from_payment,
            "updated_at": now,
        }
    )
    credit = None
    if overpayment_cents > 0:
        credit = CreditLedgerEntry(
            credit_id=f"credit-{allocation_id}",
            academy_id=invoice.academy_id,
            parent_id=invoice.parent_id,
            student_id=invoice.student_id,
            enrollment_id=invoice.enrollment_id,
            invoice_id=invoice.invoice_id,
            type="MANUAL_CREDIT",
            status="APPROVED",
            amount_cents=overpayment_cents,
            remaining_amount_cents=overpayment_cents,
            currency=invoice.currency,
            reason=f"Overpayment on invoice {invoice.invoice_id}",
            source_type="OVERPAYMENT",
            source_id=allocation_id,
            created_at=now,
            updated_at=now,
        )
    return LedgerAllocationResult(
        invoice=updated_invoice,
        payment=updated_payment,
        allocation=allocation,
        overpayment_credit=credit,
    )


def recompute_totals(
    invoice: LedgerInvoice,
    lines: list[InvoiceLine],
    *,
    allocated_cents: int | None = None,
) -> LedgerInvoice:
    """Derive subtotal/total/balance_due from lines. Callers never set totals directly.

    When ``allocated_cents`` is supplied (the summed ``payment_allocations`` for this invoice),
    the balance is derived from it directly — the correct, concurrency-safe source of truth.
    When omitted, it falls back to inferring ``total_cents - balance_due_cents`` from the
    passed invoice (only safe under a single writer; persistence guards concurrency via the
    invoice ``version`` token).

    The discount comes off exactly once. Two header shapes are live:

    * the monthly generator's — a GROSS tuition line, a negative
      ``tuition_discount`` line, and the same amount MIRRORED in
      ``discount_cents`` (``subtotal_cents`` gross);
    * every other writer's — ``discount_cents`` 0 with any discount carried by
      lines, or a header-only ``discount_cents`` with no discount line.

    Summing the lines already takes a discount line off, so only the part of
    ``discount_cents`` NOT carried by a ``tuition_discount`` line is subtracted
    again. The mirrored part is added back to the subtotal, which keeps the
    generator's gross-subtotal shape intact across a recompute.

    An ``account_credit`` line is not a charge, so it stays out of the subtotal
    and comes off the total. That keeps the monthly generator's header shape
    (subtotal = gross charges, total net of discount AND credit) across a
    recompute, instead of billing the already-spent credit a second time.
    """
    discount_line_cents = sum(
        -line.amount_cents
        for line in lines
        if line.source_type == TUITION_DISCOUNT_SOURCE_TYPE and line.amount_cents < 0
    )
    mirrored_cents = min(max(invoice.discount_cents, 0), discount_line_cents)
    credit_cents = sum(
        -line.amount_cents
        for line in lines
        if line.source_type == ACCOUNT_CREDIT_SOURCE_TYPE and line.amount_cents < 0
    )
    subtotal = sum(line.amount_cents for line in lines) + mirrored_cents + credit_cents
    total = max(0, subtotal - invoice.discount_cents - credit_cents)
    if allocated_cents is None:
        allocated = invoice.total_cents - invoice.balance_due_cents  # already-allocated amount
    else:
        allocated = max(0, allocated_cents)
    balance = max(0, total - allocated)
    new_status = invoice.status
    if invoice.status not in ("draft", "void"):
        if balance == 0:
            new_status = "paid"
        elif balance < total:
            new_status = "partially_paid"
        else:
            new_status = "open"
    return invoice.model_copy(
        update={
            "subtotal_cents": subtotal,
            "total_cents": total,
            "balance_due_cents": balance,
            "status": new_status,
        }
    )


def add_line(
    invoice: LedgerInvoice,
    lines: list[InvoiceLine],
    new_line: InvoiceLine,
    *,
    now: datetime,
    allocated_cents: int | None = None,
) -> tuple[LedgerInvoice, list[InvoiceLine]]:
    """Append a line and recompute totals. Enforces edit rules.

    ``allocated_cents`` (the summed payment allocations for this invoice) should be passed
    by callers that have it, so the recomputed balance is derived from real allocations
    rather than the possibly-stale invoice projection.
    """
    if invoice.status in ("paid", "void"):
        raise ValueError(f"cannot add lines to a {invoice.status} invoice")
    updated_lines = [*lines, new_line]
    updated_invoice = recompute_totals(
        invoice.model_copy(update={"updated_at": now}),
        updated_lines,
        allocated_cents=allocated_cents,
    )
    return updated_invoice, updated_lines


def finalize(invoice: LedgerInvoice, *, now: datetime) -> LedgerInvoice:
    """Transition draft → open. Monthly invoices are created directly as open (no draft step)."""
    if invoice.status != "draft":
        raise ValueError(f"can only finalize a draft invoice, got {invoice.status}")
    return invoice.model_copy(
        update={
            "status": "open",
            "finalized_at": now,
            "updated_at": now,
        }
    )


def void_invoice(invoice: LedgerInvoice, *, reason: str, now: datetime) -> LedgerInvoice:
    """Transition draft/open/partially_paid → void. Paid invoices cannot be voided."""
    if invoice.status == "paid":
        raise ValueError("paid invoices cannot be voided; use refund/credit instead")
    if invoice.status == "void":
        raise ValueError("invoice is already void")
    return invoice.model_copy(
        update={
            "status": "void",
            "void_reason": reason,
            "voided_at": now,
            "updated_at": now,
        }
    )


def void_payment(
    payment: LedgerPayment,
    *,
    reason: str,
    voided_by: str | None,
    now: datetime,
) -> LedgerPayment:
    """Mark a payment void — the payment mirror of :func:`void_invoice` (#619).

    Voiding is for rows that should never have been on the books: a manual
    payment recorded by mistake, a test row, an EXPIRED checkout that collected
    nothing. It is deliberately NOT a way out of real money: a payment whose
    status says a provider settled funds AND that is linked to Stripe has to go
    through the refund flow, which actually returns the money, instead of being
    quietly erased from the reports.

    ``unapplied_amount_cents`` is zeroed: a voided payment must not leave
    spendable funds behind for an allocator to pick up. The caller is
    responsible for reversing any allocations the payment already made.
    """
    if payment.status == "voided":
        raise ValueError("payment is already voided")
    stripe_linked = bool(payment.stripe_payment_intent_id or payment.stripe_invoice_id)
    if stripe_linked and payment.status in SETTLED_PAYMENT_STATUSES:
        raise ValueError("Stripe-linked payments with settled funds must be refunded, not voided")
    return payment.model_copy(
        update={
            "status": "voided",
            "void_reason": reason,
            "voided_at": now,
            "voided_by": voided_by,
            "unapplied_amount_cents": 0,
            "updated_at": now,
        }
    )


def record_delivery(
    invoice: LedgerInvoice,
    *,
    outcome: Literal["sent", "delivery_failed"],
    now: datetime,
    provider_message_id: str | None = None,
    delivery_kind: DeliveryKind | None = None,
) -> LedgerInvoice:
    """Update delivery tracking only. Financial status is never changed by this op.

    ``provider_message_id`` is the id the email provider (Resend) returns for a
    successful send. It is only stored on a ``sent`` outcome and only when a
    non-empty id is supplied — a failed send, or a send by a provider that does
    not return an id, leaves any previously stored id untouched.

    ``delivery_kind`` follows the same rule: which message the parent received
    is only knowable from a send that succeeded, so a later ``delivery_failed``
    retry leaves the last known kind in place (issue #692).
    """
    if invoice.status == "draft":
        raise ValueError("cannot record delivery on a draft invoice")
    updates: dict = {
        "delivery_status": outcome,
        "last_sent_at": now,
        "updated_at": now,
    }
    if outcome == "sent" and invoice.sent_at is None:
        updates["sent_at"] = now
    if outcome == "sent" and provider_message_id:
        updates["email_provider_message_id"] = provider_message_id
    if outcome == "sent" and delivery_kind is not None:
        updates["delivery_kind"] = delivery_kind
    return invoice.model_copy(update=updates)


# --- Domain events ---


@dataclass(frozen=True)
class InvoiceLineAdded:
    invoice_id: str
    line_id: str
    academy_id: str


@dataclass(frozen=True)
class InvoiceFinalized:
    invoice_id: str
    academy_id: str
    finalized_at: datetime


@dataclass(frozen=True)
class InvoiceVoided:
    invoice_id: str
    academy_id: str
    reason: str


@dataclass(frozen=True)
class InvoiceDelivered:
    invoice_id: str
    academy_id: str
    outcome: str
    delivered_at: datetime
