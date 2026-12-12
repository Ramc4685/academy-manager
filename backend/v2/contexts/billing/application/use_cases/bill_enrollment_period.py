"""BillEnrollmentPeriod — draft one month's tuition invoice for a single enrollment.

The monthly generator bills every enrollment at once; this is the manual
single-enrollment equivalent an admin reaches for when a family needs a month
invoiced by hand. It creates the same shape the generator creates — a draft
invoice for the enrollment's student/parent carrying one tuition line priced by
the generator's own resolver (so a first month is prorated and described as such),
plus the enrollment's active recurring tuition discount as its own negative line —
and leaves sending to the admin.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Any, Protocol

from pydantic import BaseModel, Field

from backend.v2.contexts.billing.application.ports import LedgerRepository
from backend.v2.contexts.billing.application.use_cases.add_invoice_line import (
    AddInvoiceLine,
    AddInvoiceLineCommand,
)
from backend.v2.contexts.billing.application.use_cases.invoice_due_date import (
    BillingSettingsReader,
    resolve_invoice_due_date,
)
from backend.v2.contexts.billing.domain.ledger import LedgerInvoice, invoice_holds_tuition
from backend.v2.shared.ids import new_ulid

#: Statuses that still count as "this enrollment/period is already billed".
_LIVE_INVOICE_STATUSES = {"draft", "open", "partially_paid", "paid", "uncollectible"}

#: Enrollment statuses the generator would bill. A paused enrollment is skipped
#: by the monthly run (#651) and a cancelled/withdrawn one is no longer in the
#: class at all, so neither can be hand-billed either. Public because pricing a
#: month has side effects (#724): the reader must not resolve — and stamp a
#: snapshot for — an enrollment this use case is about to refuse.
BILLABLE_ENROLLMENT_STATUSES = {"active"}


class EnrollmentBillingTarget(BaseModel):
    """Who to bill for one enrollment, and the month's resolved charge.

    ``monthly_price_cents`` is gross — the flat monthly price for a continuing
    month, the prorated amount for a first month (#724) — and zero when the month
    has nothing left to bill.
    """

    model_config = {"frozen": True}

    enrollment_id: str
    academy_id: str
    student_id: str
    parent_id: str
    monthly_price_cents: int
    status: str = "active"
    #: The enrollment's active recurring tuition discount at monthly scale, already
    #: floored into ``[0, monthly_price_cents]`` and zero when no policy applies to
    #: the period — the same number the monthly generator subtracts.
    monthly_discount_cents: int = 0
    discount_description: str | None = None
    discount_id: str | None = None
    #: The tuition line's copy as the monthly generator would word it for this
    #: period — a prorated first month reads differently from a flat month (#724).
    #: ``None`` falls back to the flat-month wording.
    tuition_description: str | None = None
    #: The ``billing_calculation_snapshots`` row the resolved price was recorded
    #: in; later withdrawal and cancellation credits are measured against it.
    snapshot_id: str | None = None


class EnrollmentBillingTargetReader(Protocol):
    async def load(self, enrollment_id: str, period: str) -> EnrollmentBillingTarget | None: ...


class KnownBillingTarget:
    """A reader that already knows the answer (the row may not exist yet)."""

    def __init__(self, target: EnrollmentBillingTarget) -> None:
        self._target = target

    async def load(self, enrollment_id: str, period: str) -> EnrollmentBillingTarget | None:
        return self._target if enrollment_id == self._target.enrollment_id else None


async def live_period_invoices(
    ledger: LedgerRepository, enrollment_id: str, period: str
) -> list[LedgerInvoice]:
    """EVERY live invoice for the enrollment-month, newest first."""
    lister = getattr(ledger, "list_invoices_for_enrollment_period", None)
    if lister is not None:
        found: list[LedgerInvoice] = await lister(
            enrollment_id, period, statuses=_LIVE_INVOICE_STATUSES
        )
        return found
    newest = await ledger.get_invoice_for_enrollment_period(
        enrollment_id, period, statuses=_LIVE_INVOICE_STATUSES
    )
    return [newest] if newest is not None else []


class BillEnrollmentPeriodCommand(BaseModel):
    model_config = {"frozen": True}

    enrollment_id: str
    period: str = Field(pattern=r"^\d{4}-\d{2}$")
    #: ``None`` takes the academy's ``invoice_due_days`` Billing rule, the same
    #: window the monthly generator dates its invoices by (#739).
    due_date: date | None = None


def tuition_line_description(period: str) -> str:
    """The tuition line's copy, identical to the monthly generator's flat-month wording."""
    return f"Monthly tuition {period}"


class BillEnrollmentPeriod:
    def __init__(
        self,
        *,
        ledger: LedgerRepository,
        enrollments: EnrollmentBillingTargetReader,
        add_line: AddInvoiceLine,
        settings: BillingSettingsReader | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._ledger = ledger
        self._enrollments = enrollments
        self._add_line = add_line
        self._settings = settings
        self._now = clock

    async def execute(self, cmd: BillEnrollmentPeriodCommand) -> dict[str, Any]:
        # Checked before the enrollment is priced: resolving a first month stamps a
        # CONSUMED proration snapshot, and burning one for a period that is already
        # invoiced would make the monthly run treat that month as charged (#724).
        # A gear-only invoice does not bill the month, and a blank draft (an
        # earlier attempt that died before its tuition line landed, or one an
        # admin opened to fill in) is filled in here: refusing on either left
        # the month unbilled for good (G1/G3).
        # EVERY live invoice for the month, not just the newest: a gear invoice
        # or a blank draft added after the month's tuition must not hide it.
        live = await live_period_invoices(self._ledger, cmd.enrollment_id, cmd.period)
        blank_draft: LedgerInvoice | None = None
        for existing in live:
            existing_lines = await self._ledger.get_lines_for_invoice(existing.invoice_id)
            if invoice_holds_tuition(
                (line.line_type for line in existing_lines), total_cents=existing.total_cents
            ):
                raise ValueError("this enrollment is already invoiced for that period")
            if blank_draft is None and existing.status == "draft" and not existing_lines:
                blank_draft = existing

        target = await self._enrollments.load(cmd.enrollment_id, cmd.period)
        if target is None:
            raise LookupError("enrollment not found")
        if target.status not in BILLABLE_ENROLLMENT_STATUSES:
            raise ValueError("this enrollment is not active, so it cannot be billed")
        if target.monthly_price_cents <= 0:
            # The generator skips an unpriced enrollment (skipped_no_charge) rather
            # than minting a $0 invoice; a $0 draft here could never be sent and
            # would suppress the generator's own run for the period. A first month
            # already prorated at checkout also lands here — its tuition was charged
            # then, so there is nothing left for this month to bill.
            raise ValueError("this enrollment has no monthly price to bill")

        if blank_draft is not None:
            return await self._add_tuition(blank_draft.invoice_id, target, cmd.period)

        now = self._now()
        due_date = await resolve_invoice_due_date(
            self._settings, due_date=cmd.due_date, today=now.date()
        )
        invoice_id = f"inv-{new_ulid()}"
        draft = LedgerInvoice(
            invoice_id=invoice_id,
            academy_id=target.academy_id,
            parent_id=target.parent_id,
            student_id=target.student_id,
            enrollment_id=target.enrollment_id,
            period=cmd.period,
            status="draft",
            subtotal_cents=0,
            discount_cents=0,
            total_cents=0,
            balance_due_cents=0,
            currency="usd",
            due_date=due_date,
            created_at=now,
            updated_at=now,
        )
        idempotency_key = f"admin-bill-period-{cmd.enrollment_id}-{cmd.period}"
        created = await self._ledger.create_invoice(
            draft, lines=[], idempotency_key=idempotency_key
        )
        if created.invoice_id != invoice_id:
            # The deterministic key already has an invoice behind it. A live one means
            # a concurrent request won the race (the duplicate guard above read before
            # it landed); a void one is an invoice the admin already discarded, so this
            # attempt gets its own key rather than resurrecting it.
            if created.status != "void":
                raise ValueError("this enrollment is already invoiced for that period")
            created = await self._ledger.create_invoice(
                draft, lines=[], idempotency_key=f"{idempotency_key}-{invoice_id}"
            )
        return await self._add_tuition(created.invoice_id, target, cmd.period)

    async def _add_tuition(
        self, invoice_id: str, target: EnrollmentBillingTarget, period: str
    ) -> dict[str, Any]:
        result = await self._add_line.execute(
            AddInvoiceLineCommand(
                invoice_id=invoice_id,
                description=target.tuition_description or tuition_line_description(period),
                line_type="tuition",
                quantity=1,
                unit_amount_cents=target.monthly_price_cents,
            )
        )
        if target.monthly_discount_cents > 0:
            result = await self._add_line.execute(
                AddInvoiceLineCommand(
                    invoice_id=invoice_id,
                    description=target.discount_description or "Discount",
                    line_type="discount",
                    quantity=1,
                    unit_amount_cents=-target.monthly_discount_cents,
                    source_type="tuition_discount",
                    source_id=target.discount_id,
                )
            )
        return result.invoice.model_dump(mode="json")
