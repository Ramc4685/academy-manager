"""Admin manual payment operations inside Billing.

These preserve the legacy billing workflows while keeping the BFF thin:
monthly invoice generation, manual paid marks, discounts, and undo for
non-Stripe payments.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import date
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field, field_validator

from backend.v2.shared.audit import AuditTrail, record_best_effort

log = logging.getLogger(__name__)

ManualPaymentMethod = Literal["cash", "check", "zelle", "venmo", "bank_transfer", "other"]


class GenerateMonthlyPaymentsCommand(BaseModel):
    model_config = {"frozen": True}
    period: str = Field(pattern=r"^\d{4}-\d{2}$")
    # S40: who pressed Generate monthly; None for the scheduler.
    actor_id: str | None = None
    #: First-month billing: bill only enrollments CREATED in ``period`` (the
    #: daily catch-up sweep), optionally just these ids (billing at creation).
    #: The billing_day run bills each period once, so without this a family
    #: added after billing_day was first charged the following month.
    new_enrollments_only: bool = False
    enrollment_ids: tuple[str, ...] | None = None


class NewEnrollmentScope(BaseModel):
    """Limit a monthly run to enrollments created inside the period.

    ``enrollment_ids`` narrows it further to the rows just created. A
    registration whose first month is the checkout month is never billed by a
    scoped run: checkout already charged it (or quoted it at $0).
    """

    model_config = {"frozen": True}
    enrollment_ids: tuple[str, ...] | None = None


class MonthlyGenerationSkippedDetail(BaseModel):
    model_config = {"frozen": True}

    enrollment_id: str
    student_id: str
    student_name: str | None = None
    reason_code: str
    source: str
    billing_period: str
    resume_on: str | None = None
    review_on: str | None = None
    expires_on: str | None = None
    needs_review: bool = False
    metadata: dict[str, str] = Field(default_factory=dict)


class GenerateMonthlyPaymentsResult(BaseModel):
    model_config = {"frozen": True}
    created: int
    skipped_existing: int = 0
    skipped_no_charge: int = 0
    skipped_autopay: int = 0
    skipped_paused: int = 0
    repaired_orphan_keys: int = 0
    repaired_partial_invoices: int = 0
    failed_repair: int = 0
    # G4: enrollments whose billing raised; logged with the enrollment id.
    # The scheduler leaves the period unrecorded so the next run retries them.
    failed_rows: int = 0
    # Keys an operator reviewed and accepted, which this run left alone (#599).
    skipped_reviewed: int = 0
    skipped_details: list[MonthlyGenerationSkippedDetail] = Field(default_factory=list)
    # #1033: the notify-on-mint pass's own result, so the scheduler counts it
    # the same way it counts the sweep (which selects only undelivered
    # invoices, so nothing is counted twice). ``mint_send_failed``: the whole
    # pass raised. Kept out of serialisation: it is scheduler bookkeeping.
    mint_send: Any = Field(default=None, exclude=True)
    mint_send_failed: bool = False


class MarkPaymentPaidCommand(BaseModel):
    model_config = {"frozen": True}
    payment_id: str
    payment_method: ManualPaymentMethod = "cash"
    amount_received_cents: int | None = Field(default=None, gt=0)
    reference_number: str | None = None
    notes: str = ""
    recorded_by: str | None = None
    payment_date: date | None = None


class ApplyPaymentDiscountCommand(BaseModel):
    model_config = {"frozen": True}
    payment_id: str
    discount_cents: int = Field(ge=0)
    reason: str = Field(min_length=1)

    @field_validator("reason")
    @classmethod
    def _reason_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("discount reason is required")
        return value


class UndoPaymentPaidCommand(BaseModel):
    model_config = {"frozen": True}
    payment_id: str


class AdminPaymentOperationsPort(Protocol):
    async def generate_monthly_payments(
        self, period: str, *, scope: NewEnrollmentScope | None = None
    ) -> GenerateMonthlyPaymentsResult: ...
    async def mark_payment_paid(
        self,
        payment_id: str,
        *,
        payment_method: str,
        notes: str,
        amount_received_cents: int | None,
        reference_number: str | None,
        recorded_by: str | None = None,
        payment_date: date | None = None,
    ) -> None: ...
    async def apply_payment_discount(
        self, payment_id: str, discount_cents: int, *, reason: str
    ) -> None: ...
    async def undo_payment_paid(self, payment_id: str) -> None: ...


class DuesReminderSenderPort(Protocol):
    async def send_dues_reminders(
        self,
        *,
        parent_ids: list[str] | None,
        generate_invoice_artifacts: bool,
    ) -> dict[str, object]: ...


class GenerateMonthlyPayments:
    """Mint the period's invoices, then tell the families (issue #659).

    Generation and delivery used to be fully decoupled: the batch minted
    invoices and a separate ``SendGeneratedInvoices`` sweep mailed them on its
    own cadence, so a family could be auto-charged before ever being billed —
    the shape of the 2026-09-05 "already charged?" incident. ``notify_minted``
    closes that gap by running the sweep for this period as soon as the run
    creates something. The sweep, not this use case, owns who gets what: a
    non-autopay family gets the invoice with a pay link, an autopay family
    gets the pre-charge notice instead. Reusing it is deliberate — a second
    autopay predicate here would drift and double-bill.
    """

    def __init__(
        self,
        *,
        payments: AdminPaymentOperationsPort,
        notify_minted: Callable[[str], Awaitable[object]] | None = None,
        audit: AuditTrail | None = None,
    ) -> None:
        self._payments = payments
        self._notify_minted = notify_minted
        self._audit = audit

    async def execute(self, cmd: GenerateMonthlyPaymentsCommand) -> GenerateMonthlyPaymentsResult:
        if cmd.new_enrollments_only or cmd.enrollment_ids is not None:
            result = await self._payments.generate_monthly_payments(
                cmd.period, scope=NewEnrollmentScope(enrollment_ids=cmd.enrollment_ids)
            )
        else:
            result = await self._payments.generate_monthly_payments(cmd.period)
        # A staff run is always recorded; the daily scheduler only when it billed
        # something, so a quiet day does not fill the trail.
        if cmd.actor_id is not None or result.created > 0:
            await record_best_effort(
                self._audit,
                actor_id=cmd.actor_id,
                action="monthly_invoices_generated",
                entity_type="billing_period",
                entity_id=cmd.period,
                metadata={
                    "created": result.created,
                    "skipped_existing": result.skipped_existing,
                    "new_enrollments_only": cmd.new_enrollments_only
                    or cmd.enrollment_ids is not None,
                },
            )
        if self._notify_minted is not None and result.created > 0:
            try:
                outcome = await self._notify_minted(cmd.period)
            except Exception:
                # Generation is the money-critical half and has already
                # committed. A failed send leaves every invoice
                # delivery_status="not_sent", which the daily sweep re-selects
                # tomorrow, so swallowing here loses nothing but noise.
                log.exception(
                    "generated_invoice_mint_notification_failed",
                    # NB: not "created" — that is a reserved LogRecord field.
                    extra={"period": cmd.period, "invoices_created": result.created},
                )
                return result.model_copy(update={"mint_send_failed": True})
            return result.model_copy(update={"mint_send": outcome})
        return result


class MarkPaymentPaid:
    def __init__(self, *, payments: AdminPaymentOperationsPort) -> None:
        self._payments = payments

    async def execute(self, cmd: MarkPaymentPaidCommand) -> None:
        await self._payments.mark_payment_paid(
            cmd.payment_id,
            payment_method=cmd.payment_method,
            notes=cmd.notes,
            amount_received_cents=cmd.amount_received_cents,
            reference_number=cmd.reference_number,
            recorded_by=cmd.recorded_by,
            payment_date=cmd.payment_date,
        )


class ApplyPaymentDiscount:
    def __init__(self, *, payments: AdminPaymentOperationsPort) -> None:
        self._payments = payments

    async def execute(self, cmd: ApplyPaymentDiscountCommand) -> None:
        await self._payments.apply_payment_discount(
            cmd.payment_id,
            cmd.discount_cents,
            reason=cmd.reason,
        )


class UndoPaymentPaid:
    def __init__(self, *, payments: AdminPaymentOperationsPort) -> None:
        self._payments = payments

    async def execute(self, cmd: UndoPaymentPaidCommand) -> None:
        await self._payments.undo_payment_paid(cmd.payment_id)


class SendDuesRemindersCommand(BaseModel):
    model_config = {"frozen": True}
    parent_ids: list[str] | None = None
    generate_invoice_artifacts: bool = False


class SendDuesReminders:
    def __init__(self, *, sender: DuesReminderSenderPort) -> None:
        self._sender = sender

    async def execute(self, cmd: SendDuesRemindersCommand) -> dict[str, object]:
        parent_ids = list(dict.fromkeys(cmd.parent_ids or [])) or None
        return await self._sender.send_dues_reminders(
            parent_ids=parent_ids,
            generate_invoice_artifacts=cmd.generate_invoice_artifacts,
        )
