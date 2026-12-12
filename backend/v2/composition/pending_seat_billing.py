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
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from backend.v2.composition.registration_checkout_ledger import (
    LedgerRegistrationCheckout,
    compose_record_registration_checkout,
)
from backend.v2.contexts.billing.application.charge_route import resolve_charge_route
from backend.v2.contexts.billing.application.ports import LedgerRepository
from backend.v2.contexts.billing.application.use_cases.add_invoice_line import AddInvoiceLine
from backend.v2.contexts.billing.application.use_cases.bill_enrollment_period import (
    BillEnrollmentPeriod,
    BillEnrollmentPeriodCommand,
    EnrollmentBillingTarget,
)
from backend.v2.contexts.billing.domain.checkout_hold import (
    active_checkout_hold,
    release_checkout_hold,
)
from backend.v2.contexts.billing.domain.ledger import finalize
from backend.v2.contexts.billing.domain.payment_attempt_kinds import exclude_non_charge_attempts
from backend.v2.contexts.billing.infrastructure.mongo_billing_counter_repo import (
    MongoBillingCounterRepository,
)
from backend.v2.contexts.billing.infrastructure.mongo_billing_ledger_repo import (
    MongoBillingLedgerRepository,
)
from backend.v2.contexts.billing.infrastructure.mongo_billing_settings_repo import (
    MongoBillingSettingsRepository,
)
from backend.v2.contexts.billing.infrastructure.mongo_connected_account_repo import (
    MongoConnectedAccountRepository,
)
from backend.v2.contexts.billing.infrastructure.mongo_enrollment_billing_target import (
    MongoEnrollmentBillingTargetReader,
)
from backend.v2.contexts.billing.infrastructure.mongo_monthly_billing import (
    checkout_paid_payment_ids,
)
from backend.v2.contexts.enrollment.application.use_cases.pending_seats import (
    ActivatePendingSeat,
    CancelPendingSeat,
    HoldSeatForPayment,
    IssuedFirstMonth,
    ProcessPendingSeats,
)
from backend.v2.contexts.enrollment.domain.pending_seat import PAYMENT_HOLD_WINDOW, PendingSeat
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

_STATE_BY_STATUS = {
    "paid": "paid",
    "partially_paid": "partially_paid",
    "void": "void",
    "draft": "unpaid",
    "open": "unpaid",
}

_LIVE_STATUSES = {"draft", "open", "partially_paid", "paid"}

#: Attempt / payment statuses meaning money may still arrive (bank debits).
_IN_FLIGHT = frozenset({"processing", "pending", "requires_action"})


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
        stripe: Any = None,
    ) -> None:
        self._db = db
        self._stripe = stripe
        self._ledger = ledger
        self._add_line = add_line
        self._settings = settings
        self._send = send_invoice
        self._void = void_invoice
        self._reader = MongoEnrollmentBillingTargetReader(db)
        self._tz = academy_timezone_lookup(db)

    async def _zone(self, session_id: str) -> ZoneInfo:
        doc = await self._db["sessions"].find_one(
            {"academy_id": current_academy_id(), "session_id": session_id},
            {"timezone": 1, "academy_id": 1},
        )
        return ZoneInfo(await resolve_session_doc_timezone(self._tz, doc or {}))

    async def period_now(self, session_id: str) -> str:
        return datetime.now(UTC).astimezone(await self._zone(session_id)).strftime("%Y-%m")

    async def issue(
        self,
        *,
        enrollment_id: str,
        session_id: str,
        student_id: str,
        parent_id: str,
        due_at: datetime,
        send: bool,
        source: str = "roster_add",
    ) -> IssuedFirstMonth:
        zone = await self._zone(session_id)
        now = datetime.now(UTC)
        period = now.astimezone(zone).strftime("%Y-%m")
        existing = await self._ledger.get_invoice_for_enrollment_period(
            enrollment_id, period, statuses=_LIVE_STATUSES
        )
        if existing is not None:
            # A re-activated row already has this month's invoice. Paid:
            # nothing to pay. Unpaid: the hold waits on THAT invoice (it was
            # owed before; an expiry never voids it, see ``owns_invoice``).
            if existing.status == "paid":
                return IssuedFirstMonth(invoice_id=None, amount_cents=0, period=period)
            if existing.status == "draft":
                await self._finalize(existing.invoice_id)
            return IssuedFirstMonth(
                invoice_id=existing.invoice_id,
                amount_cents=int(existing.balance_due_cents),
                period=period,
                owns_invoice=False,
            )
        if source == "waitlist_offer":
            payment_id = await self._paid_at_checkout(
                student_id=student_id, session_id=session_id, period=period
            )
            if payment_id is not None:
                # A registration paid online, then waitlisted: its money is
                # already in for this month. Activation stamps the skip period.
                return IssuedFirstMonth(
                    invoice_id=None, amount_cents=0, period=period, checkout_payment_id=payment_id
                )
        await self._release_orphan_snapshot(enrollment_id, period)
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
                enrollment_id=enrollment_id,
                period=period,
                # The academy-local day the hold ends, so an autopay charge
                # on the due day lands before the expiry sweep.
                due_date=due_at.astimezone(zone).date(),
            )
        )
        invoice_id = str(created["invoice_id"])
        # Open, not draft: payable by link, and a desk payment can be recorded.
        await self._finalize(invoice_id)
        if send:
            await self.send(invoice_id)
        return IssuedFirstMonth(
            invoice_id=invoice_id,
            amount_cents=int(created.get("total_cents") or 0),
            period=period,
        )

    async def _finalize(self, invoice_id: str) -> None:
        invoice = await self._ledger.get_invoice(invoice_id)
        if invoice is not None and invoice.status == "draft":
            await self._ledger.save_invoice(finalize(invoice, now=datetime.now(UTC)))

    async def _release_orphan_snapshot(self, enrollment_id: str, period: str) -> None:
        """A first-month snapshot is stamped CONSUMED when it is priced. If its
        invoice was voided (an expired hold, a voided first month), the
        resolver would still read the month as charged and price it $0, so a
        reused enrollment id would be seated free. No live invoice for the
        period was found above, so any CONSUMED first-month snapshot here is
        orphaned: supersede it."""
        await self._db["billing_calculation_snapshots"].update_many(
            {
                "academy_id": current_academy_id(),
                "enrollment_id": enrollment_id,
                "billing_period_label": period,
                "status": "CONSUMED",
                "calculation_type": "FIRST_MONTH_PRORATION",
            },
            {"$set": {"status": "SUPERSEDED", "superseded_reason": "invoice_voided"}},
        )

    async def send(self, invoice_id: str) -> None:
        # A send failure leaves an open invoice staff can resend; the hold
        # still waits on it.
        await self._send(invoice_id)

    async def payment_in_flight(self, invoice_id: str) -> bool:
        # A parent on an open Checkout page has no attempt row yet. The hold
        # (90 min) outlives the session (31 min), so once it lapses the page
        # can no longer take money and voiding is safe.
        invoice = await self._ledger.get_invoice(invoice_id)
        if invoice is not None and active_checkout_hold(invoice, now=datetime.now(UTC)) is not None:
            return True
        latest = await self._db["payment_attempts"].find_one(
            exclude_non_charge_attempts(
                {"academy_id": current_academy_id(), "invoice_id": invoice_id}
            ),
            {"status": 1},
            sort=[("created_at", -1)],
        )
        return latest is not None and latest.get("status") in _IN_FLIGHT

    async def close_open_checkout(self, invoice_id: str) -> bool:
        """Close the family's open Stripe page so it can no longer take money.

        True when no page is open or Stripe closed it. False when Stripe says the
        page already completed (money may be arriving) or did not answer: the
        page may still be payable, so the caller must not void. A bundled Pay
        balance page closes for its other invoices too; the family reopens it.
        """
        invoice = await self._ledger.get_invoice(invoice_id)
        if invoice is None:
            return True
        now = datetime.now(UTC)
        session_id = active_checkout_hold(invoice, now=now)
        if session_id is None:
            return True
        if not session_id or self._stripe is None:
            return False
        route = await resolve_charge_route(
            connected_accounts=MongoConnectedAccountRepository(self._db),
            settings=self._settings,
            context=f"pay_first close_open_checkout invoice={invoice_id}",
        )
        try:
            await self._stripe.expire_checkout_session(session_id, **route.on_account_kwargs())
        except Exception:
            log.warning(
                "pay_first.checkout_close_refused invoice=%s session=%s",
                invoice_id,
                session_id,
                exc_info=True,
            )
            return False
        released = release_checkout_hold(invoice, now=now, checkout_session_id=session_id)
        if released is not None:
            await self._ledger.save_invoice(released)
        return True

    async def _paid_at_checkout(
        self, *, student_id: str, session_id: str, period: str
    ) -> str | None:
        """This student's checkout payment that paid ``period`` for this
        class, if any, and not already claimed by another hold."""
        for payment_id in await checkout_paid_payment_ids(
            self._db, student_id=student_id, session_id=session_id, period=period
        ):
            if not await self._db["pending_seats"].find_one(
                {"academy_id": current_academy_id(), "checkout_payment_id": payment_id},
                {"_id": 1},
            ):
                return payment_id
        return None

    async def invoice_state(self, invoice_id: str) -> str | None:
        invoice = await self._ledger.get_invoice(invoice_id)
        if invoice is None:
            return None
        return _STATE_BY_STATUS.get(invoice.status, "unpaid")

    async def void(self, invoice_id: str, *, reason: str) -> None:
        await self._void(invoice_id=invoice_id, reason=reason, actor_id="system")


class PendingSeatActivationBilling:
    """``ActivationBilling``: what billing owes a row the moment it exists."""

    def __init__(
        self,
        *,
        db: Any,
        invoicer: PendingSeatInvoicer,
        checkout_ledger: LedgerRegistrationCheckout | None = None,
    ) -> None:
        self._db = db
        self._invoicer = invoicer
        self._enrollments = MongoEnrollmentWriter(db)
        self._checkout_ledger = checkout_ledger

    async def after_activation(self, hold: PendingSeat) -> None:
        if hold.checkout_payment_id and hold.period:
            # Paid at checkout: same marker registration approval writes, so
            # no monthly run or "Bill this month" charges that month again.
            await self._enrollments.add_skip_period(hold.enrollment_id, hold.period)
            if self._checkout_ledger is not None:
                await self._checkout_ledger.record_first_month(
                    payment_ids=[hold.checkout_payment_id],
                    enrollment_id=hold.enrollment_id,
                    student_id=hold.student_id,
                    parent_id=hold.parent_id,
                    actor_id="system",
                )
        current = await self._invoicer.period_now(hold.session_id)
        if not hold.period or current == hold.period:
            return
        # Held across a month boundary. If this month's run already happened,
        # it ran before the row existed and will not run again: bill now.
        ran = await self._db["billing_generation_runs"].find_one(
            {"academy_id": current_academy_id(), "period": current}, {"_id": 1}
        )
        if ran is None:
            return
        issued = await self._invoicer.issue(
            enrollment_id=hold.enrollment_id,
            session_id=hold.session_id,
            student_id=hold.student_id,
            parent_id=hold.parent_id,
            due_at=datetime.now(UTC) + PAYMENT_HOLD_WINDOW,
            send=True,
        )
        log.info(
            "pending_seat.billed_month_after_activation",
            extra={"hold_id": hold.hold_id, "period": current, "invoice_id": issued.invoice_id},
        )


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
    stripe: Any = None,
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
        stripe=stripe,
    )
    holds = MongoPendingSeatRepository(db)
    activate = ActivatePendingSeat(
        holds=holds,
        enrollments=MongoEnrollmentWriter(db),
        academy_id=current_academy_id,
        billing=PendingSeatActivationBilling(
            db=db,
            invoicer=invoicer,
            checkout_ledger=LedgerRegistrationCheckout(compose_record_registration_checkout(db)),
        ),
        sessions=MongoSessionWriter(db),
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
