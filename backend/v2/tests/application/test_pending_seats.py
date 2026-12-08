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
    assert stack.invoicer.issued[0]["send"] is True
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
