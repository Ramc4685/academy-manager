"""Pay-first activation: hold a seat until the family pays (2026-12-08).

Owner ask: "if they are registering, I want them to pay and then register."
Online registration already did (checkout before approval). Staff roster adds
and waitlist offer confirmations did not: they created an ``active`` row with
no invoice. Both now call :class:`HoldSeatForPayment`, which keeps the seat
the caller already reserved, issues the first month's invoice (prorated from
today, emailed with a pay link) and records a ``PendingSeat``.

:class:`ProcessPendingSeats` runs every few minutes per academy: a hold whose
invoice is paid becomes an ``active`` enrollment (:class:`ActivatePendingSeat`);
a hold still unpaid at ``expires_at`` gives its seat back and voids its invoice.

A first month that prices to $0 (no classes left this month) has nothing to
pay, so the hold activates at once and the monthly run bills next month.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Protocol

from pydantic import BaseModel

from backend.v2.contexts.enrollment.application.ports import (
    EnrollmentEventRepository,
    EnrollmentWelcomeNotifier,
    EnrollmentWriter,
    RosterChangeNotifier,
    WaitlistRepository,
)
from backend.v2.contexts.enrollment.application.terminal_dependents import (
    notify_roster_change,
)
from backend.v2.contexts.enrollment.domain.events import EnrollmentLifecycleEvent
from backend.v2.contexts.enrollment.domain.models import LIVE, Enrollment
from backend.v2.contexts.enrollment.domain.pending_seat import (
    PAYMENT_HOLD_WINDOW,
    PendingSeat,
    PendingSeatSource,
)
from backend.v2.shared.ids import new_ulid

log = logging.getLogger(__name__)

Clock = Callable[[], datetime]


class IssuedFirstMonth(BaseModel):
    """The invoice a hold waits on. ``invoice_id`` is None when the first
    month priced to $0 and nothing was issued."""

    model_config = {"frozen": True}

    invoice_id: str | None
    amount_cents: int
    period: str
    #: Set when the month was already paid at online checkout (waitlisted
    #: registration): activation stamps ``period`` as a skip period.
    checkout_payment_id: str | None = None
    #: False when the hold waits on an invoice that existed before it (a
    #: re-activated row's unpaid month): never voided by the hold.
    owns_invoice: bool = True


class FirstMonthInvoicer(Protocol):
    """Cross-context port onto billing (adapter in the composition root)."""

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
        """Price and open the first month's invoice under ``enrollment_id``;
        when ``send``, email the family the pay link."""

    async def invoice_state(self, invoice_id: str) -> str | None:
        """``paid``, ``unpaid``, ``partially_paid``, ``void`` or None if gone."""

    async def void(self, invoice_id: str, *, reason: str) -> None: ...

    async def send(self, invoice_id: str) -> None:
        """Email the family the pay link (after the hold is recorded)."""

    async def payment_in_flight(self, invoice_id: str) -> bool:
        """True while a payment on the invoice is still settling (bank debit)."""

    async def close_open_checkout(self, invoice_id: str) -> bool:
        """Close an open payment page. False when it may still take money."""


class ActivationBilling(Protocol):
    """Billing follow-up once a held seat becomes a row: mark a month paid at
    checkout as skipped, and bill a month whose generation already ran while
    the seat was held (a hold that straddled billing day)."""

    async def after_activation(self, hold: PendingSeat) -> None: ...


class PendingSeatRepository(Protocol):
    async def add(self, hold: PendingSeat) -> None: ...

    async def get(self, hold_id: str) -> PendingSeat | None: ...

    async def find_pending_for_session_student(
        self, session_id: str, student_id: str
    ) -> PendingSeat | None: ...

    async def list_open(self) -> list[PendingSeat]:
        """Every ``pending`` hold, plus ``activating`` claims left by a crash."""

    async def list_for_session(self, session_id: str) -> list[PendingSeat]: ...

    async def transition(
        self, hold_id: str, *, expected: str, to: str, updates: dict[str, object] | None = None
    ) -> bool:
        """Compare-and-set the status; False when the row already moved on."""


class SeatReleaser(Protocol):
    async def release_seat(self, session_id: str) -> None: ...


class HoldSeatCommand(BaseModel):
    model_config = {"frozen": True}

    session_id: str
    student_id: str
    parent_id: str
    student_name: str = ""
    source: PendingSeatSource
    actor_id: str | None = None
    waitlist_id: str | None = None
    #: Re-activate this ended row on payment instead of creating one.
    existing_enrollment_id: str | None = None
    #: False when staff take the money at the desk right away: no pay-link
    #: email, the caller records the payment and activates.
    send_invoice: bool = True


class HoldSeatResult(BaseModel):
    model_config = {"frozen": True}

    hold: PendingSeat
    #: Set when the first month priced to $0 and the row is already active.
    activated_enrollment_id: str | None = None


class HoldSeatForPayment:
    """Record a held seat and issue its invoice. The CALLER has already
    reserved the seat (roster add through the SeatBroker, a waitlist offer
    through its own hold), so this never touches the counter on success; on
    failure it raises and the caller gives the seat back."""

    def __init__(
        self,
        *,
        holds: PendingSeatRepository,
        invoicer: FirstMonthInvoicer,
        activate: ActivatePendingSeat,
        academy_id: Callable[[], str],
        clock: Clock = lambda: datetime.now(UTC),
    ) -> None:
        self._holds = holds
        self._invoicer = invoicer
        self._activate = activate
        self._academy_id = academy_id
        self._now = clock

    async def execute(self, cmd: HoldSeatCommand) -> HoldSeatResult:
        now = self._now()
        enrollment_id = cmd.existing_enrollment_id or str(new_ulid())
        expires_at = now + PAYMENT_HOLD_WINDOW
        issued = await self._invoicer.issue(
            enrollment_id=enrollment_id,
            session_id=cmd.session_id,
            student_id=cmd.student_id,
            parent_id=cmd.parent_id,
            due_at=expires_at,
            send=False,
            source=cmd.source,
        )
        hold = PendingSeat(
            hold_id=str(new_ulid()),
            academy_id=self._academy_id(),
            session_id=cmd.session_id,
            student_id=cmd.student_id,
            parent_id=cmd.parent_id,
            student_name=cmd.student_name,
            source=cmd.source,
            enrollment_id=enrollment_id,
            reactivates_existing=cmd.existing_enrollment_id is not None,
            waitlist_id=cmd.waitlist_id,
            invoice_id=issued.invoice_id,
            amount_cents=issued.amount_cents,
            period=issued.period,
            checkout_payment_id=issued.checkout_payment_id,
            owns_invoice=issued.owns_invoice,
            expires_at=expires_at,
            created_at=now,
            created_by=cmd.actor_id,
        )
        try:
            await self._holds.add(hold)
        except BaseException:
            if issued.invoice_id and issued.owns_invoice:
                await _void_quietly(self._invoicer, issued.invoice_id, "hold_not_recorded")
            raise
        if issued.invoice_id is None:
            # Nothing to pay this month: seat them now; next month bills. The
            # hold is recorded and owns the seat, so a failure here must not
            # reach the caller (which would give the seat back): the sweep
            # reads an invoice-less hold as paid and finishes it.
            try:
                activated = await self._activate.execute(hold.hold_id, reason="nothing_due")
            except Exception:
                log.exception(
                    "enrollment.pending_seat_activate_failed", extra={"hold_id": hold.hold_id}
                )
                activated = None
            return HoldSeatResult(hold=hold, activated_enrollment_id=activated)
        if cmd.send_invoice:
            # Sent only once the hold exists: a duplicate-add loser never
            # emails a link to an invoice it then voids.
            try:
                await self._invoicer.send(issued.invoice_id)
            except Exception:
                log.exception(
                    "enrollment.pending_seat_send_failed", extra={"hold_id": hold.hold_id}
                )
        return HoldSeatResult(hold=hold)


class ActivatePendingSeat:
    """Turn a paid hold into an ``active`` enrollment. Idempotent: a hold
    already activated returns its enrollment id; a lost race returns None."""

    def __init__(
        self,
        *,
        holds: PendingSeatRepository,
        enrollments: EnrollmentWriter,
        academy_id: Callable[[], str],
        enrollment_events: EnrollmentEventRepository | None = None,
        roster_notifier: RosterChangeNotifier | None = None,
        welcome_notifier: EnrollmentWelcomeNotifier | None = None,
        billing: ActivationBilling | None = None,
        sessions: SeatReleaser | None = None,
        clock: Clock = lambda: datetime.now(UTC),
    ) -> None:
        self._billing = billing
        self._sessions = sessions
        self._holds = holds
        self._enrollments = enrollments
        self._academy_id = academy_id
        self._events = enrollment_events
        self._roster_notifier = roster_notifier
        self._welcome_notifier = welcome_notifier
        self._now = clock

    async def execute(self, hold_id: str, *, reason: str = "paid") -> str | None:
        hold = await self._holds.get(hold_id)
        if hold is None:
            return None
        if hold.status == "activated":
            return hold.enrollment_id
        if hold.status == "pending":
            if not await self._holds.transition(hold_id, expected="pending", to="activating"):
                return None
        elif hold.status != "activating":
            return None
        now = self._now()
        live = await self._enrollments.find_for_session_student(hold.session_id, hold.student_id)
        if live is not None and live.status in LIVE and live.enrollment_id != hold.enrollment_id:
            # Seated another way while the link was out (free add, online
            # registration, copy class). Never a second row: close the hold,
            # give its seat back, and flag the payment for staff to refund.
            await self._holds.transition(
                hold_id,
                expected="activating",
                to="cancelled",
                updates={"ended_at": now, "end_reason": "already_enrolled"},
            )
            if self._sessions is not None:
                try:
                    await self._sessions.release_seat(hold.session_id)
                except Exception:
                    log.exception(
                        "enrollment.pending_seat_release_failed", extra={"hold_id": hold_id}
                    )
            log.error(
                "enrollment.pending_seat_paid_but_already_enrolled",
                extra={
                    "hold_id": hold_id,
                    "invoice_id": hold.invoice_id,
                    "enrollment_id": live.enrollment_id,
                },
            )
            return None
        if hold.reactivates_existing:
            await self._enrollments.update_status(hold.enrollment_id, "active")
        else:
            # created_at = activation. The paid month's invoice carries this
            # id, so the monthly run sees that month as billed; a month whose
            # run already happened while the seat was held is billed by
            # ``ActivationBilling``.
            await self._enrollments.create_if_absent(
                Enrollment(
                    enrollment_id=hold.enrollment_id,
                    academy_id=self._academy_id(),
                    session_id=hold.session_id,
                    student_id=hold.student_id,
                    status="active",
                    created_at=now,
                )
            )
        if self._billing is not None:
            # Before ``activated`` and allowed to raise: a lost skip period
            # bills a checkout-paid month again. The hold stays ``activating``
            # and the sweep retries; both steps are idempotent.
            await self._billing.after_activation(hold)
        await self._holds.transition(
            hold_id, expected="activating", to="activated", updates={"activated_at": now}
        )
        await self._after_activation(hold, now=now, reason=reason)
        return hold.enrollment_id

    async def _after_activation(self, hold: PendingSeat, *, now: datetime, reason: str) -> None:
        """Best-effort side effects; the seat and row are already settled."""
        if self._events is not None:
            try:
                await self._events.record(
                    EnrollmentLifecycleEvent(
                        event_id=str(new_ulid()),
                        academy_id=hold.academy_id,
                        event_type="created",
                        enrollment_id=hold.enrollment_id,
                        waitlist_id=hold.waitlist_id,
                        session_id=hold.session_id,
                        student_id=hold.student_id,
                        actor_id=hold.created_by,
                        reason=f"pay_first_{hold.source}:{reason}",
                        effective_at=now,
                        occurred_at=now,
                        billing_result=hold.invoice_id,
                    )
                )
            except Exception:
                log.exception(
                    "enrollment.pending_seat_event_failed", extra={"hold_id": hold.hold_id}
                )
        if self._welcome_notifier is not None:
            try:
                await self._welcome_notifier.send_welcome(
                    session_id=hold.session_id,
                    student_name=hold.student_name,
                    parent_user_id=hold.parent_id,
                )
            except Exception:
                log.exception(
                    "enrollment.pending_seat_welcome_failed", extra={"hold_id": hold.hold_id}
                )
        await notify_roster_change(
            self._roster_notifier,
            change="added",
            session_id=hold.session_id,
            student_id=hold.student_id,
            student_name=hold.student_name,
            enrollment_id=hold.enrollment_id,
            actor_id=hold.created_by,
            parent_user_id=hold.parent_id,
        )


class CancelPendingSeat:
    """Staff withdraw a payment link, or the hold window ran out."""

    def __init__(
        self,
        *,
        holds: PendingSeatRepository,
        invoicer: FirstMonthInvoicer,
        sessions: SeatReleaser,
        waitlist: WaitlistRepository | None = None,
        on_seat_freed: Callable[[str], Awaitable[object]] | None = None,
        clock: Clock = lambda: datetime.now(UTC),
    ) -> None:
        self._holds = holds
        self._invoicer = invoicer
        self._sessions = sessions
        self._waitlist = waitlist
        self._on_seat_freed = on_seat_freed
        self._now = clock

    async def execute(self, hold_id: str, *, reason: str = "cancelled_by_staff") -> bool:
        hold = await self._holds.get(hold_id)
        if hold is None or hold.status != "pending":
            return False
        to = "expired" if reason == "expired" else "cancelled"
        # Money first. A paid, part-paid or still-settling invoice keeps its
        # seat (the sweep activates it, or staff decide). Otherwise void it
        # BEFORE closing the hold: a void refuses an invoice with money on it,
        # so a payment that landed a moment ago stops the cancel here instead
        # of leaving money taken with the seat given away.
        if hold.invoice_id:
            state = await self._invoicer.invoice_state(hold.invoice_id)
            if state in ("paid", "partially_paid"):
                return False
            # Staff only: the link is emailed with a live Stripe page, so without
            # closing it a cancel waits out the page. The expiry sweep waits.
            if reason == "cancelled_by_staff" and not await self._invoicer.close_open_checkout(
                hold.invoice_id
            ):
                return False
            if await self._invoicer.payment_in_flight(hold.invoice_id):
                return False
            if state != "void" and hold.owns_invoice:
                try:
                    await self._invoicer.void(hold.invoice_id, reason=f"pay_first_{to}")
                except Exception:
                    log.exception("enrollment.pending_seat_void_failed", extra={"hold_id": hold_id})
                    return False
        if not await self._holds.transition(
            hold_id,
            expected="pending",
            to=to,
            updates={"ended_at": self._now(), "end_reason": reason},
        ):
            return False
        try:
            await self._sessions.release_seat(hold.session_id)
        except Exception:
            log.exception("enrollment.pending_seat_release_failed", extra={"hold_id": hold_id})
        if hold.waitlist_id and self._waitlist is not None:
            try:
                await self._waitlist.transition_status(
                    hold.waitlist_id, expected="promoted", to="expired"
                )
            except Exception:
                log.exception("enrollment.pending_seat_waitlist_close_failed")
        if self._on_seat_freed is not None:
            try:
                await self._on_seat_freed(hold.session_id)
            except Exception:
                log.exception("enrollment.pending_seat_reoffer_failed", extra={"hold_id": hold_id})
        return True


class ProcessPendingSeats:
    """The per-academy sweep: activate paid holds, expire unpaid ones."""

    def __init__(
        self,
        *,
        holds: PendingSeatRepository,
        invoicer: FirstMonthInvoicer,
        activate: ActivatePendingSeat,
        cancel: CancelPendingSeat,
        clock: Clock = lambda: datetime.now(UTC),
    ) -> None:
        self._holds = holds
        self._invoicer = invoicer
        self._activate = activate
        self._cancel = cancel
        self._now = clock

    async def execute(self) -> dict[str, int]:
        totals = {"activated": 0, "expired": 0, "waiting": 0, "failed": 0}
        now = self._now()
        for hold in await self._holds.list_open():
            try:
                if hold.status == "activating":
                    # A crash between the claim and the row write: finish it.
                    if await self._activate.execute(hold.hold_id):
                        totals["activated"] += 1
                    continue
                state = (
                    await self._invoicer.invoice_state(hold.invoice_id)
                    if hold.invoice_id
                    else "paid"
                )
                if state == "paid":
                    if await self._activate.execute(hold.hold_id):
                        totals["activated"] += 1
                elif _aware(hold.expires_at) <= now and state != "partially_paid":
                    # Partly paid: money is in, so never void it silently;
                    # it stays held and shows to staff.
                    if await self._cancel.execute(hold.hold_id, reason="expired"):
                        totals["expired"] += 1
                else:
                    totals["waiting"] += 1
            except Exception:
                totals["failed"] += 1
                log.exception(
                    "enrollment.pending_seat_process_failed", extra={"hold_id": hold.hold_id}
                )
        return totals


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


async def _void_quietly(invoicer: FirstMonthInvoicer, invoice_id: str, reason: str) -> None:
    try:
        await invoicer.void(invoice_id, reason=reason)
    except Exception:
        log.exception("enrollment.pending_seat_void_failed", extra={"invoice_id": invoice_id})
