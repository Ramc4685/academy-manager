"""Enrollment application ports."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Literal, Protocol

from backend.v2.contexts.enrollment.domain.events import EnrollmentLifecycleEvent
from backend.v2.contexts.enrollment.domain.models import (
    Enrollment,
    RosterEntry,
    Session,
    SessionOccurrence,
    Student,
)
from backend.v2.contexts.enrollment.domain.models_extra import WaitlistEntry
from backend.v2.contexts.enrollment.domain.self_service import TrialRequest


class SessionQuery(Protocol):
    async def for_coach_on_date(self, coach_id: str, on_date: date) -> list[Session]: ...
    async def for_coach(self, coach_id: str) -> list[Session]: ...
    async def get(self, session_id: str) -> Session | None: ...
    async def get_many(self, session_ids: list[str]) -> list[Session]: ...


class SessionOccurrenceRepository(Protocol):
    async def get(self, occurrence_id: str) -> SessionOccurrence | None: ...

    async def list_for_session(self, session_id: str) -> list[SessionOccurrence]: ...

    async def list_for_coach_on_date(
        self,
        *,
        coach_id: str,
        on_date: date,
        include_cancelled: bool = False,
    ) -> list[SessionOccurrence]: ...

    async def list_for_coach_upcoming(
        self,
        *,
        coach_id: str,
        now: datetime | None = None,
        limit: int = 100,
    ) -> list[SessionOccurrence]: ...

    # Academy-wide variants of the two coach queries above, for coach
    # supervisors (admin/owner covering any session). Same tenant scope,
    # same cancelled filter, no coach filter.
    async def list_on_date(
        self, *, on_date: date, include_cancelled: bool = False
    ) -> list[SessionOccurrence]: ...

    async def list_upcoming(
        self,
        *,
        now: datetime | None = None,
        limit: int = 100,
    ) -> list[SessionOccurrence]: ...

    async def list_for_session_between(
        self,
        *,
        session_id: str,
        start_at: datetime,
        end_at: datetime,
    ) -> list[SessionOccurrence]: ...

    async def save_many(self, occurrences: list[SessionOccurrence]) -> None: ...

    async def cancel_scheduled(
        self,
        *,
        occurrence_id: str,
        reason: str,
        actor_id: str | None,
        now: datetime,
    ) -> SessionOccurrence | None:
        """CAS ``scheduled`` → ``cancelled`` for one date (issue #671); ``None``
        when the row is missing or no longer scheduled."""
        ...

    async def update_coach_assignment(
        self,
        *,
        occurrence_id: str,
        actual_coach_id: str | None = None,
        substitute_coach_id: str | None = None,
        assignment_reason: str | None = None,
    ) -> SessionOccurrence | None: ...


class EnrollmentQuery(Protocol):
    async def active_for_session(self, session_id: str) -> list[Enrollment]: ...

    async def for_session_in_statuses(
        self, session_id: str, statuses: list[str]
    ) -> list[Enrollment]:
        """Rows for a session in any of ``statuses`` (issue #651).

        ``CancelSession`` needs active AND paused rows: a paused family still
        holds a deferral, a scheduled resume and (from the billing side) an
        expectation of coming back, and cancelling only the active rows
        orphaned all of that.
        """

    async def is_active(self, session_id: str, student_id: str) -> bool: ...
    async def active_for_student(self, student_id: str) -> list[Enrollment]: ...

    async def seat_holding_for_student(self, student_id: str) -> list[Enrollment]:
        """Rows in ``SEAT_HOLDING`` (``active`` or ``held``) for one student.

        Distinct from ``active_for_student`` (active only) and
        ``active_or_paused_for_student`` (active + paused, never held): a
        ``held`` enrollment is a seat-holding re-enrollment (e.g. a
        reclaim-pending / held student) and must count as "the series is
        back on" for any caller — such as win-back outreach (issue #778) —
        that needs to know whether a student currently occupies a seat.
        """

    async def departable_for_student(self, student_id: str) -> list[Enrollment]:
        """Every row for one student that a Drop can still act on (issue #698).

        ``active`` and ``held`` still hold a seat; ``paused`` has already
        released it but is still a live commitment on the roster (#641).
        ``StopAllClasses`` composes over the single-enrollment ``Drop`` use
        case for each of these rows — this method is the read half of that
        loop, kept separate from ``active_or_paused_for_student`` (coach
        passport reads) because the two lists must evolve independently.
        """


class StudentQuery(Protocol):
    async def by_ids(self, student_ids: list[str]) -> list[Student]: ...
    async def get_for_parent(self, parent_id: str, student_id: str) -> Student | None: ...


class RosterQuery(Protocol):
    """Composed read of roster for a session."""

    async def for_session(self, session_id: str) -> list[RosterEntry]: ...


# --- Write-side ports (Wave 2+) ---


class SessionWriter(Protocol):
    async def get(self, session_id: str) -> Session | None: ...

    async def try_reserve_seat(self, session_id: str) -> bool:
        """Atomic capacity check + reserve. Returns False if at capacity."""

    async def release_seat(self, session_id: str) -> None: ...

    async def update_status(self, session_id: str, status: str) -> None: ...

    async def create(self, session: Session) -> None: ...

    async def update(self, session: Session) -> None: ...

    async def find_duplicate_recurring_series(
        self,
        *,
        title: str,
        location: str,
        coach_id: str,
        days_of_week: list[str],
        start_time: str,
        end_time: str,
        timezone: str,
        exclude_session_id: str | None = None,
    ) -> Session | None: ...


class EnrollmentWriter(Protocol):
    async def create(self, enrollment: Enrollment) -> None: ...

    async def create_if_absent(self, enrollment: Enrollment) -> bool: ...

    async def update_status(self, enrollment_id: str, status: str) -> None: ...

    async def update_session(
        self, enrollment_id: str, session_id: str, *, expected_session_id: str | None = None
    ) -> None:
        """With ``expected_session_id``, raises ``EnrollmentMovedConcurrently``
        unless the row is still in that class."""
        ...

    async def update_amount_cents(self, enrollment_id: str, amount_cents: int | None) -> None: ...

    async def add_skip_period(self, enrollment_id: str, period: str) -> None: ...

    async def set_enrolled_at_if_missing(
        self, enrollment_id: str, enrolled_at: datetime
    ) -> None: ...

    async def set_resumed_at(self, enrollment_id: str, resumed_at: datetime) -> None:
        """Stamp the paused/held -> active moment. Billing's daily sweep bills
        the rest of that month from it when the month went unbilled (G5)."""
        ...

    async def mark_withdrawn_if_open(
        self, enrollment_id: str, *, withdrawal_date: datetime
    ) -> Enrollment | None:
        """Atomically move an ``active``/``paused`` row to ``withdrawn`` and
        stamp ``withdrawal_date`` (issue #670).

        Returns the row AS IT WAS before the write, or ``None`` when the row
        was not open (already withdrawn/cancelled, or missing). The pre-image
        is the seat token: only the caller that flipped an ``active`` OR
        ``held`` row releases its seat (a ``paused`` pre-image never does —
        it already released when it paused), so a concurrent double-submit or
        a retry can never decrement ``reserved_seats`` twice.

        Widened by issue #697 to also accept a ``held`` pre-image status —
        Drop must work on a held enrollment.
        """

    async def mark_held_if_active(
        self,
        enrollment_id: str,
        *,
        started_at: datetime,
        return_on: date,
        expires_at: datetime,
        reason: str | None,
    ) -> Enrollment | None:
        """CAS ``active`` -> ``held`` (issue #697). ``reserved_seats`` is left
        untouched — the row keeps its seat. Returns the pre-image, or
        ``None`` when the row was not ``active``."""
        ...

    async def mark_active_if_held(self, enrollment_id: str) -> Enrollment | None:
        """CAS ``held`` -> ``active`` (Return, issue #697).

        MUST NOT call ``try_reserve_seat`` — the seat was never released.
        Returns the pre-image, or ``None`` when the row was not ``held``
        (already returned, reclaimed, or expired)."""
        ...

    async def delete_if_status(
        self, enrollment_id: str, *, allowed: frozenset[str]
    ) -> Enrollment | None:
        """CAS: hard-delete the row iff its status is in ``allowed``.
        Returns the pre-image so the caller knows whether to release a seat."""
        ...

    async def get(self, enrollment_id: str) -> Enrollment | None: ...

    async def find_for_session_student(
        self, session_id: str, student_id: str
    ) -> Enrollment | None: ...

    async def count_active_for_session(self, session_id: str) -> int:
        """How many active enrollment rows this session actually has.

        Needed on the write port so a refused `try_reserve_seat` can be
        explained: `reserved_seats` at capacity with a roster well under it is
        counter drift, not a full session, and the two need different
        admin-facing messages (issue #610).
        """


class StudentWriter(Protocol):
    async def upsert(self, student: Student) -> None: ...

    async def ensure_exists(self, student: Student) -> bool:
        """Insert the student if absent; never modify an existing row.

        `upsert` writes the whole model, which is right for the registration
        approval path (it owns the full profile) and catastrophic for the
        roster path: adding an already-known student re-sent every optional
        field as `None`, wiping date_of_birth, emergency contacts, medical
        notes and — worst — `student_user_id`, silently breaking that
        student's login (issue #610).

        Returns True when a row was created, False when one already existed.
        """


class WaitlistRepository(Protocol):
    async def add(self, entry: WaitlistEntry) -> None: ...

    async def next_waiting(self, session_id: str) -> WaitlistEntry | None: ...

    async def update_status(self, waitlist_id: str, status: str) -> None: ...

    async def find_waiting_for_session_student(
        self, session_id: str, student_id: str
    ) -> WaitlistEntry | None: ...

    async def remove_waiting_for_session_student(
        self, session_id: str, student_id: str
    ) -> None: ...

    # --- Offer window (issue #828) --------------------------------------

    async def get(self, waitlist_id: str) -> WaitlistEntry | None:
        """One entry by id, whatever its status — the confirm route's read."""

    async def mark_offered(
        self, waitlist_id: str, *, offer_expires_at: datetime, holds_seat: bool = True
    ) -> None:
        """``waiting`` -> ``offered``, stamping the confirmation deadline.

        With ``holds_seat`` the seat is already reserved when this is called:
        the entry's ``offered`` status and the session's reserved-seat counter
        together ARE the hold (``SeatAcquisition`` is an in-memory value, not
        a row), so the sweep releases the counter when the window closes.
        Without it (X2) nothing is reserved and nothing may be released.
        """

    async def count_seatless_offers(self, session_id: str) -> int:
        """Open ``offered`` rows on the session that hold no seat yet (X2)."""

    async def give_seat_to_seatless_offer(self, session_id: str) -> WaitlistEntry | None:
        """Atomically flip the oldest open seatless offer to seat-holding and
        return it; ``None`` when there is none (X2). The caller has already
        reserved the seat."""

    async def find_expired_offers(self, *, before: datetime) -> list[WaitlistEntry]:
        """Every ``offered`` entry whose ``offer_expires_at`` is at or before
        ``before`` — the sweep's work list."""

    async def transition_status(self, waitlist_id: str, *, expected: str, to: str) -> bool:
        """Compare-and-set ``expected`` -> ``to``; ``False`` when the row had
        already moved on. Closing an offer (decline, expiry) releases a seat,
        so exactly one closer may win — a blind ``update_status`` would let an
        expiry overwrite a confirmation and hand the same seat out twice."""

    async def list_for_parent(self, parent_id: str) -> list[WaitlistEntry]:
        """Every entry one family owns, oldest first — the parent's own read."""


class EnrollmentEventRepository(Protocol):
    async def record(self, event: EnrollmentLifecycleEvent) -> None: ...

    async def list_for_enrollment(self, enrollment_id: str) -> list[EnrollmentLifecycleEvent]: ...

    async def list_in_range(
        self, *, start: datetime, end: datetime, event_types: frozenset[str]
    ) -> list[EnrollmentLifecycleEvent]:
        """Every event of one of ``event_types`` whose ``occurred_at`` falls in
        ``[start, end)`` (issue #698's leaving report). Read-only; the report
        never writes."""


class EnrollmentBillingSync(Protocol):
    """Cross-context port (issue #651): tell billing that attendance stopped or
    resumed so it can void unpaid future-period invoices, move the autopay
    status and stop dunning ladders.

    INVARIANT — every transition that stops attendance (cancel, withdraw,
    session cancelled, pause) and every resume MUST call this port. A family
    must never be charged for a class they will not attend. Implementations
    are idempotent and never raise into the caller's write path.
    """

    async def apply(
        self,
        *,
        enrollment_id: str,
        transition: str,
        effective_at: datetime,
        reason: str,
        actor_id: str | None,
    ) -> dict[str, Any]: ...


class EnrollmentAutopayLookup(Protocol):
    """Cross-context READ port (issue #674): billing's per-enrollment autopay
    status (``autopay_enrollment_status``: active / paused / disabled / setup
    states) keyed by enrollment id. Adapted in the composition root onto the
    billing repository; enrollment infrastructure never reads billing's
    collections directly. Ids with no billing record are simply absent.
    """

    async def autopay_status_by_enrollment(
        self, enrollment_ids: list[str]
    ) -> dict[str, str | None]: ...


class OccurrenceRosterCleanup(Protocol):
    """Drop a student's FUTURE one-time occurrence roster rows (issue #651).

    Make-up and trial approvals write ``occurrence_roster_entries`` that sit
    outside the enrollment row. When the enrollment is cancelled, withdrawn
    or the whole session is cancelled those rows would otherwise keep the
    student on a coach's day sheet for a class they no longer attend.
    Implementations are best-effort from the caller's point of view: the
    use cases wrap the call in catch/log/continue.
    """

    async def remove_future_for_student(
        self, *, session_id: str, student_id: str, after: datetime
    ) -> int: ...

    async def remove_future_for_session(self, *, session_id: str, after: datetime) -> int:
        """Drop every one-time row for FUTURE occurrences of ``session_id``,
        regardless of student (issue #694).

        A whole-session cancel only walks enrolled students, so make-up and
        trial students — who hold no enrollment row on the session — would
        otherwise keep their one-time rows and render unmarkable on the
        coach roster. Best-effort, like ``remove_future_for_student``.
        """
        ...


class OccurrenceRosterPurge(Protocol):
    """Drop every one-time roster row for ONE cancelled date (issue #671).

    Returns the removed entries so the caller can re-open the make-up
    requests behind them. Best-effort from the use case's point of view.
    """

    async def remove_for_occurrence(self, occurrence_id: str) -> list[Any]: ...


class MakeupReopener(Protocol):
    """Put approved make-ups that targeted a cancelled date back to pending
    (issue #671) so an admin can offer another class.

    ``expires_at`` is mandatory: a re-opened request whose original window has
    already lapsed is flipped straight back to ``expired`` by the next sweep,
    so the family loses an entitlement the academy had granted.
    """

    async def reopen_for_target_occurrence(
        self, occurrence_id: str, *, expires_at: datetime
    ) -> int: ...


class TrialReopener(Protocol):
    """Put approved trials assigned to a cancelled date back to pending
    (issue #671). Returns the reopened requests so the families can be told."""

    async def reopen_for_assigned_occurrence(self, occurrence_id: str) -> list[TrialRequest]: ...


class TrialGuestCancellationNotifier(Protocol):
    """Tells website guests (no account, no Student row) that their trial
    date was called off (L9 A6-1). Best effort; never raises."""

    async def trial_date_cancelled(
        self, *, trials: list[TrialRequest], start_at: datetime, reason: str
    ) -> None: ...


class MakeupPolicyLookup(Protocol):
    """The academy's self-service policy, for the re-opened make-up window."""

    async def get_or_default(self) -> Any: ...


class PayoutPeriodLock(Protocol):
    """Is the coach's payroll for this instant already frozen? (#787)

    Finance owns ``PayoutPeriod``; Enrollment must not import it, so the
    composition layer reshapes it into this one question. Returns the
    blocking period's status (``"approved"`` / ``"paid"``), or ``None``
    when the window is still editable. ``include_draft`` also reports a
    ``"draft"`` period (#1207: it must be recomputed before approval).
    """

    async def locked_status_for(
        self, *, coach_id: str, at: datetime, include_draft: bool = False
    ) -> str | None: ...


class OccurrenceBillingSync(Protocol):
    """Tell billing one dated class was called off (issue #671).

    Sibling of :class:`EnrollmentBillingSync`: a narrow port here, the adapter
    over the billing context's ``ApplyOccurrenceCancellation`` in
    ``composition/occurrence_cancellation.py``. The occurrence write has
    already committed when this runs; the use case logs a failure and stamps
    ``billing_result`` on the lifecycle event, but never reports the cancel
    as failed. Returns a summary dict (``credits`` keyed by enrollment id).
    """

    async def apply(
        self,
        *,
        occurrence_id: str,
        session_id: str,
        start_at: datetime,
        reason: str,
        actor_id: str | None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """``dry_run`` prices every family as a real run would, writing nothing
        (#1207); ``families`` lists ``{enrollment_id, amount_cents, outcome}``."""
        ...


class OccurrenceAttendanceCheck(Protocol):
    """Students marked present or late on one dated class (#1207).

    Coaching owns attendance; a missed class is only credited when this is 0.
    """

    async def present_count(self, occurrence_id: str) -> int | None: ...


class OccurrenceCancellationNotifier(Protocol):
    """Tell the affected families and the coach one date is off (issue #671).

    Best-effort: implementations must not raise into the enrollment write.

    ``extra_student_ids`` are the make-up and trial students whose one-time
    seat for the date was just deleted — they have no enrollment on the
    session, so the roster audience misses them entirely and they would turn
    up at a closed gym. ``credited_student_ids`` are the families billing
    actually credited: the email may only promise a credit to them, and
    ``billing_warning`` carries a staff-facing note when the sync did not run
    at all.
    """

    async def occurrence_cancelled(
        self,
        *,
        session_id: str,
        occurrence_id: str,
        start_at: datetime,
        reason: str,
        actor_id: str | None,
        extra_student_ids: Sequence[str] = (),
        credited_student_ids: Sequence[str] = (),
        billing_warning: str | None = None,
    ) -> None: ...


@dataclass(frozen=True)
class ClosedClassDate:
    """One class date an academy closure called off, with its notice inputs."""

    session_id: str
    start_at: datetime
    one_time_student_ids: tuple[str, ...] = ()
    credited_student_ids: tuple[str, ...] = ()
    billing_warning: str | None = None


@dataclass(frozen=True)
class ClosureNotice:
    """What the closure summary reached: families on the cancelled rosters,
    the ones actually emailed (a roster-only parent with no email is not), and
    whether any send failed."""

    families_affected: int = 0
    families_emailed: int = 0
    failed: bool = False


class AcademyClosureNotifier(Protocol):
    """One email per family (and per staff member) for a whole closure.

    Same audience and money honesty as ``OccurrenceCancellationNotifier``,
    summed over every date the closure cancelled. Best-effort: never raises;
    a failed send is reported in ``ClosureNotice.failed``.
    """

    async def academy_closed(
        self, *, dates: Sequence[ClosedClassDate], reason: str, actor_id: str | None
    ) -> ClosureNotice: ...


class LiveSessionLister(Protocol):
    async def list_live(self) -> list[Session]: ...


#: Re-derives a session's dated rows for the materialisation window, exactly as
#: create/edit do, so a closure finds dates no admin edit has written yet.
OccurrenceMaterializer = Callable[[Session], Awaitable[None]]

#: How far ahead a weekly class's dated rows are materialised.
OCCURRENCE_WINDOW = timedelta(days=60)


#: What the admin chose for the money side of a withdrawal (issue #670).
WithdrawalOutcome = Literal["credit", "refund", "adjustment"]


class EnrollmentMoveBillingSync(Protocol):
    """Cross-context port (issue #669): tell billing an enrollment changed
    session so the CURRENT period is re-priced for the classes still to come
    (debit line / adjustment invoice / ledger credit). Later periods re-price
    through the monthly generator on their own.

    Same contract as ``EnrollmentBillingSync``: idempotent per
    (enrollment, period, from, to) and never raises into the caller's write
    path — the returned dict carries ``billing_result`` for the audit event.
    """

    async def apply_move(
        self,
        *,
        enrollment_id: str,
        from_session_id: str,
        to_session_id: str,
        effective_at: datetime,
        reason: str,
        actor_id: str | None,
        effective_date: date | None = None,
        move_seq: int = 0,
    ) -> dict[str, Any]: ...


class EnrollmentWithdrawalDecisionPort(Protocol):
    """Cross-context port (issue #670): the billing-side half of a withdrawal.

    ``WithdrawEnrollment`` is the only writer of the lifecycle transition; it
    calls this port AFTER winning the status CAS, so only one caller can ever
    reach the money side of a given withdrawal. The adapter lives in
    ``composition/lifecycle_billing.py``.

    Contract:

    * Implementations MUST NOT refuse a withdrawal. A family with nothing to
      credit is a zero-credit result (``credit_none`` plus a
      ``no_credit_reason``), never an exception: the row is already withdrawn
      by the time this runs, and a raise would strand it.
    * ``outcome == "credit"`` issues the early-withdrawal credit ledger entry
      (idempotent on the ledger: a retry returns the entry it already made,
      never a second one) and cancels the legacy Stripe subscription
      (best effort — a failed cancel is reported in ``metadata``).
    * ``refund`` / ``adjustment`` have no automation; the result must say so
      (``refund_manual`` / ``adjustment_manual``) rather than pretend a
      decision was recorded.
    * Returns ``billing_policy``, ``billing_result``, optional ``credit_id``
      and a ``metadata`` dict of strings, all copied onto the lifecycle event.
    """

    async def record_withdrawal_decision(
        self,
        *,
        enrollment: Enrollment,
        outcome: WithdrawalOutcome,
        effective_at: datetime,
        actor_id: str,
        reason: str,
    ) -> dict[str, Any]: ...


class EnrollmentWelcomeNotifier(Protocol):
    """Tells a family they are on a roster (issue #613).

    The enrollment context must never import communications, so this Protocol
    is the seam: the adapter that renders and sends the welcome email lives in
    ``composition/enrollment_welcome_email.py``.

    Implementations are called on a best-effort basis — an approval or a
    roster add must never fail because a mail provider is down — so the call
    sites wrap this in catch/log/continue.
    """

    async def send_welcome(
        self,
        *,
        session_id: str,
        student_name: str,
        parent_user_id: str,
        parent_email: str | None = None,
    ) -> None: ...


class EnrollmentLevelPlacement(Protocol):
    """Puts a newly enrolled child on a pathway level (D-10).

    The adapter lives in ``composition/pathway.py``; enrollment never imports
    student_progress. ``level_id`` None means the program's first level. A
    child who already has a level keeps it. Best-effort: call sites must not
    let a placement failure undo the enrollment. Returns the level placed on,
    None when nothing changed.
    """

    async def place_new_enrollee(
        self, student_id: str, *, level_id: str | None = None, actor_id: str | None = None
    ) -> str | None: ...


#: What changed on a roster (issue #612). One vocabulary for every trigger, so
#: a new lifecycle path has to pick a value rather than invent an alert.
RosterChangeKind = Literal[
    "approved",  # a registration was approved into a session
    "added",  # an admin or coach put a student on the roster directly
    "promoted",  # a waitlisted student took an opened seat
    "moved",  # transferred between sessions (both rosters changed)
    "cancelled",  # enrollment cancelled/removed (admin or parent self-serve)
    # A parent scheduled an end-of-period cancel (#675): the child is STILL on
    # the roster until month end. Distinct from "cancelled" so a coach reading
    # the alert does not drop a student who is still attending — and so staff
    # are not told twice (once now, once when the scheduled cancel runs).
    "cancellation_scheduled",
    "withdrawn",  # enrollment withdrawn mid-term
    "paused",  # enrollment paused (seat released, billing stopped)
    "resumed",  # paused enrollment back on the roster
    "session_cancelled",  # the whole class was cancelled by the academy
]


class RosterChangeNotifier(Protocol):
    """Tells the people who run a session that its roster changed (#612).

    Sibling of :class:`EnrollmentWelcomeNotifier`, and deliberately the same
    shape: a one-method Protocol here, the adapter that resolves recipients
    and sends in ``composition/roster_notifications.py``, because the
    enrollment context may never import communications.

    Implementations are best-effort and MUST NOT be allowed to fail the
    enrollment write — every call site wraps this in catch/log/continue. A
    missed alert is recoverable; a cancellation that reports failure because a
    mail provider blipped is not.

    ``moved`` is a single call carrying both ``from_session_id`` and
    ``to_session_id``: one roster change, two rosters, and the adapter is what
    knows both coaches need telling.
    """

    async def roster_changed(
        self,
        *,
        change: RosterChangeKind,
        session_id: str,
        student_id: str,
        student_name: str | None = None,
        enrollment_id: str | None = None,
        from_session_id: str | None = None,
        to_session_id: str | None = None,
        actor_id: str | None = None,
        parent_user_id: str | None = None,
    ) -> None: ...


class WaitlistOfferNotifier(Protocol):
    """Tells one family that a seat is theirs to claim, or that it moved on.

    A sibling of :class:`RosterChangeNotifier` rather than another ``change``
    kind on it: these two mails are addressed to exactly one family and carry a
    deadline, where ``roster_changed`` fans out to staff. Same contract as
    every notifier port here — best-effort, and never allowed to fail the
    write it follows (issue #828).
    """

    async def waitlist_offer_made(
        self,
        *,
        waitlist_id: str,
        session_id: str,
        student_id: str,
        parent_user_id: str,
        offer_expires_at: datetime,
    ) -> None: ...

    async def waitlist_offer_expired(
        self,
        *,
        waitlist_id: str,
        session_id: str,
        student_id: str,
        parent_user_id: str,
    ) -> None: ...


# --- Hold / departure ports (issue #697) --------------------------------


class EnrollmentDeparturePolicyLookup(Protocol):
    """The academy's departure policy (max hold days, reclaim rule, ...)."""

    async def get_or_default(self) -> Any: ...


class HoldRepository(Protocol):
    """Read/claim over ``held`` enrollment rows for the reclaim algorithm.

    Lives beside ``EnrollmentWriter`` rather than folded into it: the reclaim
    CAS operates on a different predicate shape (session + status +
    unclaimed) with a deterministic sort, and keeping it a separate Protocol
    is what let the fake enforce "never return the same document twice"
    without also having to fake every other enrollment-writer method.
    """

    async def count_reclaimable(self, session_id: str) -> int:
        """Held rows on the session that ``claim_longest_held`` could still
        take. A read only — nothing is claimed (X2: a seatless waitlist offer
        is made only while one of these exists)."""

    async def claim_longest_held(
        self, *, session_id: str, now: datetime, requested_by: str
    ) -> Enrollment | None:
        """Atomically claim the longest-held row for this session:
        ``held`` -> ``reclaim_pending``, ordered by
        ``(hold_started_at ASC, enrollment_id ASC)``. Returns the pre-image,
        or ``None`` when there is no unclaimed held row for this session.
        Never returns the same document twice."""
        ...

    async def claim_expired(
        self, *, enrollment_id: str, now: datetime, requested_by: str
    ) -> Enrollment | None:
        """Atomically claim THIS SPECIFIC held row: ``held`` -> ``reclaim_pending``,
        gated on ``enrollment_id`` (not on session + sort). Used by
        ``ExpireDueHolds`` so an expiry sweep drops the row whose OWN
        ``hold_expires_at`` has passed — never a different, unexpired row on
        the same session (that would be a reclaim, not an expiry, and is
        ``SeatBroker.acquire``'s job). Returns the pre-image, or ``None``
        when the row is no longer ``held`` and unclaimed (already returned,
        already claimed by a concurrent reclaim/expiry, or already dropped)."""
        ...

    async def finalize_reclaim(
        self, enrollment_id: str, *, withdrawal_date: datetime
    ) -> Enrollment | None:
        """CAS ``reclaim_pending`` -> ``withdrawn``. Returns the pre-image."""
        ...

    async def mark_reclaim_orphaned(self, enrollment_id: str, *, now: datetime) -> None:
        """Best-effort: stamp ``hold_reclaim_failed_at`` on a row still
        ``reclaim_pending`` when the claiming caller's own ``finalize_reclaim``
        raised before the withdrawal committed — nobody received this seat.
        Safe to call even when the underlying write actually succeeded
        despite raising (the row is no longer ``reclaim_pending`` by then, so
        this is a no-op): see ``SeatBroker.acquire`` and
        ``ProcessStalledReclaims``."""
        ...

    async def list_stalled(self, *, older_than: datetime) -> list[Enrollment]:
        """Rows stuck in ``reclaim_pending`` whose claim is older than the
        cutoff (crash recovery, see ``ProcessStalledReclaims``)."""
        ...

    async def list_due_for_reminder(self) -> list[Enrollment]:
        """Every ``held`` row (used by ``SendHoldReminders`` to compute which
        reminder, if any, is due for each — see the use case for the math)."""
        ...

    async def list_expired(self, *, now: datetime) -> list[Enrollment]:
        """``held`` rows whose ``hold_expires_at`` has passed."""
        ...


class HoldNotifier(Protocol):
    """Best-effort family email for hold lifecycle events. Never raises into
    the caller's write path. Implementations claim before sending; see
    ``communications/infrastructure/digest_claim.py`` for why the claim, not
    the send, is what makes this idempotent."""

    async def hold_started(
        self,
        *,
        enrollment_id: str,
        hold_seq: int,
        session_id: str,
        student_id: str,
        hold_started_at: datetime,
        hold_return_on: date,
        hold_expires_at: datetime,
    ) -> None:
        """Day-0 notice (issue #740). A hold takes the class off every parent
        surface; without this the family's first word of it was the day-30
        reminder."""
        ...

    async def hold_reclaimed(
        self,
        *,
        enrollment_id: str,
        hold_seq: int,
        session_id: str,
        student_id: str,
        hold_started_at: datetime,
        reason: Literal["reclaimed", "expired", "orphaned"],
        requested_by: str | None,
        billing_result: str | None,
    ) -> None: ...

    async def hold_reminder(
        self,
        *,
        enrollment_id: str,
        hold_seq: int,
        notice_index: int,
        session_id: str,
        student_id: str,
        hold_started_at: datetime,
        hold_return_on: date,
        hold_expires_at: datetime,
    ) -> None: ...

    async def enrollment_dropped(
        self,
        *,
        enrollment_id: str,
        session_id: str,
        student_id: str,
        effective_at: datetime,
        reason: str | None,
    ) -> None:
        """Issue #743: an admin-initiated Drop (or Stop all classes, which is
        one Drop per enrollment) never told the family — only the coach-facing
        roster notice fired. Distinct from ``hold_reclaimed`` even though both
        end an enrollment: a Drop is not a hold event and must not share its
        ``hold_seq``-keyed idempotency namespace."""
        ...

    async def enrollment_returned(
        self,
        *,
        enrollment_id: str,
        session_id: str,
        student_id: str,
        effective_at: datetime,
    ) -> None:
        """Issue #743: mirrors ``hold_started`` for the opposite transition —
        an admin-initiated Return from hold only reached the coach-facing
        roster notice, leaving the family to notice the class reappeared on
        its own."""
        ...
