"""Pay-first activation (2026-12-08): hold, activate, expire, roster add, waitlist."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import pytest
from pymongo.errors import DuplicateKeyError

from backend.v2.contexts.enrollment.application.use_cases.admin_writes import (
    EditRosterAdd,
    EditRosterAddCommand,
)
from backend.v2.contexts.enrollment.application.use_cases.pending_seats import (
    ActivatePendingSeat,
    CancelPendingSeat,
    HoldSeatCommand,
    HoldSeatForPayment,
    IssuedFirstMonth,
    ProcessPendingSeats,
)
from backend.v2.contexts.enrollment.domain.errors import (
    PayFirstUnavailable,
    StudentPaymentPending,
)
from backend.v2.contexts.enrollment.domain.models import Enrollment, Session
from backend.v2.contexts.enrollment.domain.pending_seat import PendingSeat
from backend.v2.tests.fixtures.enrollment_fakes import FakeEnrollmentWriter, FakeSessionWriter

NOW = datetime(2026, 12, 8, 15, 0, tzinfo=UTC)
ACAD = "acad-1"


@dataclass
class FakeHolds:
    rows: dict[str, PendingSeat] = field(default_factory=dict)

    async def add(self, hold: PendingSeat) -> None:
        if await self.find_pending_for_session_student(hold.session_id, hold.student_id):
            raise DuplicateKeyError("one open hold per child and class")
        self.rows[hold.hold_id] = hold

    async def get(self, hold_id: str) -> PendingSeat | None:
        return self.rows.get(hold_id)

    async def find_pending_for_session_student(
        self, session_id: str, student_id: str
    ) -> PendingSeat | None:
        return next(
            (
                h
                for h in self.rows.values()
                if h.session_id == session_id
                and h.student_id == student_id
                and h.status in ("pending", "activating")
            ),
            None,
        )

    async def list_open(self) -> list[PendingSeat]:
        return [h for h in self.rows.values() if h.status in ("pending", "activating")]

    async def list_for_session(self, session_id: str) -> list[PendingSeat]:
        return [h for h in self.rows.values() if h.session_id == session_id]

    async def transition(
        self, hold_id: str, *, expected: str, to: str, updates: dict[str, object] | None = None
    ) -> bool:
        hold = self.rows.get(hold_id)
        if hold is None or hold.status != expected:
            return False
        self.rows[hold_id] = hold.model_copy(update={"status": to, **(updates or {})})
        return True


@dataclass
class FakeInvoicer:
    amount_cents: int = 6_000
    states: dict[str, str] = field(default_factory=dict)
    issued: list[dict[str, object]] = field(default_factory=list)
    voided: list[str] = field(default_factory=list)
    sent: list[str] = field(default_factory=list)
    in_flight: set[str] = field(default_factory=set)
    # A live Stripe page counts as in flight, as in the real adapter.
    open_pages: set[str] = field(default_factory=set)
    unclosable_pages: set[str] = field(default_factory=set)
    closed_pages: list[str] = field(default_factory=list)

    async def send(self, invoice_id: str) -> None:
        self.sent.append(invoice_id)

    async def payment_in_flight(self, invoice_id: str) -> bool:
        return invoice_id in self.in_flight or invoice_id in self.open_pages

    async def close_open_checkout(self, invoice_id: str) -> bool:
        if invoice_id in self.unclosable_pages:
            return False
        if invoice_id in self.open_pages:
            self.open_pages.discard(invoice_id)
            self.closed_pages.append(invoice_id)
        return True

    async def issue(self, **kwargs: object) -> IssuedFirstMonth:
        self.issued.append(kwargs)
        if self.amount_cents <= 0:
            return IssuedFirstMonth(invoice_id=None, amount_cents=0, period="2026-12")
        invoice_id = f"inv-{len(self.issued)}"
        self.states[invoice_id] = "unpaid"
        return IssuedFirstMonth(
            invoice_id=invoice_id, amount_cents=self.amount_cents, period="2026-12"
        )

    async def invoice_state(self, invoice_id: str) -> str | None:
        return self.states.get(invoice_id)

    async def void(self, invoice_id: str, *, reason: str) -> None:
        self.voided.append(invoice_id)
        self.states[invoice_id] = "void"


class FakeEnrollments(FakeEnrollmentWriter):
    async def create_if_absent(self, enrollment: Enrollment) -> bool:
        if enrollment.enrollment_id in self.rows:
            return False
        self.rows[enrollment.enrollment_id] = enrollment
        return True


@dataclass
class FakeStudents:
    async def ensure_exists(self, student: object) -> None:
        return None


@dataclass
class Stack:
    holds: FakeHolds
    invoicer: FakeInvoicer
    enrollments: FakeEnrollments
    sessions: FakeSessionWriter
    hold: HoldSeatForPayment
    activate: ActivatePendingSeat
    cancel: CancelPendingSeat
    process: ProcessPendingSeats
    reoffered: list[str]


def _stack(*, amount_cents: int = 6_000, price: int | None = 8_000, clock=lambda: NOW) -> Stack:
    holds = FakeHolds()
    invoicer = FakeInvoicer(amount_cents=amount_cents)
    enrollments = FakeEnrollments()
    sessions = FakeSessionWriter()
    sessions.sessions["sess-1"] = Session(
        session_id="sess-1",
        academy_id=ACAD,
        coach_id="coach-1",
        title="Juniors",
        location="Court 1",
        start_at=NOW,
        end_at=NOW + timedelta(hours=1),
        capacity=2,
        amount_cents=price,
    )
    reoffered: list[str] = []

    async def reoffer(session_id: str) -> None:
        reoffered.append(session_id)

    activate = ActivatePendingSeat(
        holds=holds, enrollments=enrollments, academy_id=lambda: ACAD, clock=clock
    )
    cancel = CancelPendingSeat(
        holds=holds, invoicer=invoicer, sessions=sessions, on_seat_freed=reoffer, clock=clock
    )
    return Stack(
        holds=holds,
        invoicer=invoicer,
        enrollments=enrollments,
        sessions=sessions,
        hold=HoldSeatForPayment(
            holds=holds, invoicer=invoicer, activate=activate, academy_id=lambda: ACAD, clock=clock
        ),
        activate=activate,
        cancel=cancel,
        process=ProcessPendingSeats(
            holds=holds, invoicer=invoicer, activate=activate, cancel=cancel, clock=clock
        ),
        reoffered=reoffered,
    )


def _roster_add(stack: Stack) -> EditRosterAdd:
    use_case = EditRosterAdd(
        sessions=stack.sessions,
        enrollments=stack.enrollments,
        students=FakeStudents(),
        academy_id=ACAD,
    )
    use_case.set_pay_first(hold=stack.hold, holds=stack.holds)
    return use_case


def _cmd(**overrides: object) -> EditRosterAddCommand:
    return EditRosterAddCommand(
        session_id="sess-1",
        student_id="st-1",
        parent_id="p-1",
        full_name="Alice",
        billing_mode="payment_link",
        **overrides,
    )


async def test_roster_add_holds_the_seat_and_creates_no_enrollment_until_paid() -> None:
    stack = _stack()

    outcome = await _roster_add(stack).execute_pay_first(_cmd())

    assert outcome.enrollment_id is None and outcome.hold is not None
    assert stack.enrollments.rows == {}
    assert stack.sessions.reserved_seats["sess-1"] == 1
    assert stack.invoicer.sent == [outcome.hold.invoice_id]  # emailed after the hold exists
    assert stack.invoicer.issued[0]["enrollment_id"] == outcome.hold.enrollment_id
    assert outcome.hold.expires_at == NOW + timedelta(hours=48)


async def test_paid_hold_becomes_an_active_row_under_the_invoiced_id() -> None:
    stack = _stack()
    outcome = await _roster_add(stack).execute_pay_first(_cmd())
    assert outcome.hold is not None
    stack.invoicer.states[outcome.hold.invoice_id or ""] = "paid"

    totals = await stack.process.execute()

    assert totals["activated"] == 1
    row = stack.enrollments.rows[outcome.hold.enrollment_id]
    assert row.status == "active"
    assert stack.holds.rows[outcome.hold.hold_id].status == "activated"
    # Seat already counted at hold time: activation never reserves again.
    assert stack.sessions.reserved_seats["sess-1"] == 1
    # Running again changes nothing.
    assert (await stack.process.execute())["activated"] == 0


async def test_unpaid_hold_expires_frees_the_seat_voids_and_reoffers() -> None:
    later = NOW + timedelta(hours=49)
    stack = _stack(clock=lambda: later)
    stack.hold._now = lambda: NOW  # held 49h ago
    outcome = await _roster_add(stack).execute_pay_first(_cmd())
    assert outcome.hold is not None

    totals = await stack.process.execute()

    assert totals["expired"] == 1
    assert stack.holds.rows[outcome.hold.hold_id].status == "expired"
    assert stack.sessions.reserved_seats["sess-1"] == 0
    assert stack.invoicer.voided == [outcome.hold.invoice_id]
    assert stack.reoffered == ["sess-1"]
    assert stack.enrollments.rows == {}


async def test_partly_paid_hold_is_never_expired_silently() -> None:
    later = NOW + timedelta(hours=49)
    stack = _stack(clock=lambda: later)
    stack.hold._now = lambda: NOW
    outcome = await _roster_add(stack).execute_pay_first(_cmd())
    assert outcome.hold is not None
    stack.invoicer.states[outcome.hold.invoice_id or ""] = "partially_paid"

    totals = await stack.process.execute()

    assert totals == {"activated": 0, "expired": 0, "waiting": 1, "failed": 0}
    assert stack.invoicer.voided == []


async def test_nothing_due_activates_at_once() -> None:
    stack = _stack(amount_cents=0)

    outcome = await _roster_add(stack).execute_pay_first(_cmd())

    assert outcome.enrollment_id is not None
    assert stack.enrollments.rows[outcome.enrollment_id].status == "active"


async def test_unpriced_class_is_refused_before_a_seat_is_taken() -> None:
    stack = _stack(price=None)

    with pytest.raises(PayFirstUnavailable):
        await _roster_add(stack).execute_pay_first(_cmd())

    assert stack.sessions.reserved_seats.get("sess-1", 0) == 0
    assert stack.invoicer.issued == []


async def test_second_add_while_a_link_is_out_is_refused() -> None:
    stack = _stack()
    use_case = _roster_add(stack)
    await use_case.execute_pay_first(_cmd())

    with pytest.raises(StudentPaymentPending):
        await use_case.execute_pay_first(_cmd())

    assert stack.sessions.reserved_seats["sess-1"] == 1


async def test_a_free_or_plain_add_while_a_link_is_out_is_refused() -> None:
    """A free seat on top of an open hold would take a second seat, and the
    parent paying the link later would leave money on a cancelled hold."""
    stack = _stack()
    use_case = _roster_add(stack)
    await use_case.execute_pay_first(_cmd())

    with pytest.raises(StudentPaymentPending):
        await use_case.execute(_cmd().model_copy(update={"billing_mode": "free"}))

    assert stack.sessions.reserved_seats["sess-1"] == 1
    assert stack.enrollments.rows == {}


async def test_a_billing_failure_at_activation_leaves_the_hold_for_the_sweep() -> None:
    """The skip-period write must land before ``activated``: if it fails the
    hold stays ``activating`` and the next sweep finishes it."""
    stack = _stack()
    outcome = await _roster_add(stack).execute_pay_first(_cmd())
    assert outcome.hold is not None
    stack.invoicer.states[outcome.hold.invoice_id or ""] = "paid"
    calls: list[str] = []

    class _FlakyBilling:
        async def after_activation(self, hold: object) -> None:
            calls.append("billing")
            if len(calls) == 1:
                raise RuntimeError("mongo blip")

    stack.activate._billing = _FlakyBilling()

    first = await stack.process.execute()
    assert first["failed"] == 1
    assert stack.holds.rows[outcome.hold.hold_id].status == "activating"

    second = await stack.process.execute()
    assert second["activated"] == 1
    assert stack.holds.rows[outcome.hold.hold_id].status == "activated"
    assert calls == ["billing", "billing"]


async def test_staff_cancel_closes_the_open_payment_page_then_frees_the_seat() -> None:
    """The emailed link opens a live Stripe page; a cancel right after a
    mistaken add must close it rather than wait it out."""
    stack = _stack()
    outcome = await _roster_add(stack).execute_pay_first(_cmd())
    assert outcome.hold is not None and outcome.hold.invoice_id
    stack.invoicer.open_pages.add(outcome.hold.invoice_id)

    assert await stack.cancel.execute(outcome.hold.hold_id) is True

    assert stack.invoicer.closed_pages == [outcome.hold.invoice_id]
    assert stack.invoicer.voided == [outcome.hold.invoice_id]
    assert stack.holds.rows[outcome.hold.hold_id].status == "cancelled"
    assert stack.sessions.reserved_seats["sess-1"] == 0


async def test_staff_cancel_keeps_the_seat_when_the_page_may_still_take_money() -> None:
    stack = _stack()
    outcome = await _roster_add(stack).execute_pay_first(_cmd())
    assert outcome.hold is not None and outcome.hold.invoice_id
    stack.invoicer.open_pages.add(outcome.hold.invoice_id)
    stack.invoicer.unclosable_pages.add(outcome.hold.invoice_id)

    assert await stack.cancel.execute(outcome.hold.hold_id) is False

    assert stack.invoicer.voided == []
    assert stack.holds.rows[outcome.hold.hold_id].status == "pending"
    assert stack.sessions.reserved_seats["sess-1"] == 1


async def test_the_expiry_sweep_never_closes_a_page_the_family_has_open() -> None:
    later = NOW + timedelta(hours=49)
    stack = _stack(clock=lambda: later)
    stack.hold._now = lambda: NOW
    outcome = await _roster_add(stack).execute_pay_first(_cmd())
    assert outcome.hold is not None and outcome.hold.invoice_id
    stack.invoicer.open_pages.add(outcome.hold.invoice_id)

    totals = await stack.process.execute()

    assert totals["expired"] == 0
    assert stack.invoicer.closed_pages == []
    assert stack.holds.rows[outcome.hold.hold_id].status == "pending"


async def test_failed_invoice_gives_the_seat_back() -> None:
    stack = _stack()

    async def boom(**_: object) -> IssuedFirstMonth:
        raise RuntimeError("stripe down")

    stack.invoicer.issue = boom  # type: ignore[method-assign]

    with pytest.raises(RuntimeError):
        await _roster_add(stack).execute_pay_first(_cmd())

    assert stack.sessions.reserved_seats["sess-1"] == 0
    assert stack.holds.rows == {}


async def test_staff_cancel_after_payment_is_refused() -> None:
    stack = _stack()
    outcome = await _roster_add(stack).execute_pay_first(_cmd())
    assert outcome.hold is not None
    stack.invoicer.states[outcome.hold.invoice_id or ""] = "paid"
    await stack.process.execute()

    assert await stack.cancel.execute(outcome.hold.hold_id) is False
    assert stack.sessions.reserved_seats["sess-1"] == 1


async def test_reactivation_reuses_the_ended_row() -> None:
    stack = _stack()
    stack.enrollments.rows["enr-old"] = Enrollment(
        enrollment_id="enr-old",
        academy_id=ACAD,
        session_id="sess-1",
        student_id="st-1",
        status="dropped",
    )
    result = await stack.hold.execute(
        HoldSeatCommand(
            session_id="sess-1",
            student_id="st-1",
            parent_id="p-1",
            source="waitlist_offer",
            waitlist_id="wl-1",
            existing_enrollment_id="enr-old",
        )
    )
    stack.invoicer.states[result.hold.invoice_id or ""] = "paid"

    await stack.process.execute()

    assert stack.enrollments.rows["enr-old"].status == "active"
    assert len(stack.enrollments.rows) == 1


async def test_crash_after_claim_is_finished_by_the_next_sweep() -> None:
    stack = _stack()
    outcome = await _roster_add(stack).execute_pay_first(_cmd())
    assert outcome.hold is not None
    await stack.holds.transition(outcome.hold.hold_id, expected="pending", to="activating")

    totals = await stack.process.execute()

    assert totals["activated"] == 1
    assert stack.enrollments.rows[outcome.hold.enrollment_id].status == "active"


async def test_an_expiry_never_closes_a_hold_whose_payment_is_settling() -> None:
    later = NOW + timedelta(hours=49)
    stack = _stack(clock=lambda: later)
    stack.hold._now = lambda: NOW
    outcome = await _roster_add(stack).execute_pay_first(_cmd())
    assert outcome.hold is not None
    stack.invoicer.in_flight.add(outcome.hold.invoice_id or "")

    totals = await stack.process.execute()

    assert totals["expired"] == 0
    assert stack.holds.rows[outcome.hold.hold_id].status == "pending"
    assert stack.invoicer.voided == []
    assert stack.sessions.reserved_seats["sess-1"] == 1


async def test_a_void_that_fails_keeps_the_seat() -> None:
    stack = _stack()
    outcome = await _roster_add(stack).execute_pay_first(_cmd())
    assert outcome.hold is not None

    async def refuse(invoice_id: str, *, reason: str) -> None:
        raise ValueError("void invoices cannot receive payments")

    stack.invoicer.void = refuse  # type: ignore[method-assign]

    assert await stack.cancel.execute(outcome.hold.hold_id) is False
    assert stack.holds.rows[outcome.hold.hold_id].status == "pending"
    assert stack.sessions.reserved_seats["sess-1"] == 1


async def test_paid_hold_for_a_child_seated_another_way_never_makes_a_second_row() -> None:
    stack = _stack()
    stack.activate._sessions = stack.sessions
    outcome = await _roster_add(stack).execute_pay_first(_cmd())
    assert outcome.hold is not None
    stack.enrollments.rows["enr-other"] = Enrollment(
        enrollment_id="enr-other",
        academy_id=ACAD,
        session_id="sess-1",
        student_id="st-1",
        status="active",
    )
    stack.invoicer.states[outcome.hold.invoice_id or ""] = "paid"

    await stack.process.execute()

    assert list(stack.enrollments.rows) == ["enr-other"]
    assert stack.holds.rows[outcome.hold.hold_id].status == "cancelled"
    assert stack.sessions.reserved_seats["sess-1"] == 0


async def test_a_reused_invoice_is_never_voided_by_the_hold() -> None:
    stack = _stack()

    async def existing(**kwargs: object) -> IssuedFirstMonth:
        stack.invoicer.states["inv-old"] = "unpaid"
        return IssuedFirstMonth(
            invoice_id="inv-old", amount_cents=5_000, period="2026-12", owns_invoice=False
        )

    stack.invoicer.issue = existing  # type: ignore[method-assign]
    result = await stack.hold.execute(
        HoldSeatCommand(
            session_id="sess-1", student_id="st-1", parent_id="p-1", source="waitlist_offer"
        )
    )

    assert await stack.cancel.execute(result.hold.hold_id) is True
    assert stack.invoicer.voided == []
