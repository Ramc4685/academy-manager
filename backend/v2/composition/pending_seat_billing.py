"""Billing side of pay-first activation (2026-12-08).

The enrollment context holds a seat behind a ``FirstMonthInvoicer`` port; this
is the adapter. It prices the first month with the SAME resolver the monthly
generator and "Bill this month" use (proration, discount, calculation
snapshot), opens the invoice under the enrollment id the row will get on
payment, and emails the family the pay link through the normal SendInvoice.

Kept out of ``composition/admin.py`` (wiring line budget); ``main.py`` builds
it once the admin use cases exist.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from backend.v2.contexts.billing.application.ports import LedgerRepository
from backend.v2.contexts.billing.application.use_cases.add_invoice_line import AddInvoiceLine
from backend.v2.contexts.billing.application.use_cases.bill_enrollment_period import (
    BillEnrollmentPeriod,
    BillEnrollmentPeriodCommand,
    EnrollmentBillingTarget,
)
from backend.v2.contexts.billing.infrastructure.mongo_billing_counter_repo import (
    MongoBillingCounterRepository,
)
from backend.v2.contexts.billing.infrastructure.mongo_billing_ledger_repo import (
    MongoBillingLedgerRepository,
)
from backend.v2.contexts.billing.infrastructure.mongo_billing_settings_repo import (
    MongoBillingSettingsRepository,
)
from backend.v2.contexts.billing.infrastructure.mongo_enrollment_billing_target import (
    MongoEnrollmentBillingTargetReader,
)
from backend.v2.contexts.enrollment.application.use_cases.pending_seats import (
    ActivatePendingSeat,
    CancelPendingSeat,
    HoldSeatForPayment,
    IssuedFirstMonth,
    ProcessPendingSeats,
)
from backend.v2.contexts.enrollment.infrastructure.mongo_enrollment_writer import (
    MongoEnrollmentWriter,
)
from backend.v2.contexts.enrollment.infrastructure.mongo_pending_seat_repo import (
    MongoPendingSeatRepository,
)
from backend.v2.contexts.enrollment.infrastructure.mongo_session_writer import MongoSessionWriter
from backend.v2.contexts.enrollment.infrastructure.mongo_waitlist_repo import (
    MongoWaitlistRepository,
)
from backend.v2.shared.tenancy import current_academy_id
from backend.v2.shared.time import academy_timezone_lookup, resolve_session_doc_timezone

log = logging.getLogger(__name__)

#: Checkout payment statuses that mean the first month was paid.
_CHECKOUT_PAID_STATUSES = ("succeeded", "paid", "partially_refunded")

_STATE_BY_STATUS = {
    "paid": "paid",
    "partially_paid": "partially_paid",
    "void": "void",
    "draft": "unpaid",
    "open": "unpaid",
    "uncollectible": "unpaid",
}


class _OneTarget:
    """A reader that already knows the answer (the row does not exist yet)."""

    def __init__(self, target: EnrollmentBillingTarget) -> None:
        self._target = target

    async def load(self, enrollment_id: str, period: str) -> EnrollmentBillingTarget | None:
        return self._target if enrollment_id == self._target.enrollment_id else None


class PendingSeatInvoicer:
    def __init__(
        self,
        *,
        db: Any,
        ledger: LedgerRepository,
        add_line: AddInvoiceLine,
        settings: Any,
        send_invoice: Callable[[str], Awaitable[dict[str, Any]]],
        void_invoice: Callable[..., Awaitable[None]],
    ) -> None:
        self._db = db
        self._ledger = ledger
        self._add_line = add_line
        self._settings = settings
        self._send = send_invoice
        self._void = void_invoice
        self._reader = MongoEnrollmentBillingTargetReader(db)
        self._tz = academy_timezone_lookup(db)

    async def _period(self, session_id: str, at: datetime) -> str:
        doc = await self._db["sessions"].find_one(
            {"academy_id": current_academy_id(), "session_id": session_id},
            {"timezone": 1, "academy_id": 1},
        )
        zone = await resolve_session_doc_timezone(self._tz, doc or {})
        return at.astimezone(ZoneInfo(zone)).strftime("%Y-%m")

    async def issue(
        self,
        *,
        enrollment_id: str,
        session_id: str,
        student_id: str,
        parent_id: str,
        due_at: datetime,
        send: bool,
    ) -> IssuedFirstMonth:
        now = datetime.now(due_at.tzinfo)
        period = await self._period(session_id, now)
        existing = await self._ledger.get_invoice_for_enrollment_period(
            enrollment_id,
            period,
            statuses={"draft", "open", "partially_paid", "paid", "uncollectible"},
        )
        if existing is not None:
            # A re-activated row already carries this month's invoice: nothing
            # new to pay. An unpaid one is still owed and dunned as usual.
            return IssuedFirstMonth(invoice_id=None, amount_cents=0, period=period)
        if await self._paid_at_checkout(parent_id=parent_id, session_id=session_id, period=period):
            # A registration paid online, then waitlisted: its money is already
            # in for this month. Seat it without a second charge.
            return IssuedFirstMonth(invoice_id=None, amount_cents=0, period=period)
        target = await self._reader.load_unsaved(
            enrollment_id=enrollment_id,
            session_id=session_id,
            student_id=student_id,
            parent_id=parent_id,
            joined_at=now,
            period=period,
        )
        if target.monthly_price_cents - target.monthly_discount_cents <= 0:
            return IssuedFirstMonth(invoice_id=None, amount_cents=0, period=period)
        created = await BillEnrollmentPeriod(
            ledger=self._ledger,
            enrollments=_OneTarget(target),
            add_line=self._add_line,
            settings=self._settings,
        ).execute(
            BillEnrollmentPeriodCommand(
                enrollment_id=enrollment_id, period=period, due_date=due_at.date()
            )
        )
        invoice_id = str(created["invoice_id"])
        if send:
            # SendInvoice finalizes the draft; a send failure leaves an open
            # invoice staff can resend, and the hold still waits on it.
            try:
                await self._send(invoice_id)
            except Exception:
                log.exception("pending_seat.invoice_send_failed", extra={"invoice_id": invoice_id})
        return IssuedFirstMonth(
            invoice_id=invoice_id,
            amount_cents=int(created.get("total_cents") or 0),
            period=period,
        )

    async def _paid_at_checkout(self, *, parent_id: str, session_id: str, period: str) -> bool:
        """True iff the family paid ``period`` for this class at checkout.

        A checkout payment carries no enrollment_id (#506), so an
        enrollment-keyed lookup cannot see it; the calculation snapshot it
        points at names the month it paid for.
        """
        academy_id = current_academy_id()
        for collection in ("ledger_payments", "payments"):
            async for payment in self._db[collection].find(
                {
                    "academy_id": academy_id,
                    "parent_id": parent_id,
                    "session_id": session_id,
                    "status": {"$in": list(_CHECKOUT_PAID_STATUSES)},
                    "calculation_snapshot_id": {"$nin": [None, ""]},
                },
                {"calculation_snapshot_id": 1},
            ):
                snapshot = await self._db["billing_calculation_snapshots"].find_one(
                    {
                        "academy_id": academy_id,
                        "snapshot_id": payment.get("calculation_snapshot_id"),
                        "billing_period_label": period,
                    },
                    {"_id": 1},
                )
                if snapshot is not None:
                    return True
        return False

    async def invoice_state(self, invoice_id: str) -> str | None:
        invoice = await self._ledger.get_invoice(invoice_id)
        if invoice is None:
            return None
        return _STATE_BY_STATUS.get(invoice.status, "unpaid")

    async def void(self, invoice_id: str, *, reason: str) -> None:
        await self._void(invoice_id=invoice_id, reason=reason, actor_id="system")


@dataclass(frozen=True)
class PendingSeatServices:
    """Pay-first use cases, attached at ``app.state.pending_seats``."""

    holds: MongoPendingSeatRepository
    hold: HoldSeatForPayment
    activate: ActivatePendingSeat
    cancel: CancelPendingSeat
    process: ProcessPendingSeats


def compose_pending_seats(
    db: Any,
    *,
    send_invoice: Callable[[str], Awaitable[dict[str, Any]]],
    void_invoice: Callable[..., Awaitable[None]],
    promote: Any,
    welcome_notifier: Any = None,
    roster_notifier: Any = None,
    enrollment_events: Any = None,
) -> PendingSeatServices:
    """``promote`` is the admin container's PromoteFromWaitlist (SeatBroker
    attached), so an expired hold re-offers the seat the same way a released
    waitlist offer does."""
    ledger = MongoBillingLedgerRepository(db)
    settings_repo = MongoBillingSettingsRepository(db)
    invoicer = PendingSeatInvoicer(
        db=db,
        ledger=ledger,
        add_line=AddInvoiceLine(
            ledger=ledger, counters=MongoBillingCounterRepository(db), settings=settings_repo
        ),
        settings=settings_repo,
        send_invoice=send_invoice,
        void_invoice=void_invoice,
    )
    holds = MongoPendingSeatRepository(db)
    activate = ActivatePendingSeat(
        holds=holds,
        enrollments=MongoEnrollmentWriter(db),
        academy_id=current_academy_id,
        enrollment_events=enrollment_events,
        roster_notifier=roster_notifier,
        welcome_notifier=welcome_notifier,
    )
    cancel = CancelPendingSeat(
        holds=holds,
        invoicer=invoicer,
        sessions=MongoSessionWriter(db),
        waitlist=MongoWaitlistRepository(db),
        on_seat_freed=promote.execute,
    )
    return PendingSeatServices(
        holds=holds,
        hold=HoldSeatForPayment(
            holds=holds, invoicer=invoicer, activate=activate, academy_id=current_academy_id
        ),
        activate=activate,
        cancel=cancel,
        process=ProcessPendingSeats(
            holds=holds, invoicer=invoicer, activate=activate, cancel=cancel
        ),
    )
