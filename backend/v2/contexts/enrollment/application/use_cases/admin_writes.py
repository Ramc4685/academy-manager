"""Admin write use cases for Enrollment — sessions + roster + waitlist.

CreateSession, EditSession, CancelSession, EditRoster, TransferEnrollment,
PauseEnrollment, ResumeEnrollment, AdminPromoteFromWaitlist, JoinWaitlist,
SkipWaitlist, RemoveFromWaitlist.

Each emits the right domain event so downstream handlers (waitlist
promotion on cancellation, comms notifications, etc.) react.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Literal, NoReturn, Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field
from pymongo.errors import DuplicateKeyError

from backend.v2.contexts.enrollment.application.ports import (
    EnrollmentBillingSync,
    EnrollmentEventRepository,
    EnrollmentLevelPlacement,
    EnrollmentMoveBillingSync,
    EnrollmentQuery,
    EnrollmentWelcomeNotifier,
    EnrollmentWithdrawalDecisionPort,
    EnrollmentWriter,
    HoldNotifier,
    OccurrenceRosterCleanup,
    RosterChangeNotifier,
    SessionWriter,
    StudentQuery,
    StudentWriter,
    WaitlistRepository,
    WithdrawalOutcome,
)
from backend.v2.contexts.enrollment.application.pricing_state import is_unpriced
from backend.v2.contexts.enrollment.application.seat_broker import SeatAcquisition, SeatBroker

# Issue #782: these three used to be private helpers defined right here, which
# is why `seat_broker.finalize_reclaim` — a terminal transition just like a
# withdrawal — could not reach them and ended up a half-drop. They now live in
# `terminal_dependents`, a ports-only module both this file and the broker can
# import, alongside the bundle that calls all of them in order.
from backend.v2.contexts.enrollment.application.terminal_dependents import (
    TerminalDependents,
    close_terminal_enrollment_dependents,
)
from backend.v2.contexts.enrollment.application.terminal_dependents import (
    drop_future_occurrence_roster as _drop_future_occurrence_roster,
)
from backend.v2.contexts.enrollment.application.terminal_dependents import (
    drop_future_occurrence_roster_for_session as _drop_future_occurrence_roster_for_session,
)
from backend.v2.contexts.enrollment.application.terminal_dependents import (
    notify_roster_change as _notify_roster_change,
)
from backend.v2.contexts.enrollment.application.terminal_dependents import (
    retire_scheduled_actions as _retire_scheduled_actions,
)
from backend.v2.contexts.enrollment.application.use_cases.billing_deferrals import (
    BillingDeferral,
    BillingDeferralRepository,
    paused_billing_periods,
)
from backend.v2.contexts.enrollment.application.use_cases.pending_seats import (
    HoldSeatCommand,
    HoldSeatForPayment,
    PendingSeatRepository,
)
from backend.v2.contexts.enrollment.application.use_cases.scheduled_actions import (
    ScheduledEnrollmentActionRepository,
)
from backend.v2.contexts.enrollment.domain.departure_policy import (
    DepartureReasonCode,
    EnrollmentNotPausable,
)
from backend.v2.contexts.enrollment.domain.errors import (
    # Explicitly re-exported: the interface layer raises 422 on this but may not
    # import domain modules directly (import-linter rule 4).
    AcademyTimezoneUnset as AcademyTimezoneUnset,
)
from backend.v2.contexts.enrollment.domain.errors import (
    CapacityExceeded,
    DuplicateSessionSeries,
    EnrollmentNotFound,
    EnrollmentNotTransferable,
    EnrollmentNotWithdrawable,
    PayFirstUnavailable,
    SeatCounterDrift,
    SessionNotEnrollable,
    SessionNotFound,
    StudentAlreadyOnRoster,
    StudentPaymentPending,
)
from backend.v2.contexts.enrollment.domain.events import (
    EnrollmentCancelled,
    EnrollmentCancelledPayload,
    EnrollmentLifecycleEvent,
)
from backend.v2.contexts.enrollment.domain.models import (
    LIVE,
    SEAT_HOLDING,
    SEATLESS,
    Enrollment,
    Session,
    Student,
    canonical_status,
)
from backend.v2.contexts.enrollment.domain.models_extra import WaitlistEntry
from backend.v2.contexts.enrollment.domain.pending_seat import PendingSeat
from backend.v2.shared.audit import AuditTrail, record_best_effort
from backend.v2.shared.events import Outbox
from backend.v2.shared.http.errors import DomainError
from backend.v2.shared.ids import new_ulid
from backend.v2.shared.security.external_url import validate_external_url

log = logging.getLogger(__name__)

Clock = Callable[[], datetime]

#: Where a use case gets its tenant. A callable (the composition root passes
#: ``request_academy_id``) is resolved at execute time, so the request or job
#: tenant always wins over the academy the server booted with (P1 hardcoded #1:
#: a boot-time string stamped academy A onto academy B's cancellation events,
#: and the waitlist/level-up handlers then ran in A). A plain string is still
#: accepted for tests and single-tenant scripts.
AcademyIdSource = str | Callable[[], str]


def _tenant_id(source: AcademyIdSource) -> str:
    return source() if callable(source) else source


async def _record_lifecycle_event(
    enrollment_events: EnrollmentEventRepository | None,
    *,
    academy_id: str,
    event_type: str,
    student_id: str,
    effective_at: datetime,
    occurred_at: datetime,
    enrollment_id: str | None = None,
    waitlist_id: str | None = None,
    session_id: str | None = None,
    from_session_id: str | None = None,
    to_session_id: str | None = None,
    actor_id: str | None = None,
    reason: str | None = None,
    reason_code: DepartureReasonCode | None = None,
    billing_policy: str | None = None,
    billing_result: str | None = None,
    credit_id: str | None = None,
    refund_id: str | None = None,
    metadata: dict[str, str] | None = None,
) -> None:
    if enrollment_events is None:
        return
    await enrollment_events.record(
        EnrollmentLifecycleEvent(
            event_id=str(new_ulid()),
            academy_id=academy_id,
            event_type=event_type,
            enrollment_id=enrollment_id,
            waitlist_id=waitlist_id,
            session_id=session_id,
            from_session_id=from_session_id,
            to_session_id=to_session_id,
            student_id=student_id,
            actor_id=actor_id,
            reason=reason,
            reason_code=reason_code,
            effective_at=effective_at,
            occurred_at=occurred_at,
            billing_policy=billing_policy,
            billing_result=billing_result,
            credit_id=credit_id,
            refund_id=refund_id,
            metadata=metadata or {},
        )
    )


# -- Session writes ------------------------------------------------------

_DOW_MAP = {
    "Mon": 0,
    "Tue": 1,
    "Wed": 2,
    "Thu": 3,
    "Fri": 4,
    "Sat": 5,
    "Sun": 6,
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}


def _has_recurring_schedule(cmd: CreateSessionCommand) -> bool:
    return bool(cmd.days_of_week and cmd.start_time and cmd.end_time)


def _has_recurring_mapping(values: dict[str, object]) -> bool:
    return bool(values.get("days_of_week") and values.get("start_time") and values.get("end_time"))


def _normalize_series_text(value: str) -> str:
    return " ".join(value.strip().casefold().split())


def _normalize_assistant_ids(values: list[str]) -> tuple[str, ...]:
    """Trim, drop blanks, dedupe preserving order (tuple: the domain field)."""
    seen: dict[str, None] = {}
    for value in values:
        cleaned = str(value or "").strip()
        if cleaned:
            seen.setdefault(cleaned, None)
    return tuple(seen)


def _normalize_days(days_of_week: list[str]) -> list[str]:
    reverse_dow = {
        0: "Mon",
        1: "Tue",
        2: "Wed",
        3: "Thu",
        4: "Fri",
        5: "Sat",
        6: "Sun",
    }
    return [reverse_dow[_DOW_MAP[day]] for day in days_of_week if day in _DOW_MAP]


AcademyTimezoneReader = Callable[[str], Awaitable[str | None]]

_TIMEZONE_UNSET_MESSAGE = (
    "This academy has no timezone set, so session times cannot be interpreted. "
    "Set your academy's timezone in Settings -> Academy before creating sessions."
)


async def _resolve_session_timezone(
    explicit: str | None,
    *,
    academy_id: str,
    reader: AcademyTimezoneReader,
) -> str:
    """The zone a session's wall-clock times are interpreted in.

    Precedence is explicit-on-the-command -> the tenant's own
    ``academies.timezone``. There is deliberately no third rung: a hardcoded
    default is only ever right for one tenant, and being silently wrong here is
    what showed a 6:00 PM class as 1:00 PM on the parent's payment screen.
    """
    chosen = (explicit or "").strip()
    if not chosen:
        chosen = (await reader(academy_id) or "").strip()
    if not chosen:
        raise AcademyTimezoneUnset(_TIMEZONE_UNSET_MESSAGE)
    try:
        ZoneInfo(chosen)
    except (KeyError, ValueError, ZoneInfoNotFoundError) as exc:
        raise AcademyTimezoneUnset(f"'{chosen}' is not a known IANA timezone name.") from exc
    return chosen


def _duplicate_series_message(existing: Session) -> str:
    return (
        "A recurring session already exists for this coach, class, location, "
        f"day, and time: {existing.title}."
    )


def _representative_series_datetimes(
    *,
    days_of_week: list[str],
    start_time: str,
    end_time: str,
    timezone_name: str,
) -> tuple[datetime, datetime]:
    tz = ZoneInfo(timezone_name)
    target_days = [_DOW_MAP[day] for day in days_of_week if day in _DOW_MAP]
    if not target_days:
        raise ValueError("days_of_week must include a supported weekday")
    local_date = datetime.now(UTC).astimezone(tz).date()
    while local_date.weekday() not in target_days:
        local_date += timedelta(days=1)
    start = datetime.combine(local_date, time.fromisoformat(start_time), tzinfo=tz)
    end = datetime.combine(local_date, time.fromisoformat(end_time), tzinfo=tz)
    return start.astimezone(UTC), end.astimezone(UTC)


#: The per-session "communication pack" (#613). Named once so the create
#: command, the edit command and the edit update loop cannot drift apart —
#: this feature's whole failure mode is a field silently missing from one hop.
COMMUNICATION_PACK_FIELDS: tuple[str, ...] = (
    "whatsapp_group_link",
    "venue_address",
    "parking_notes",
    "what_to_bring",
    "arrival_minutes_before",
    "coach_contact_policy",
    "absence_policy",
)


class CreateSessionCommand(BaseModel):
    model_config = {"frozen": True}
    coach_id: str
    title: str
    location: str
    start_at: datetime | None = None
    end_at: datetime | None = None
    capacity: int = Field(ge=1)
    amount_cents: int | None = Field(default=None, ge=0)
    days_of_week: list[str] = Field(default_factory=list)
    start_time: str | None = None
    end_time: str | None = None
    timezone: str | None = None
    assistant_coach_ids: list[str] = Field(default_factory=list)
    whatsapp_group_link: str | None = None
    venue_address: str | None = None
    parking_notes: str | None = None
    what_to_bring: str | None = None
    arrival_minutes_before: int | None = Field(default=None, ge=0, le=120)
    coach_contact_policy: str | None = None
    absence_policy: str | None = None
    # S40: who created the class, for the audit trail. Set by the route, never the body.
    actor_id: str | None = None


class CreateSession:
    def __init__(
        self,
        *,
        sessions: SessionWriter,
        academy_id: AcademyIdSource,
        get_academy_timezone: AcademyTimezoneReader,
        audit: AuditTrail | None = None,
        staff_eligibility: AssistantEligibilityCheck | None = None,
    ) -> None:
        self._sessions = sessions
        self._academy_id = academy_id
        self._get_academy_timezone = get_academy_timezone
        self._audit = audit
        # Same membership vetting EditSession runs: a new class must not name a
        # coach or assistant who is not on this academy's staff.
        self._staff_eligibility = staff_eligibility

    async def execute(self, cmd: CreateSessionCommand) -> Session:
        assistants = _normalize_assistant_ids(cmd.assistant_coach_ids)
        if self._staff_eligibility is not None:
            await self._staff_eligibility(
                session_id="new", assistant_coach_ids=assistants, coach_id=cmd.coach_id
            )
        start_at = cmd.start_at
        end_at = cmd.end_at
        # Resolve ONCE: the duplicate check, the instant arithmetic and the
        # persisted field must all agree on the same zone.
        timezone_name = await _resolve_session_timezone(
            cmd.timezone,
            academy_id=_tenant_id(self._academy_id),
            reader=self._get_academy_timezone,
        )
        if _has_recurring_schedule(cmd):
            await self._ensure_no_duplicate_series(
                title=cmd.title,
                location=cmd.location,
                coach_id=cmd.coach_id,
                days_of_week=cmd.days_of_week,
                start_time=cmd.start_time or "00:00",
                end_time=cmd.end_time or cmd.start_time or "00:00",
                timezone=timezone_name,
            )
        if (start_at is None or end_at is None) and _has_recurring_schedule(cmd):
            start_at, end_at = _representative_series_datetimes(
                days_of_week=cmd.days_of_week,
                start_time=cmd.start_time or "00:00",
                end_time=cmd.end_time or cmd.start_time or "00:00",
                timezone_name=timezone_name,
            )
        if start_at is None or end_at is None:
            raise ValueError("start_at/end_at or recurring schedule fields are required")
        session = Session(
            session_id=str(new_ulid()),
            academy_id=_tenant_id(self._academy_id),
            coach_id=cmd.coach_id,
            title=cmd.title,
            location=cmd.location,
            start_at=start_at,
            end_at=end_at,
            capacity=cmd.capacity,
            amount_cents=cmd.amount_cents,
            status="scheduled",
            days_of_week=cmd.days_of_week,
            start_time=cmd.start_time,
            end_time=cmd.end_time,
            assistant_coach_ids=assistants,
            # Persist the EFFECTIVE zone, never None. `start_at`/`end_at` above
            # were already computed with this zone, and every downstream reader
            # (occurrence synthesis, monthly billing, payroll) re-derives
            # occurrences from `timezone` — leaving it null makes the document
            # depend on each reader's own default agreeing forever.
            timezone=timezone_name,
            **{field: getattr(cmd, field) for field in COMMUNICATION_PACK_FIELDS},
        )
        await self._sessions.create(session)
        await record_best_effort(
            self._audit,
            actor_id=cmd.actor_id,
            action="class_created",
            entity_type="session",
            entity_id=session.session_id,
            metadata={"title": session.title},
        )
        return session

    async def _ensure_no_duplicate_series(
        self,
        *,
        title: str,
        location: str,
        coach_id: str,
        days_of_week: list[str],
        start_time: str,
        end_time: str,
        timezone: str,
    ) -> None:
        existing = await self._sessions.find_duplicate_recurring_series(
            title=_normalize_series_text(title),
            location=_normalize_series_text(location),
            coach_id=coach_id,
            days_of_week=_normalize_days(days_of_week),
            start_time=start_time,
            end_time=end_time,
            timezone=timezone,
        )
        if existing is not None:
            raise DuplicateSessionSeries(
                _duplicate_series_message(existing), session_id=existing.session_id
            )


class EditSessionCommand(BaseModel):
    model_config = {"frozen": True}
    session_id: str
    coach_id: str | None = None
    title: str | None = None
    location: str | None = None
    start_at: datetime | None = None
    end_at: datetime | None = None
    capacity: int | None = Field(default=None, ge=1)
    amount_cents: int | None = Field(default=None, ge=0)
    days_of_week: list[str] | None = None
    start_time: str | None = None
    end_time: str | None = None
    timezone: str | None = None
    whatsapp_group_link: str | None = None
    venue_address: str | None = None
    parking_notes: str | None = None
    what_to_bring: str | None = None
    arrival_minutes_before: int | None = Field(default=None, ge=0, le=120)
    coach_contact_policy: str | None = None
    absence_policy: str | None = None
    # None = unchanged, [] = clear (same convention as the PATCH body).
    assistant_coach_ids: list[str] | None = None
    actor_id: str | None = None
    reason: str | None = None


#: Fields an explicit `null` is allowed to clear (see the update loop below).
_CLEARABLE_SESSION_FIELDS: frozenset[str] = frozenset({"amount_cents", *COMMUNICATION_PACK_FIELDS})


class AssistantEligibilityCheck(Protocol):
    """Raises when an id may not be listed as a session assistant (or, given
    ``coach_id``, as its primary coach).

    Implemented in composition (``admin_session_staff``), because deciding it
    means reading academy memberships — identity state this context is not
    allowed to import. Kept as one call for the whole list so the check is
    all-or-nothing: a partially-vetted list must never reach the write.
    """

    async def __call__(
        self,
        *,
        session_id: str,
        assistant_coach_ids: tuple[str, ...],
        coach_id: str | None = None,
    ) -> None: ...


class EditSession:
    def __init__(
        self,
        *,
        sessions: SessionWriter,
        get_academy_timezone: AcademyTimezoneReader,
        enrollments: EnrollmentWriter | None = None,
        assistant_eligibility: AssistantEligibilityCheck | None = None,
    ) -> None:
        self._sessions = sessions
        self._get_academy_timezone = get_academy_timezone
        # Issue #783: only read for the capacity guard below. Optional so the
        # dozens of edit paths that never touch capacity keep constructing
        # this use case with two arguments.
        self._enrollments = enrollments
        # Issue #785: `SetSessionAssistants` vets every id against the academy
        # membership before listing it; this path wrote the list straight
        # through, so `PATCH /admin/sessions/{id}` could hand the coach surface
        # to a parent or a departed coach. Injected because the check reads
        # identity, which this context may not import (lint-imports).
        self._assistant_eligibility = assistant_eligibility

    async def execute(self, cmd: EditSessionCommand) -> Session:
        current = await self._sessions.get(cmd.session_id)
        if current is None:
            raise SessionNotFound("session missing", session_id=cmd.session_id)

        update: dict[str, object | None] = {}
        for field_name in (
            "coach_id",
            "title",
            "location",
            "start_at",
            "end_at",
            "capacity",
            "amount_cents",
            "days_of_week",
            "start_time",
            "end_time",
            "timezone",
            *COMMUNICATION_PACK_FIELDS,
        ):
            value = getattr(cmd, field_name)
            # An explicit `null` has to be writable for every *optional* field
            # or an admin can set a WhatsApp link and never remove one. The
            # route builds the command with `exclude_unset=True`, so only a
            # body that actually names the field can clear it — a partial
            # PATCH still cannot blank the pack by omission.
            if value is not None or (
                field_name in _CLEARABLE_SESSION_FIELDS and field_name in cmd.model_fields_set
            ):
                update[field_name] = value

        # `model_copy(update=...)` below deliberately skips validators, so the
        # domain field_validator that guards the link on *construction* never
        # runs on an edit. Re-assert it here or the one code path an admin
        # actually uses would be the one path with no scheme check.
        if "whatsapp_group_link" in update:
            update["whatsapp_group_link"] = validate_external_url(
                update["whatsapp_group_link"],  # type: ignore[arg-type]
                field_label="WhatsApp group link",
            )
        # Same skipped-validator caveat: the domain field is a tuple, and the
        # occurrence re-sync for this list is the route's job
        # (`maintain_session_occurrences` re-stamps clean future rows).
        if cmd.assistant_coach_ids is not None:
            assistants = _normalize_assistant_ids(cmd.assistant_coach_ids)
            # Vet BEFORE anything is written, so a rejected id leaves the
            # session exactly as it was rather than half-edited (#785).
            if self._assistant_eligibility is not None:
                await self._assistant_eligibility(
                    session_id=cmd.session_id, assistant_coach_ids=assistants
                )
            update["assistant_coach_ids"] = assistants
        # A new primary coach gets the same vetting; an unchanged one is not
        # re-checked, so the editor's full-form resubmit still saves.
        new_coach = update.get("coach_id")
        if (
            self._assistant_eligibility is not None
            and new_coach is not None
            and new_coach != current.coach_id
        ):
            await self._assistant_eligibility(
                session_id=cmd.session_id, assistant_coach_ids=(), coach_id=str(new_coach)
            )

        recurring_values = {
            "days_of_week": update.get("days_of_week", current.days_of_week),
            "start_time": update.get("start_time", current.start_time),
            "end_time": update.get("end_time", current.end_time),
            "timezone": update.get("timezone", current.timezone),
        }
        title = str(update.get("title", current.title))
        location = str(update.get("location", current.location))
        coach_id = str(update.get("coach_id", current.coach_id))
        if _has_recurring_mapping(recurring_values) and {
            "days_of_week",
            "start_time",
            "end_time",
            "timezone",
            "title",
            "location",
            "coach_id",
        }.intersection(update):
            timezone_name = await _resolve_session_timezone(
                recurring_values["timezone"],  # type: ignore[arg-type]
                academy_id=current.academy_id,
                reader=self._get_academy_timezone,
            )
            existing = await self._sessions.find_duplicate_recurring_series(
                title=_normalize_series_text(title),
                location=_normalize_series_text(location),
                coach_id=coach_id,
                days_of_week=_normalize_days(list(recurring_values["days_of_week"] or [])),
                start_time=str(recurring_values["start_time"] or "00:00"),
                end_time=str(
                    recurring_values["end_time"] or recurring_values["start_time"] or "00:00"
                ),
                timezone=timezone_name,
                exclude_session_id=current.session_id,
            )
            if existing is not None:
                raise DuplicateSessionSeries(
                    _duplicate_series_message(existing), session_id=existing.session_id
                )
            start_at, end_at = _representative_series_datetimes(
                days_of_week=list(recurring_values["days_of_week"] or []),
                start_time=str(recurring_values["start_time"] or "00:00"),
                end_time=str(
                    recurring_values["end_time"] or recurring_values["start_time"] or "00:00"
                ),
                timezone_name=timezone_name,
            )
            update["start_at"] = start_at
            update["end_at"] = end_at
            # Write the resolved zone back too. Recomputing instants with a
            # resolved zone while leaving the field null is the split that let
            # a legacy row keep lying to every downstream reader.
            update["timezone"] = timezone_name

        await self._guard_capacity(current, update)

        updated = current.model_copy(update=update)
        await self._sessions.update(updated)
        return updated

    async def _guard_capacity(self, current: Session, update: dict[str, object | None]) -> None:
        """Refuse an edit that would put the class over its own new limit.

        Issue #783: ``capacity`` went straight from the command into the
        update with only a ``ge=1`` bound, so an admin could save a class of
        seven at capacity 5. Nothing downstream reports that — every later
        ``try_reserve_seat`` simply refuses, and the class reads as full
        while the roster says otherwise (the SeatCounterDrift message).

        The comparison is against the ROSTER (``SEAT_HOLDING`` rows), not
        ``sessions.reserved_seats``: the counter is the thing that drifts,
        the roster is the thing families actually show up for. Equality is
        allowed — closing a class to new joiners without evicting anyone is
        a legitimate admin action.
        """
        new_capacity = update.get("capacity")
        if new_capacity is None or self._enrollments is None:
            return
        taken = await self._enrollments.count_active_for_session(current.session_id)
        if int(new_capacity) >= taken:  # type: ignore[call-overload]
            return
        raise CapacityExceeded(
            f"This class already has {taken} enrolled students, so its capacity "
            f"cannot be lowered to {new_capacity}. Remove students first.",
            session_id=current.session_id,
            capacity=int(new_capacity),  # type: ignore[call-overload]
            active_enrollments=taken,
        )


class CancelSessionCommand(BaseModel):
    model_config = {"frozen": True}
    session_id: str


class CancelSession:
    """Cancels a session + emits EnrollmentCancelled for each active or
    paused enrollment.

    The waitlist-promotion handler reacts per cancellation. For session-wide
    cancellation we keep this simple — admin gets a confirmation modal in
    the UI before triggering this.

    Issue #651: paused rows are cancelled too. They already released their
    seat when they paused, so no ``release_seat`` for them — but their open
    billing deferrals are closed and any pending scheduled resume is
    cancelled, otherwise the resume would later reserve a seat in a class
    that no longer runs.
    """

    #: Rows a cancelled class must sweep up (issue #651): every row that has
    #: not already ended. Issue #642 — one definition of "not ended" (domain
    #: ``LIVE``), named here for what this use case does with it.
    _CANCELLABLE_STATUSES = LIVE

    def __init__(
        self,
        *,
        sessions: SessionWriter,
        enrollments_query: EnrollmentQuery,
        enrollments_writer: EnrollmentWriter,
        outbox: Outbox,
        academy_id: AcademyIdSource,
        enrollment_events: EnrollmentEventRepository | None = None,
        roster_notifier: RosterChangeNotifier | None = None,
        billing_sync: EnrollmentBillingSync | None = None,
        billing_deferrals: BillingDeferralRepository | None = None,
        scheduled_actions: ScheduledEnrollmentActionRepository | None = None,
        occurrence_roster: OccurrenceRosterCleanup | None = None,
        clock: Clock = lambda: datetime.now(UTC),
    ) -> None:
        self._sessions = sessions
        self._enrollments_q = enrollments_query
        self._enrollments_w = enrollments_writer
        self._outbox = outbox
        self._academy_id = academy_id
        self._enrollment_events = enrollment_events
        self._roster_notifier = roster_notifier
        self._billing_sync = billing_sync
        self._billing_deferrals = billing_deferrals
        self._scheduled_actions = scheduled_actions
        self._occurrence_roster = occurrence_roster
        self._now = clock

    async def execute(self, cmd: CancelSessionCommand) -> Session | None:
        """Cancel the session and return the post-cancel aggregate.

        The interface layer feeds the returned session back into
        ``maintain_session_occurrences`` (exactly as create/edit do) so the
        already-materialised ``session_occurrences`` rows follow the parent
        into "cancelled" (#467). Returning the aggregate keeps the occurrence
        write in the composition layer that owns that collection instead of
        adding a second occurrence writer here.
        """
        rows = await self._enrollments_q.for_session_in_statuses(
            cmd.session_id, sorted(self._CANCELLABLE_STATUSES)
        )
        await self._sessions.update_status(cmd.session_id, "cancelled")
        now = self._now()
        for e in rows:
            was_seat_holding = e.status in SEAT_HOLDING
            # Issue #699: renamed from "cancelled" — see domain/models.py
            # canonical_status().
            await self._enrollments_w.update_status(e.enrollment_id, "deleted")
            await _persist_lifecycle_dates(
                self._enrollments_w,
                e.enrollment_id,
                cancelled_at=now,
                cancelled_by="admin",
                cancellation_reason="session_cancelled",
            )
            # Issue #651 (widened #697): a cancelled class must release its
            # seats, leave an audit trail per student, and stop billing for
            # every family. A paused row released its seat when it paused;
            # releasing again would drive `reserved_seats` below the truth.
            if was_seat_holding:
                await self._sessions.release_seat(e.session_id)
                # Issue #675: a pending end-of-period self-cancel dies with
                # the class too; the paused branch below already does this.
                await _retire_scheduled_actions(
                    self._scheduled_actions, e.enrollment_id, reason="session_cancelled"
                )
            else:
                await self._close_paused_followups(e.enrollment_id, now=now)
            await _drop_future_occurrence_roster(
                self._occurrence_roster,
                session_id=e.session_id,
                student_id=e.student_id,
                after=now,
            )
            billing = await _sync_billing(
                self._billing_sync,
                enrollment_id=e.enrollment_id,
                transition="session_cancelled",
                effective_at=now,
                reason="session_cancelled",
                actor_id=None,
            )
            await _record_lifecycle_event(
                self._enrollment_events,
                academy_id=_tenant_id(self._academy_id),
                # Issue #699: renamed from "cancelled" — see domain/models.py
                # canonical_status().
                event_type="deleted",
                enrollment_id=e.enrollment_id,
                session_id=e.session_id,
                student_id=e.student_id,
                reason="session_cancelled",
                effective_at=now,
                occurred_at=now,
                billing_policy="current_period_payable_future_voided",
                billing_result=_billing_result(billing),
            )
            await _notify_roster_change(
                self._roster_notifier,
                change="session_cancelled",
                session_id=e.session_id,
                student_id=e.student_id,
                enrollment_id=e.enrollment_id,
            )
            await self._outbox.append(
                EnrollmentCancelled(
                    aggregate_id=e.enrollment_id,
                    academy_id=_tenant_id(self._academy_id),
                    payload=EnrollmentCancelledPayload(
                        enrollment_id=e.enrollment_id,
                        session_id=cmd.session_id,
                        student_id=e.student_id,
                        reason="session_cancelled",
                    ),
                )
            )
        # Issue #694: catches make-up/trial students, who never held an
        # enrollment on this session and so were never in `rows` above.
        await _drop_future_occurrence_roster_for_session(
            self._occurrence_roster, session_id=cmd.session_id, after=now
        )
        return await self._sessions.get(cmd.session_id)

    async def _close_paused_followups(self, enrollment_id: str, *, now: datetime) -> None:
        """A paused family's deferral and scheduled resume die with the class
        (issue #651). Best-effort: the cancel has already committed."""
        if self._billing_deferrals is not None:
            try:
                await self._billing_deferrals.close_active_for_enrollment(
                    enrollment_id,
                    closed_at=now,
                    closed_by="system",
                    reason="session_cancelled",
                )
            except Exception:
                log.exception(
                    "enrollment.paused_deferral_close_failed",
                    extra={"enrollment_id": enrollment_id},
                )
        if self._scheduled_actions is not None:
            try:
                await self._scheduled_actions.cancel_pending_for_enrollment(
                    enrollment_id, reason="session_cancelled"
                )
            except Exception:
                log.exception(
                    "enrollment.scheduled_resume_cancel_failed",
                    extra={"enrollment_id": enrollment_id},
                )


# -- Roster + enrollment writes -----------------------------------------


class EditRosterAddCommand(BaseModel):
    model_config = {"frozen": True}
    session_id: str
    student_id: str
    parent_id: str
    full_name: str
    actor_id: str | None = None
    reason: str | None = None
    #: D-10 "Start at level"; None places a new child on the first level.
    start_level_id: str | None = None
    #: Pay-first (2026-12-08). ``direct`` seats the child now with no invoice
    #: (comp seats, copy-session, the coach delegate). ``payment_link`` and
    #: ``record_payment`` hold the seat behind a first-month invoice through
    #: :meth:`EditRosterAdd.execute_pay_first`.
    billing_mode: Literal["direct", "payment_link", "record_payment"] = "direct"


class RosterAddOutcome(BaseModel):
    """A pay-first roster add: the hold, plus the row once it is active."""

    model_config = {"frozen": True}

    #: None when the add resumed a paused row instead of holding a seat.
    hold: PendingSeat | None
    enrollment_id: str | None = None


class EditRosterAdd:
    """Admin manually adds a student to a session, bypassing checkout.

    Useful for academy comp seats / scholarships. Reserves a seat atomically
    via the same try_reserve_seat path used by ConfirmEnrollment.

    Issue #610 — the reserve is all-or-nothing. `try_reserve_seat` increments
    a shared counter *before* the writes that follow it, so the writes up to
    and including `enrollments.create` run inside a compensating block: a
    failure there releases the seat before the error propagates. Everything
    after that row exists (the lifecycle event, the emails) is best-effort and
    must never release the seat — a released seat under a live enrollment is
    the same drift in the opposite direction, and it lets the session admit
    one student past capacity. Without the compensation, a failed add
    permanently
    inflated `reserved_seats`, and because `release_seat` floors at zero the
    drift is one-way and never self-heals — the reported symptom was a session
    whose roster stayed frozen while its seat count climbed until it looked
    full.
    """

    #: Statuses that mean "this student is already on this roster" (widened
    #: #697 for `held`). A cancelled row must not block a re-add — which is
    #: exactly domain ``LIVE`` (issue #642).
    _BLOCKING_STATUSES = LIVE

    #: Mirrors the `$in` predicate in `MongoSessionWriter.try_reserve_seat`.
    _ENROLLABLE_STATUSES = frozenset({"scheduled", "active", "open"})

    def __init__(
        self,
        *,
        sessions: SessionWriter,
        enrollments: EnrollmentWriter,
        students: StudentWriter,
        academy_id: str | Callable[[], str],
        enrollment_events: EnrollmentEventRepository | None = None,
        welcome_notifier: EnrollmentWelcomeNotifier | None = None,
        roster_notifier: RosterChangeNotifier | None = None,
        resume: ResumeEnrollment | None = None,
        seat_broker: SeatBroker | None = None,
        clock: Clock = lambda: datetime.now(UTC),
    ) -> None:
        self._sessions = sessions
        self._enrollments = enrollments
        self._students = students
        # A callable is resolved at execute time so the request tenant wins
        # over the boot-time value (the #532-class trap); a plain string is
        # still accepted for the non-HTTP callers and the test fakes.
        self._academy_id = academy_id
        self._enrollment_events = enrollment_events
        self._welcome_notifier = welcome_notifier
        self._roster_notifier = roster_notifier
        self._resume = resume
        # Departures design contract §3.1: demand for a seat is detected in
        # exactly one place, and every caller that needs one routes through
        # SeatBroker.acquire so a full class with a held seat reclaims the
        # longest-held hold instead of refusing. Optional (defaults to a
        # direct `sessions.try_reserve_seat` call) so existing callers/tests
        # that construct this use case without a broker keep working
        # unchanged; production wiring sets this via `set_seat_broker`
        # (composition/admin.py is at its line-budget cap, and SeatBroker is
        # composed later in main.py — see composition/enrollment_holds.py).
        self._seat_broker = seat_broker
        self._placement: EnrollmentLevelPlacement | None = None
        self._pay_first: HoldSeatForPayment | None = None
        self._pending_holds: PendingSeatRepository | None = None
        self._now = clock

    def set_seat_broker(self, seat_broker: SeatBroker) -> None:
        self._seat_broker = seat_broker

    def set_level_placement(self, placement: EnrollmentLevelPlacement) -> None:
        self._placement = placement

    def set_pay_first(self, *, hold: HoldSeatForPayment, holds: PendingSeatRepository) -> None:
        self._pay_first = hold
        self._pending_holds = holds

    def _resolve_academy_id(self) -> str:
        return self._academy_id() if callable(self._academy_id) else self._academy_id

    async def execute_pay_first(self, cmd: EditRosterAddCommand) -> RosterAddOutcome:
        """Hold a seat until the family pays the first month (2026-12-08).

        Same duplicate guard and seat reservation as :meth:`execute`, but no
        enrollment row: the seat waits behind a prorated first-month invoice
        and becomes ``active`` when it is paid (``ProcessPendingSeats``). A
        paused row still resumes: that child already pays.
        """
        if self._pay_first is None or self._pending_holds is None:
            raise RuntimeError("pay-first roster add is not wired")
        academy_id = self._resolve_academy_id()
        existing = await self._enrollments.find_for_session_student(cmd.session_id, cmd.student_id)
        if existing is not None and existing.status in self._BLOCKING_STATUSES:
            # Paused/held/active: the plain path owns these. A paused row
            # resumes (that child is already billed); anything else raises.
            resumed = await self.execute(cmd)
            return RosterAddOutcome(hold=None, enrollment_id=resumed.enrollment_id)
        if await self._pending_holds.find_pending_for_session_student(
            cmd.session_id, cmd.student_id
        ):
            raise StudentPaymentPending(
                f"{cmd.full_name} already has a payment link out for this class. "
                "Resend or cancel it from the roster.",
                session_id=cmd.session_id,
                student_id=cmd.student_id,
            )
        session = await self._sessions.get(cmd.session_id)
        if session is None:
            raise SessionNotFound("session not found", session_id=cmd.session_id)
        if is_unpriced(session.amount_cents):
            raise PayFirstUnavailable(
                "This class has no price set, so there is nothing to bill. Set the "
                "class price first, or add the student as a free seat.",
                session_id=cmd.session_id,
            )

        # A plain reserve, never the SeatBroker: an unpaid hold that may
        # expire must not reclaim (drop and email) a held family's seat.
        acquisition: SeatAcquisition | None = None
        reserved = await self._sessions.try_reserve_seat(cmd.session_id)
        if not reserved:
            await self._raise_reserve_failure(cmd)
        try:
            await self._students.ensure_exists(
                Student(
                    student_id=cmd.student_id,
                    academy_id=academy_id,
                    parent_id=cmd.parent_id,
                    full_name=cmd.full_name,
                )
            )
            result = await self._pay_first.execute(
                HoldSeatCommand(
                    session_id=cmd.session_id,
                    student_id=cmd.student_id,
                    parent_id=cmd.parent_id,
                    student_name=cmd.full_name,
                    source="roster_add",
                    actor_id=cmd.actor_id,
                    send_invoice=cmd.billing_mode == "payment_link",
                )
            )
        except DuplicateKeyError as exc:
            # The one-open-hold-per-child index: a concurrent add won.
            await self._release_quietly(cmd.session_id, acquisition)
            raise StudentPaymentPending(
                f"{cmd.full_name} already has a payment link out for this class.",
                session_id=cmd.session_id,
                student_id=cmd.student_id,
            ) from exc
        except BaseException:
            await self._release_quietly(cmd.session_id, acquisition)
            raise
        await self._place_on_level(cmd)
        return RosterAddOutcome(hold=result.hold, enrollment_id=result.activated_enrollment_id)

    async def execute(self, cmd: EditRosterAddCommand) -> Enrollment:
        academy_id = self._resolve_academy_id()

        # Pre-check BEFORE reserving, so the common duplicate case costs no
        # seat and gets a message naming the student. This is a TOCTOU read,
        # not a lock — there is no unique (session, student) index — so the
        # DuplicateKeyError arm below stays as the correctness backstop.
        existing = await self._enrollments.find_for_session_student(cmd.session_id, cmd.student_id)
        if existing is not None and existing.status == "paused" and self._resume is not None:
            # A paused row is the same enrollment, not a duplicate: re-adding
            # the student means "resume". Delegating keeps one code path for
            # seat reservation, waitlist cleanup, the lifecycle event, the
            # billing deferral and autopay — the add must never create a
            # second row next to a paused one, and it must never dead-end the
            # admin on a row they cannot see (paused rows used to be hidden
            # from the roster read while still blocking this add).
            await self._resume.execute(
                existing.enrollment_id,
                actor_id=cmd.actor_id,
                reason=cmd.reason or "re-added to roster",
            )
            return existing.model_copy(update={"status": "active"})
        if existing is not None and existing.status in self._BLOCKING_STATUSES:
            if existing.status == "paused":
                hint = "Use Resume on the roster instead."
            elif existing.status == "held":
                hint = "Use Return on the roster instead."
            else:
                hint = "Remove the existing enrollment first."
            raise StudentAlreadyOnRoster(
                f"{cmd.full_name} is already on this roster ({existing.status}). {hint}",
                session_id=cmd.session_id,
                student_id=cmd.student_id,
                enrollment_id=existing.enrollment_id,
                status=existing.status,
            )
        # A held seat already counts; seating again would take a second seat,
        # and paying the link later would keep money for a cancelled hold.
        if (
            self._pending_holds is not None
            and await self._pending_holds.find_pending_for_session_student(
                cmd.session_id, cmd.student_id
            )
        ):
            raise StudentPaymentPending(
                f"{cmd.full_name} already has a payment link out for this class. "
                "Wait for it to be paid or to expire.",
                session_id=cmd.session_id,
                student_id=cmd.student_id,
            )

        acquisition: SeatAcquisition | None = None
        if self._seat_broker is not None:
            acquisition = await self._seat_broker.acquire(
                cmd.session_id, requested_by=f"roster_add:{cmd.student_id}"
            )
            reserved = acquisition.granted
        else:
            reserved = await self._sessions.try_reserve_seat(cmd.session_id)
        if not reserved:
            await self._raise_reserve_failure(cmd)

        try:
            # Insert-only: this use case owns no fields on a student that
            # already exists, and a full-model write here nulled their
            # profile and login link (#610).
            await self._students.ensure_exists(
                Student(
                    student_id=cmd.student_id,
                    academy_id=academy_id,
                    parent_id=cmd.parent_id,
                    full_name=cmd.full_name,
                )
            )
            # First-month billing: ``created_at`` prorates the first month
            # and lets the scheduler's daily sweep invoice a row added after
            # billing_day (the next morning, so a comp seat can be marked Not
            # billed first). Not ``enrolled_at``: that hides the student from
            # a class that already ended today, which a walk-in needs.
            enrollment = Enrollment(
                enrollment_id=str(new_ulid()),
                academy_id=academy_id,
                session_id=cmd.session_id,
                student_id=cmd.student_id,
                status="active",
                created_at=self._now(),
            )
            await self._enrollments.create(enrollment)
        except DuplicateKeyError as exc:
            await self._release_quietly(cmd.session_id, acquisition)
            # #836: the pre-check passed, so an E11000 here means an index the
            # application rules do not expect (#835 was a prod-only one). Name
            # it, or the 409 below is all anyone ever sees.
            log.warning(
                "enrollment.roster_add_duplicate_key",
                extra={
                    "session_id": cmd.session_id,
                    "student_id": cmd.student_id,
                    "key_pattern": (exc.details or {}).get("keyPattern"),
                    "mongo_error": str(exc),
                },
            )
            raise StudentAlreadyOnRoster(
                f"Could not add {cmd.full_name} — a conflicting record already "
                f"exists for this student. If they are already on the roster, "
                f"remove that enrollment first; otherwise quote student "
                f"{cmd.student_id} to support.",
                session_id=cmd.session_id,
                student_id=cmd.student_id,
            ) from exc
        except BaseException:
            await self._release_quietly(cmd.session_id, acquisition)
            raise
        await self._record_created_event(cmd, enrollment, academy_id=academy_id)
        await self._place_on_level(cmd)
        await self._notify_welcome(cmd)
        await _notify_roster_change(
            self._roster_notifier,
            change="added",
            session_id=cmd.session_id,
            student_id=cmd.student_id,
            student_name=cmd.full_name,
            enrollment_id=enrollment.enrollment_id,
            actor_id=cmd.actor_id,
            parent_user_id=cmd.parent_id,
        )
        return enrollment

    async def _record_created_event(
        self,
        cmd: EditRosterAddCommand,
        enrollment: Enrollment,
        *,
        academy_id: str,
    ) -> None:
        """Best-effort lifecycle event, outside the compensating block.

        `enrollments.create` is the point of no return: once the row exists,
        releasing the seat would leave capacity-10 sessions with 10 active
        rows and `reserved_seats == 9`, and nothing reconciles that — the next
        add or parent checkout then admits an eleventh student. The audit
        event is a second write that can fail on its own, so it must not be
        able to trigger the compensation. It is logged and swallowed for the
        same reason the welcome email is: the add really did succeed, and a
        reported failure would send the admin into a retry that the duplicate
        guard rejects.
        """
        now = self._now()
        try:
            await _record_lifecycle_event(
                self._enrollment_events,
                academy_id=academy_id,
                event_type="created",
                enrollment_id=enrollment.enrollment_id,
                session_id=cmd.session_id,
                student_id=cmd.student_id,
                actor_id=cmd.actor_id,
                reason=cmd.reason,
                effective_at=now,
                occurred_at=now,
            )
        except Exception:
            log.exception(
                "enrollment.roster_add_lifecycle_event_failed",
                extra={
                    "session_id": cmd.session_id,
                    "student_id": cmd.student_id,
                    "enrollment_id": enrollment.enrollment_id,
                },
            )

    async def _place_on_level(self, cmd: EditRosterAddCommand) -> None:
        """D-10: the child starts on a level. Best-effort, like the email."""
        if self._placement is None:
            return
        try:
            await self._placement.place_new_enrollee(
                cmd.student_id, level_id=cmd.start_level_id, actor_id=cmd.actor_id
            )
        except Exception:
            log.exception(
                "enrollment.roster_add_placement_failed",
                extra={"session_id": cmd.session_id, "student_id": cmd.student_id},
            )

    async def _notify_welcome(self, cmd: EditRosterAddCommand) -> None:
        """Best-effort welcome email (#613).

        Deliberately *after* the compensating block and deliberately
        swallowing: the seat is reserved and the roster row exists, so an
        exception here would leave the admin looking at a failure for an add
        that succeeded — and the retry would then trip the duplicate guard.
        A missed email is recoverable by re-sending; a phantom failure is not.
        """
        if self._welcome_notifier is None:
            return
        try:
            await self._welcome_notifier.send_welcome(
                session_id=cmd.session_id,
                student_name=cmd.full_name,
                parent_user_id=cmd.parent_id,
            )
        except Exception:
            log.exception(
                "enrollment.roster_add_welcome_email_failed",
                extra={"session_id": cmd.session_id, "student_id": cmd.student_id},
            )

    async def _release_quietly(
        self, session_id: str, acquisition: SeatAcquisition | None = None
    ) -> None:
        """Give the seat back without ever masking the error being handled.

        `release_seat` is idempotent at zero (its Mongo predicate refuses to
        decrement below zero), so calling it on every failure path is safe.

        When the seat came from ``SeatBroker.acquire`` (``acquisition`` is
        not ``None``), compensation MUST go through ``SeatBroker.release`` —
        not a bare ``sessions.release_seat`` — because a reclaim-granted
        acquisition already dropped and emailed a different family, and only
        the broker knows to record that as a ``hold_reclaim_orphaned`` audit
        event rather than pretending nothing happened.
        """
        try:
            if self._seat_broker is not None and acquisition is not None:
                await self._seat_broker.release(acquisition)
            else:
                await self._sessions.release_seat(session_id)
        except Exception:  # pragma: no cover - defensive
            log.exception(
                "enrollment.roster_add_seat_release_failed",
                extra={"session_id": session_id},
            )

    async def _raise_reserve_failure(self, cmd: EditRosterAddCommand) -> NoReturn:
        """Turn a bare `matched_count == 0` into the error that actually fits.

        The atomic reserve returns False for four different reasons and the
        old code called all of them "session full". Never returns.
        """
        session = await self._sessions.get(cmd.session_id)
        if session is None:
            raise SessionNotFound("session not found", session_id=cmd.session_id)
        if session.status not in self._ENROLLABLE_STATUSES:
            raise SessionNotEnrollable(
                f"This session is {session.status} and cannot take new enrollments.",
                session_id=cmd.session_id,
                status=session.status,
            )
        active_count = await self._enrollments.count_active_for_session(cmd.session_id)
        if active_count >= session.capacity:
            raise CapacityExceeded(
                f"This session is full — {active_count} of {session.capacity} seats are taken.",
                session_id=cmd.session_id,
                capacity=session.capacity,
                active_enrollments=active_count,
            )
        # Reserve refused while the roster is under capacity. Report it with
        # the numbers; do NOT reconcile (see SeatCounterDrift).
        raise SeatCounterDrift(
            f"This session's seat count is out of step with its roster "
            f"({active_count} of {session.capacity} seats enrolled, but the "
            f"seat counter reports it full). It may clear on its own if a "
            f"checkout is in progress; otherwise ask support to reconcile "
            f"session {cmd.session_id}.",
            session_id=cmd.session_id,
            capacity=session.capacity,
            active_enrollments=active_count,
        )


async def _sync_billing(
    billing_sync: EnrollmentBillingSync | None,
    *,
    enrollment_id: str,
    transition: str,
    effective_at: datetime,
    reason: str | None,
    actor_id: str | None,
) -> dict[str, object]:
    """Tell billing attendance stopped/resumed (issue #651). Never raises.

    The enrollment write has already committed when this runs; a billing
    failure must not report the cancel/pause as failed. It IS logged at
    error level, and the lifecycle event carries ``billing_result`` so an
    admin can see that billing did not follow.
    """
    if billing_sync is None:
        log.error(
            "enrollment_billing_sync_unwired: %s for enrollment_id=%s reached billing "
            "nowhere — future invoices stay open and autopay keeps charging",
            transition,
            enrollment_id,
        )
        return {"billing_result": "billing_sync_unwired"}
    try:
        return await billing_sync.apply(
            enrollment_id=enrollment_id,
            transition=transition,
            effective_at=effective_at,
            reason=reason or "",
            actor_id=actor_id,
        )
    except Exception:
        log.exception(
            "enrollment_billing_sync_failed",
            extra={"enrollment_id": enrollment_id, "transition": transition},
        )
        return {"billing_result": "billing_sync_failed"}


async def _sync_move_billing(
    billing_sync: EnrollmentMoveBillingSync | None,
    *,
    enrollment_id: str,
    from_session_id: str,
    to_session_id: str,
    effective_at: datetime,
    reason: str | None,
    actor_id: str | None,
    effective_date: date | None = None,
    move_seq: int = 0,
) -> dict[str, object]:
    """Tell billing the enrollment moved sessions (issue #669). Never raises.

    Mirrors ``_sync_billing``: the enrollment already points at the new
    session, so a billing failure is logged and reported on the lifecycle
    event rather than failing the move.
    """
    if billing_sync is None:
        log.error(
            "enrollment_billing_sync_unwired: move for enrollment_id=%s reached billing "
            "nowhere — the current period keeps the old session's price",
            enrollment_id,
        )
        return {"billing_policy": "move_proration", "billing_result": "billing_sync_unwired"}
    try:
        return await billing_sync.apply_move(
            enrollment_id=enrollment_id,
            from_session_id=from_session_id,
            to_session_id=to_session_id,
            effective_at=effective_at,
            reason=reason or "",
            actor_id=actor_id,
            effective_date=effective_date,
            move_seq=move_seq,
        )
    except Exception:
        log.exception(
            "enrollment_move_billing_sync_failed",
            extra={
                "enrollment_id": enrollment_id,
                "from_session_id": from_session_id,
                "to_session_id": to_session_id,
            },
        )
        return {"billing_policy": "move_proration", "billing_result": "billing_sync_failed"}


async def _persist_lifecycle_dates(
    enrollments: EnrollmentWriter, enrollment_id: str, **fields: datetime | str | None
) -> None:
    """Stamp cancelled_at / withdrawal_date — and, issue #674, cancelled_by /
    cancellation_reason — on the enrollment when the writer supports it (the
    Mongo writer does; test fakes may not)."""
    setter = getattr(enrollments, "set_lifecycle_dates", None)
    if setter is None:
        return
    await setter(enrollment_id, **fields)


def _billing_result(sync: dict[str, object]) -> str | None:
    value = sync.get("billing_result")
    return str(value) if value is not None else None


class CancelEnrollmentCommand(BaseModel):
    model_config = {"frozen": True}
    enrollment_id: str
    event_type: Literal["cancelled", "removed"] = "cancelled"
    reason: str = Field(default="admin_cancel", min_length=1)
    effective_at: datetime | None = None
    actor_id: str | None = None


class CancelEnrollment:
    def __init__(
        self,
        *,
        enrollments: EnrollmentWriter,
        sessions: SessionWriter,
        outbox: Outbox,
        academy_id: AcademyIdSource,
        enrollment_events: EnrollmentEventRepository | None = None,
        roster_notifier: RosterChangeNotifier | None = None,
        billing_sync: EnrollmentBillingSync | None = None,
        occurrence_roster: OccurrenceRosterCleanup | None = None,
        scheduled_actions: ScheduledEnrollmentActionRepository | None = None,
        clock: Clock = lambda: datetime.now(UTC),
    ) -> None:
        self._enrollments = enrollments
        self._sessions = sessions
        self._outbox = outbox
        self._academy_id = academy_id
        self._enrollment_events = enrollment_events
        self._roster_notifier = roster_notifier
        self._billing_sync = billing_sync
        self._occurrence_roster = occurrence_roster
        self._scheduled_actions = scheduled_actions
        self._now = clock

    #: Statuses that no longer hold a seat (issue #651, widened #697): a
    #: paused/cancelled/withdrawn row already released its seat, so a later
    #: cancel must not release it again and drive `reserved_seats` under the
    #: real roster count. Kept for documentation/back-compat only — the
    #: release decision below is NOT `not in _SEATLESS_STATUSES`. `SEATLESS`
    #: and `SEAT_HOLDING` are deliberately not full complements of each
    #: other: `reclaim_pending` (a transient in-flight reclaim claim) is in
    #: NEITHER set. `not in SEATLESS` therefore treated a `reclaim_pending`
    #: row as seat-holding-and-releasable, so cancelling one released a seat
    #: that was mid-handover to the incoming child (defect #6). `in
    #: SEAT_HOLDING` is the only exhaustive partition of every
    #: `EnrollmentStatus` member into "release" / "do not release".
    _SEATLESS_STATUSES = SEATLESS

    async def execute(self, cmd: CancelEnrollmentCommand) -> None:
        e = await self._enrollments.get(cmd.enrollment_id)
        if e is None:
            raise EnrollmentNotFound("enrollment missing", enrollment_id=cmd.enrollment_id)
        if canonical_status(e.status) == "deleted":
            return
        # Issue #699: renamed from "cancelled" — see domain/models.py
        # canonical_status().
        await self._enrollments.update_status(e.enrollment_id, "deleted")
        now = self._now()
        effective_at = cmd.effective_at or now
        # Issue #674: the past-enrollment row reads actor + reason off the
        # enrollment doc, so stamp them here rather than only on the event.
        await _persist_lifecycle_dates(
            self._enrollments,
            e.enrollment_id,
            cancelled_at=effective_at,
            cancelled_by="admin",
            cancellation_reason=cmd.reason,
        )
        await _retire_scheduled_actions(
            self._scheduled_actions, e.enrollment_id, reason=f"enrollment_{cmd.event_type}"
        )
        # Issue #651: billing must follow the cancel (void future invoices,
        # disable autopay) BEFORE the lifecycle event records the outcome.
        billing = await _sync_billing(
            self._billing_sync,
            enrollment_id=e.enrollment_id,
            transition="session_cancelled" if cmd.reason == "session_cancelled" else "cancelled",
            effective_at=effective_at,
            reason=cmd.reason,
            actor_id=cmd.actor_id,
        )
        await _record_lifecycle_event(
            self._enrollment_events,
            academy_id=_tenant_id(self._academy_id),
            event_type=cmd.event_type,
            enrollment_id=e.enrollment_id,
            session_id=e.session_id,
            student_id=e.student_id,
            actor_id=cmd.actor_id,
            reason=cmd.reason,
            effective_at=effective_at,
            occurred_at=now,
            billing_policy="current_period_payable_future_voided",
            billing_result=_billing_result(billing),
        )
        if e.status in SEAT_HOLDING:
            await self._sessions.release_seat(e.session_id)
        await _drop_future_occurrence_roster(
            self._occurrence_roster,
            session_id=e.session_id,
            student_id=e.student_id,
            after=effective_at,
        )
        cancel_reason: Literal["admin_cancel", "parent_cancel", "session_cancelled"]
        if cmd.reason in {"admin_cancel", "parent_cancel", "session_cancelled"}:
            cancel_reason = cmd.reason  # type: ignore[assignment]
        else:
            cancel_reason = "admin_cancel"
        await self._outbox.append(
            EnrollmentCancelled(
                aggregate_id=e.enrollment_id,
                academy_id=_tenant_id(self._academy_id),
                payload=EnrollmentCancelledPayload(
                    enrollment_id=e.enrollment_id,
                    session_id=e.session_id,
                    student_id=e.student_id,
                    reason=cancel_reason,
                ),
            )
        )
        await _notify_roster_change(
            self._roster_notifier,
            change="cancelled",
            session_id=e.session_id,
            student_id=e.student_id,
            enrollment_id=e.enrollment_id,
            actor_id=cmd.actor_id,
        )


class TransferEnrollmentCommand(BaseModel):
    model_config = {"frozen": True}
    enrollment_id: str
    target_session_id: str
    effective_at: datetime | None = None
    #: The admin-chosen effective DATE, passed straight through to billing so
    #: the "classes still to come" boundary is local midnight rather than
    #: midnight UTC (which is the previous evening locally — issue #669 review).
    effective_date: date | None = None
    actor_id: str | None = None
    reason: str | None = None


class TransferEnrollment:
    """Move an active or paused enrollment to another session.

    The target seat is reserved first; only after the enrollment points at the
    new session do we release the old session seat.
    """

    def __init__(
        self,
        *,
        enrollments: EnrollmentWriter,
        sessions: SessionWriter,
        enrollment_events: EnrollmentEventRepository | None = None,
        billing_sync: EnrollmentMoveBillingSync | None = None,
        roster_notifier: RosterChangeNotifier | None = None,
        seat_broker: SeatBroker | None = None,
        clock: Clock = lambda: datetime.now(UTC),
    ) -> None:
        self._enrollments = enrollments
        self._sessions = sessions
        self._enrollment_events = enrollment_events
        self._billing_sync = billing_sync
        self._roster_notifier = roster_notifier
        # See EditRosterAdd's constructor comment — optional so existing
        # callers/tests keep working unwired; production wiring injects this
        # via `set_seat_broker` from main.py.
        self._seat_broker = seat_broker
        self._now = clock

    def set_seat_broker(self, seat_broker: SeatBroker) -> None:
        self._seat_broker = seat_broker

    #: Rows that may be transferred (issue #669, widened #697 for `held`).
    #: NOT all of these still hold a seat — `paused` does not (it released
    #: its seat when it paused). The source `release_seat` below is
    #: conditioned on `SEAT_HOLDING`, not on this set, which is exactly the
    #: fix for the §0.1 latent bug: the old code's comment claimed "only
    #: these rows still hold a seat" while unconditionally releasing for
    #: every transferable status, silently over-releasing a paused row's
    #: (already-gone) seat and letting the source session admit one student
    #: past capacity.
    _TRANSFERABLE_STATUSES = LIVE

    async def execute(self, cmd: TransferEnrollmentCommand) -> Enrollment:
        enrollment = await self._enrollments.get(cmd.enrollment_id)
        if enrollment is None:
            raise EnrollmentNotFound("enrollment missing", enrollment_id=cmd.enrollment_id)
        if enrollment.status not in self._TRANSFERABLE_STATUSES:
            # A cancelled/withdrawn row would otherwise consume a target seat,
            # double-release the old one and get billed a move proration.
            raise EnrollmentNotTransferable(
                "only an active or paused enrollment can be transferred",
                enrollment_id=cmd.enrollment_id,
                status=enrollment.status,
            )
        move_seq = await self._prior_move_count(cmd.enrollment_id)
        if enrollment.session_id == cmd.target_session_id:
            # Not a move — but if the LAST move's billing sync failed this is
            # the only way an admin has to re-drive it, so retry it here rather
            # than dead-ending (issue #669 review).
            await self._retry_failed_move_billing(enrollment, cmd)
            return enrollment
        acquisition: SeatAcquisition | None = None
        if self._seat_broker is not None:
            acquisition = await self._seat_broker.acquire(
                cmd.target_session_id, requested_by=f"transfer:{cmd.enrollment_id}"
            )
            reserved = acquisition.granted
        else:
            reserved = await self._sessions.try_reserve_seat(cmd.target_session_id)
        if not reserved:
            from backend.v2.contexts.enrollment.domain.errors import CapacityExceeded

            raise CapacityExceeded("target session full", session_id=cmd.target_session_id)
        # Contract §3.8: a failure here (before the row actually points at the
        # target session) must compensate through SeatBroker.release, not a
        # bare release_seat — a reclaim-granted acquisition already dropped
        # and emailed a different family for this seat, and only the broker
        # records that as a `hold_reclaim_orphaned` audit event instead of
        # silently pretending the target seat was never touched.
        try:
            await self._enrollments.update_session(
                enrollment.enrollment_id,
                cmd.target_session_id,
                expected_session_id=enrollment.session_id,
            )
        except BaseException:
            await self._release_quietly(cmd.target_session_id, acquisition)
            raise
        now = self._now()
        effective_at = cmd.effective_at or now
        # Issue #669: the session changed in place, so the current period's
        # invoice must follow the new price. Never raises; the audit event
        # carries whatever billing reported (or why it could not run).
        billing_decision = await _sync_move_billing(
            self._billing_sync,
            enrollment_id=enrollment.enrollment_id,
            from_session_id=enrollment.session_id,
            to_session_id=cmd.target_session_id,
            effective_at=effective_at,
            reason=cmd.reason,
            actor_id=cmd.actor_id,
            effective_date=cmd.effective_date,
            move_seq=move_seq,
        )
        metadata = self._move_metadata(
            billing_decision, move_seq=move_seq, effective_date=cmd.effective_date
        )
        await _record_lifecycle_event(
            self._enrollment_events,
            academy_id=enrollment.academy_id,
            event_type="moved",
            enrollment_id=enrollment.enrollment_id,
            session_id=cmd.target_session_id,
            from_session_id=enrollment.session_id,
            to_session_id=cmd.target_session_id,
            student_id=enrollment.student_id,
            actor_id=cmd.actor_id,
            reason=cmd.reason,
            effective_at=effective_at,
            occurred_at=now,
            billing_policy=str(billing_decision.get("billing_policy") or "move_proration"),
            billing_result=str(billing_decision.get("billing_result") or "unknown"),
            credit_id=metadata.get("credit_id"),
            metadata=metadata,
        )
        # §0.1 fix: only release the source seat when the pre-transfer status
        # actually held one. A `paused` row already released its seat when it
        # paused; releasing again here would silently steal a seat from a
        # different, still-active student in the SAME source session.
        if enrollment.status in SEAT_HOLDING:
            await self._sessions.release_seat(enrollment.session_id)
        await _notify_roster_change(
            self._roster_notifier,
            change="moved",
            # `session_id` is the destination — the roster the student is on
            # now — while both sides ride along so the adapter can tell the
            # coach who lost the student as well as the one who gained them.
            session_id=cmd.target_session_id,
            student_id=enrollment.student_id,
            enrollment_id=enrollment.enrollment_id,
            from_session_id=enrollment.session_id,
            to_session_id=cmd.target_session_id,
            actor_id=cmd.actor_id,
        )
        return enrollment.model_copy(update={"session_id": cmd.target_session_id})

    async def _release_quietly(self, session_id: str, acquisition: SeatAcquisition | None) -> None:
        """Give a just-acquired target seat back without masking the error.

        Mirrors ``EditRosterAdd._release_quietly`` (contract §3.8): when the
        seat came from ``SeatBroker.acquire`` (``acquisition`` is not
        ``None``), compensation MUST go through ``SeatBroker.release`` rather
        than a bare ``sessions.release_seat`` — a reclaim-granted acquisition
        already dropped and emailed a different family for this seat, and
        only the broker records that as a ``hold_reclaim_orphaned`` audit
        event rather than pretending nothing happened.
        """
        try:
            if self._seat_broker is not None and acquisition is not None:
                await self._seat_broker.release(acquisition)
            else:
                await self._sessions.release_seat(session_id)
        except Exception:  # pragma: no cover - defensive
            log.exception(
                "enrollment.transfer_seat_release_failed",
                extra={"session_id": session_id},
            )

    # -- move bookkeeping (issue #669) ------------------------------------

    @staticmethod
    def _move_metadata(
        billing_decision: dict[str, object], *, move_seq: int, effective_date: date | None
    ) -> dict[str, str]:
        """Audit metadata for a `moved` event, including what a retry needs."""
        raw = billing_decision.get("metadata")
        out = {str(k): str(v) for k, v in raw.items()} if isinstance(raw, dict) else {}
        out["move_seq"] = str(move_seq)
        if effective_date is not None:
            out["effective_date"] = effective_date.isoformat()
        return out

    async def _moved_events(self, enrollment_id: str) -> list[EnrollmentLifecycleEvent]:
        if self._enrollment_events is None:
            return []
        try:
            events = await self._enrollment_events.list_for_enrollment(enrollment_id)
        except Exception:
            log.exception("enrollment_move_history_unreadable", extra={"e": enrollment_id})
            return []
        return [event for event in events if event.event_type == "moved"]

    async def _prior_move_count(self, enrollment_id: str) -> int:
        """How many moves this enrollment has already been through.

        Feeds the billing idempotency key so a repeated A→B move inside one
        period is a distinct, billable move rather than a cached no-op.
        Retries of ONE move reuse the seq stored on its lifecycle event.
        """
        return len(await self._moved_events(enrollment_id))

    async def _retry_failed_move_billing(
        self, enrollment: Enrollment, cmd: TransferEnrollmentCommand
    ) -> None:
        """Re-drive billing for a move whose sync failed, on a repeat transfer.

        `_sync_move_billing` never raises, so a Mongo blip leaves the roster
        moved and the period un-repriced with `billing_result=billing_sync_*`.
        Nothing else re-drives it, and the plain repeat transfer used to return
        immediately — so the money was silently never collected.
        """
        moved = await self._moved_events(enrollment.enrollment_id)
        if not moved:
            return
        last = moved[-1]
        if str(last.billing_result or "") not in {"billing_sync_failed", "billing_sync_unwired"}:
            return
        if not last.from_session_id or last.to_session_id != cmd.target_session_id:
            return
        stored_seq = last.metadata.get("move_seq")
        move_seq = (
            int(stored_seq) if stored_seq and stored_seq.isdigit() else max(len(moved) - 1, 0)
        )
        stored_date = last.metadata.get("effective_date")
        try:
            effective_date = date.fromisoformat(stored_date) if stored_date else None
        except ValueError:
            effective_date = None
        billing_decision = await _sync_move_billing(
            self._billing_sync,
            enrollment_id=enrollment.enrollment_id,
            from_session_id=last.from_session_id,
            to_session_id=cmd.target_session_id,
            effective_at=last.effective_at,
            reason=cmd.reason or last.reason,
            actor_id=cmd.actor_id,
            effective_date=effective_date,
            move_seq=move_seq,
        )
        metadata = self._move_metadata(
            billing_decision, move_seq=move_seq, effective_date=effective_date
        )
        metadata["retry_of_event_id"] = last.event_id
        await _record_lifecycle_event(
            self._enrollment_events,
            academy_id=enrollment.academy_id,
            event_type="moved",
            enrollment_id=enrollment.enrollment_id,
            session_id=cmd.target_session_id,
            from_session_id=last.from_session_id,
            to_session_id=cmd.target_session_id,
            student_id=enrollment.student_id,
            actor_id=cmd.actor_id,
            reason=cmd.reason or last.reason,
            effective_at=last.effective_at,
            occurred_at=self._now(),
            billing_policy=str(billing_decision.get("billing_policy") or "move_proration"),
            billing_result=str(billing_decision.get("billing_result") or "unknown"),
            credit_id=metadata.get("credit_id"),
            metadata=metadata,
        )


class BulkTransferEnrollmentsCommand(BaseModel):
    model_config = {"frozen": True}
    enrollment_ids: list[str]
    target_session_id: str
    effective_at: datetime | None = None
    effective_date: date | None = None
    actor_id: str | None = None
    reason: str | None = None


class BulkTransferRowResult(BaseModel):
    model_config = {"frozen": True}
    enrollment_id: str
    ok: bool
    error_code: str | None = None
    message: str | None = None


class BulkTransferResult(BaseModel):
    model_config = {"frozen": True}
    results: list[BulkTransferRowResult]

    @property
    def moved_count(self) -> int:
        return sum(1 for r in self.results if r.ok)

    @property
    def failed_count(self) -> int:
        return len(self.results) - self.moved_count


class BulkTransferEnrollments:
    """Move several roster rows to one class (A0-8).

    Loops the single-row ``TransferEnrollment`` so seat capacity, billing
    proration, lifecycle events and roster notices are exactly the single
    transfer's. Each row stands alone: a refusal (full class, dead row) is
    reported for that row and the rest still move — never a half-moved row.
    """

    def __init__(self, *, transfer: TransferEnrollment) -> None:
        self._transfer = transfer

    async def execute(self, cmd: BulkTransferEnrollmentsCommand) -> BulkTransferResult:
        results: list[BulkTransferRowResult] = []
        for enrollment_id in dict.fromkeys(cmd.enrollment_ids):
            try:
                await self._transfer.execute(
                    TransferEnrollmentCommand(
                        enrollment_id=enrollment_id,
                        target_session_id=cmd.target_session_id,
                        effective_at=cmd.effective_at,
                        effective_date=cmd.effective_date,
                        actor_id=cmd.actor_id,
                        reason=cmd.reason,
                    )
                )
            except DomainError as exc:
                results.append(
                    BulkTransferRowResult(
                        enrollment_id=enrollment_id,
                        ok=False,
                        error_code=exc.code,
                        message=exc.message,
                    )
                )
                continue
            except Exception:
                # Rows already moved stay moved; report this one instead of
                # hiding the earlier successes behind a 500. The failure may have
                # come after the row was re-pointed, so never claim it stayed.
                log.exception("bulk_transfer_row_failed enrollment_id=%s", enrollment_id)
                results.append(
                    BulkTransferRowResult(
                        enrollment_id=enrollment_id,
                        ok=False,
                        error_code="Enrollment.TransferFailed",
                        message=(
                            "Something went wrong while moving this student. The roster "
                            "has refreshed: check where they are before trying again."
                        ),
                    )
                )
                continue
            results.append(BulkTransferRowResult(enrollment_id=enrollment_id, ok=True))
        return BulkTransferResult(results=results)


class OverrideEnrollmentFeeCommand(BaseModel):
    model_config = {"frozen": True}
    enrollment_id: str
    amount_cents: int | None = Field(default=None, ge=0)
    actor_id: str | None = None
    reason: str | None = None


class OverrideEnrollmentFee:
    def __init__(self, *, enrollments: EnrollmentWriter) -> None:
        self._enrollments = enrollments

    async def execute(self, cmd: OverrideEnrollmentFeeCommand) -> Enrollment:
        enrollment = await self._enrollments.get(cmd.enrollment_id)
        if enrollment is None:
            raise EnrollmentNotFound("enrollment missing", enrollment_id=cmd.enrollment_id)
        await self._enrollments.update_amount_cents(
            enrollment.enrollment_id,
            cmd.amount_cents,
        )
        return enrollment


class PauseEnrollmentCommand(BaseModel):
    model_config = {"frozen": True}
    enrollment_id: str
    effective_at: datetime | None = None
    actor_id: str | None = None
    reason: str | None = None
    resume_on: date | None = None
    review_on: date | None = None
    create_billing_deferral: bool = True
    pause_stripe_collection: bool = True


class EnrollmentAutopayStatusGateway(Protocol):
    """Cross-context port: toggle a single enrollment's app-owned autopay
    status (Slice B). Per-enrollment — pausing one child never affects a
    sibling. Routes through the guarded transition path on
    ``student_billing_enrollments``; returns True if applied, False if the
    transition was rejected or the enrollment could not be resolved (so the
    caller can log an observable warning). Stripe subscriptions no longer back
    autopay pause/resume — this replaces the Stripe-collection pause path.
    """

    async def set_enrollment_status(self, *, enrollment_id: str, status: str) -> bool: ...


class PauseEnrollment:
    """Pause releases the seat, parks the student at the back of the
    waitlist and stops billing. Resume re-reserves a seat (or fails with
    CapacityExceeded) and returns the row to active.

    Issue #651: the released seat is offered to families that were ALREADY
    waiting via the same ``EnrollmentCancelled`` signal a cancel emits. The
    paused student's own waitlist entry is written first with ``joined_at =
    now`` so FIFO promotion (``next_waiting`` orders by ``joined_at``) can
    never hand the seat straight back to the family that just paused; when
    nobody else is waiting the signal is not sent at all.
    """

    def __init__(
        self,
        enrollments: EnrollmentWriter,
        sessions: SessionWriter | None = None,
        students: StudentQuery | None = None,
        waitlist: WaitlistRepository | None = None,
        enrollment_events: EnrollmentEventRepository | None = None,
        billing_deferrals: BillingDeferralRepository | None = None,
        autopay_status: EnrollmentAutopayStatusGateway | None = None,
        billing_sync: EnrollmentBillingSync | None = None,
        roster_notifier: RosterChangeNotifier | None = None,
        outbox: Outbox | None = None,
        clock: Clock = lambda: datetime.now(UTC),
    ) -> None:
        self._enrollments = enrollments
        self._sessions = sessions
        self._students = students
        self._waitlist = waitlist
        self._enrollment_events = enrollment_events
        self._billing_deferrals = billing_deferrals
        self._autopay_status = autopay_status
        self._billing_sync = billing_sync
        self._roster_notifier = roster_notifier
        self._outbox = outbox
        self._now = clock

    async def execute(self, cmd: PauseEnrollmentCommand) -> None:
        e = await self._enrollments.get(cmd.enrollment_id)
        if e is None:
            raise EnrollmentNotFound("enrollment missing")
        if e.status == "paused":
            return
        if e.status == "held":
            # T9 (departures design contract §2.4): a held row's seat is
            # retained precisely so the family is safe from losing it.
            # Pausing it would release that seat, park the student on the
            # waitlist and can promote someone else — exactly what a hold
            # promises will NOT happen. Return it first, then Pause.
            raise EnrollmentNotPausable(
                "This enrollment is on hold. Return it first, then pause it.",
                enrollment_id=e.enrollment_id,
                status=e.status,
            )
        if e.status not in SEAT_HOLDING:
            # Issue #783: only "paused" and "held" were special-cased above,
            # so every terminal spelling (and the in-flight
            # ``reclaim_pending``) fell through to ``release_seat``, which
            # decrements ``reserved_seats`` whenever it is above zero. A row
            # that had already given its seat back therefore stole a slot
            # from a family that really was holding one, under-counting the
            # session permanently. Nothing about pausing an ended enrollment
            # is meaningful anyway: refuse it at the door.
            raise EnrollmentNotPausable(
                "This enrollment is no longer active and cannot be paused.",
                enrollment_id=e.enrollment_id,
                status=e.status,
            )
        await self._enrollments.update_status(e.enrollment_id, "paused")
        now = self._now()
        effective_at = cmd.effective_at or now
        parent_id = ""
        if self._students is not None:
            students = await self._students.by_ids([e.student_id])
            if students:
                parent_id = students[0].parent_id
        waitlist_id: str | None = None
        if self._sessions is not None:
            await self._sessions.release_seat(e.session_id)
        someone_else_waiting = False
        if self._waitlist is not None:
            # Issue #651: read the head of the queue BEFORE adding the paused
            # student, so the seat-released signal below only fires when a
            # different family is actually ahead of them.
            head = await self._waitlist.next_waiting(e.session_id)
            someone_else_waiting = head is not None and head.student_id != e.student_id
            existing_waitlist = await self._waitlist.find_waiting_for_session_student(
                e.session_id, e.student_id
            )
            if existing_waitlist is not None:
                waitlist_id = existing_waitlist.waitlist_id
            else:
                entry = WaitlistEntry(
                    waitlist_id=str(new_ulid()),
                    academy_id=e.academy_id,
                    session_id=e.session_id,
                    student_id=e.student_id,
                    parent_id=parent_id,
                    joined_at=now,
                    status="waiting",
                )
                await self._waitlist.add(entry)
                waitlist_id = entry.waitlist_id
        await _record_lifecycle_event(
            self._enrollment_events,
            academy_id=e.academy_id,
            event_type="paused",
            enrollment_id=e.enrollment_id,
            waitlist_id=waitlist_id,
            session_id=e.session_id,
            student_id=e.student_id,
            actor_id=cmd.actor_id,
            reason=cmd.reason,
            effective_at=effective_at,
            occurred_at=now,
            billing_policy="release_seat_waitlist_stop_billing",
            billing_result="future_billing_stopped",
            # #1052: the pause's intent, so history can say "resumes" or "review".
            metadata={
                "seat_policy": "released_to_waitlist",
                **({"resume_on": cmd.resume_on.isoformat()} if cmd.resume_on else {}),
                **({"review_on": cmd.review_on.isoformat()} if cmd.review_on else {}),
            },
        )
        if self._billing_deferrals is not None and cmd.create_billing_deferral:
            # Issue #651: one deferral per PAUSED month. The old single row
            # named the resume month, which the generator never matched.
            for billing_period in paused_billing_periods(
                effective_at=effective_at, resume_on=cmd.resume_on, review_on=cmd.review_on
            ):
                await self._billing_deferrals.add(
                    BillingDeferral(
                        deferral_id=str(new_ulid()),
                        enrollment_id=e.enrollment_id,
                        student_id=e.student_id,
                        deferral_type="admin_pause",
                        reason=cmd.reason or "admin pause",
                        source="admin_direct_pause",
                        actor_id=cmd.actor_id,
                        actor_type="admin" if cmd.actor_id else "system",
                        billing_period=billing_period,
                        resume_on=cmd.resume_on,
                        review_on=cmd.review_on,
                        created_at=now,
                        updated_at=now,
                        metadata={"seat_policy": "released_to_waitlist"},
                    )
                )
        if cmd.pause_stripe_collection and self._autopay_status is not None:
            # App-owned autopay (Slice B): pause toggles THIS enrollment's
            # autopay_enrollment_status to paused (per-enrollment — siblings are
            # unaffected). Stripe subscriptions no longer back autopay.
            applied = await self._autopay_status.set_enrollment_status(
                enrollment_id=e.enrollment_id,
                status="paused",
            )
            if not applied:
                log.warning(
                    "autopay not paused for enrollment_id=%s: rejected transition "
                    "or no billing enrollment (MEDIUM/BLOCKING#2 observability)",
                    e.enrollment_id,
                )
        elif cmd.pause_stripe_collection and self._autopay_status is None:
            log.warning(
                "autopay pause skipped: autopay_status gateway unwired for enrollment_id=%s",
                cmd.enrollment_id,
            )
        if cmd.pause_stripe_collection:
            # Issue #651: void unpaid invoices for the paused months and stop
            # their ladders (autopay status is re-applied idempotently).
            await _sync_billing(
                self._billing_sync,
                enrollment_id=e.enrollment_id,
                transition="paused",
                effective_at=effective_at,
                reason=cmd.reason,
                actor_id=cmd.actor_id,
            )
        if self._outbox is not None and self._sessions is not None and someone_else_waiting:
            # Issue #651: the released seat goes to the family that was
            # already waiting. Appended AFTER the paused student's own waitlist
            # entry (joined last) so FIFO promotion cannot pick them. Reason
            # `admin_cancel` is the payload vocabulary for "a seat opened";
            # the only consumer is the waitlist-promotion handler.
            await self._outbox.append(
                EnrollmentCancelled(
                    aggregate_id=e.enrollment_id,
                    academy_id=e.academy_id,
                    payload=EnrollmentCancelledPayload(
                        enrollment_id=e.enrollment_id,
                        session_id=e.session_id,
                        student_id=e.student_id,
                        reason="admin_cancel",
                    ),
                )
            )
        # Issue #651: staff alert last, after every write has settled.
        await _notify_roster_change(
            self._roster_notifier,
            change="paused",
            session_id=e.session_id,
            student_id=e.student_id,
            enrollment_id=e.enrollment_id,
            actor_id=cmd.actor_id,
        )


class WithdrawEnrollmentCommand(BaseModel):
    model_config = {"frozen": True}
    enrollment_id: str
    effective_at: datetime
    outcome: WithdrawalOutcome = "credit"
    actor_id: str
    reason: str = Field(min_length=1)
    #: Issue #775: the structured "why they left", recorded on the lifecycle
    #: event next to the free-text ``reason``. Optional: the system paths
    #: (hold reclaim, hold expiry) have no admin to choose one.
    reason_code: DepartureReasonCode | None = None
    #: False when the caller tells the family itself in one message (account
    #: deletion), so a multi-class family does not also get one email per drop.
    notify_family: bool = True


async def _decide_withdrawal_billing(
    billing: EnrollmentWithdrawalDecisionPort | None,
    *,
    enrollment: Enrollment,
    outcome: WithdrawalOutcome,
    effective_at: datetime,
    actor_id: str,
    reason: str,
) -> dict[str, Any]:
    """Run the billing-side half of a withdrawal (issue #670).

    Like ``_sync_billing`` this never raises into the caller. It runs AFTER
    the status CAS, so the caller has already won the right to withdraw this
    row: raising here would leave a half-withdrawn enrollment (no seat
    release, no billing_sync, no lifecycle event) that no retry can finish,
    because the retry loses the CAS. A failed decision is recorded on the
    event as ``withdrawal_decision_failed`` so the money side is visibly
    outstanding instead of silently dropped. A missing port is a wiring bug
    and is recorded as such.
    """
    if billing is None:
        log.error(
            "enrollment_withdrawal_decision_unwired: outcome=%s for enrollment_id=%s "
            "recorded nowhere — no credit was issued",
            outcome,
            enrollment.enrollment_id,
        )
        return {
            "billing_policy": f"withdrawal_{outcome}",
            "billing_result": "withdrawal_decision_unwired",
            "metadata": {"outcome": outcome},
        }
    try:
        return await billing.record_withdrawal_decision(
            enrollment=enrollment,
            outcome=outcome,
            effective_at=effective_at,
            actor_id=actor_id,
            reason=reason,
        )
    except Exception:
        log.exception(
            "enrollment_withdrawal_decision_failed: outcome=%s for enrollment_id=%s — "
            "the withdrawal completes; the money side must be settled by hand",
            outcome,
            enrollment.enrollment_id,
        )
        return {
            "billing_policy": f"withdrawal_{outcome}",
            "billing_result": "withdrawal_decision_failed",
            "metadata": {"outcome": outcome, "automation": "failed"},
        }


class WithdrawEnrollment:
    """Mid-term withdrawal — the ONE withdraw path (issue #670).

    Order matters:

    1. The status flip is a CAS (``mark_withdrawn_if_open``): only ``active``
       / ``paused`` rows move, a loser gets ``EnrollmentNotWithdrawable``.
    2. The billing decision runs second, through
       ``EnrollmentWithdrawalDecisionPort`` (credit ledger entry for
       ``outcome="credit"``, honest ``*_manual`` for the rest), and ONLY for
       the caller that won the CAS. Money after the CAS, never before: a
       loser must not leave an APPROVED credit on the parent's balance with
       no withdrawal event to explain it. The port is idempotent on the
       ledger and never raises into this use case — a failure is recorded as
       ``withdrawal_decision_failed`` rather than abandoning a half-withdrawn
       row that no retry can finish.
    3. The seat is released only when the CAS pre-image was ``active`` — a
       paused row released its seat when it paused — so a retry or a
       concurrent submit can never double-decrement ``reserved_seats``.
    4. ``billing_sync`` voids future invoices and disables autopay (issue
       #651) and the lifecycle event carries the decision. Everything that
       merely *depended* on the row being live then closes in one shared
       bundle (``close_terminal_enrollment_dependents``, issue #782): pending
       scheduled actions, future one-time roster rows, the open pause/hold
       deferral, the ``EnrollmentCancelled`` that offers the seat to the
       waitlist, and the staff alert last. The bundle is shared with
       ``seat_broker.finalize_reclaim`` so a reclaimed hold — just as terminal
       — stops being a half-drop.
    """

    #: Statuses a withdrawal may start from (widened #697 for `held`).
    #: Anything else is a conflict. Issue #642: domain ``LIVE``.
    _WITHDRAWABLE = LIVE

    def __init__(
        self,
        *,
        enrollments: EnrollmentWriter,
        enrollment_events: EnrollmentEventRepository | None = None,
        billing: EnrollmentWithdrawalDecisionPort | None = None,
        roster_notifier: RosterChangeNotifier | None = None,
        notifier: HoldNotifier | None = None,
        billing_sync: EnrollmentBillingSync | None = None,
        sessions: SessionWriter | None = None,
        outbox: Outbox | None = None,
        occurrence_roster: OccurrenceRosterCleanup | None = None,
        scheduled_actions: ScheduledEnrollmentActionRepository | None = None,
        billing_deferrals: BillingDeferralRepository | None = None,
        clock: Clock = lambda: datetime.now(UTC),
    ) -> None:
        self._enrollments = enrollments
        self._enrollment_events = enrollment_events
        self._billing = billing
        self._roster_notifier = roster_notifier
        self._notifier = notifier
        self._billing_sync = billing_sync
        self._sessions = sessions
        self._outbox = outbox
        self._occurrence_roster = occurrence_roster
        self._scheduled_actions = scheduled_actions
        # Issue #782: a row withdrawn while paused or held leaves its billing
        # deferral open forever otherwise — it sits in the admin warnings list
        # for a child who has left.
        self._billing_deferrals = billing_deferrals
        self._now = clock

    async def execute(self, cmd: WithdrawEnrollmentCommand) -> None:
        e = await self._enrollments.get(cmd.enrollment_id)
        if e is None:
            raise EnrollmentNotFound("enrollment missing", enrollment_id=cmd.enrollment_id)
        if e.status not in self._WITHDRAWABLE:
            raise EnrollmentNotWithdrawable(
                f"Enrollment is already {e.status}; it cannot be withdrawn again.",
                enrollment_id=e.enrollment_id,
                status=e.status,
            )
        now = self._now()
        before = await self._enrollments.mark_withdrawn_if_open(
            e.enrollment_id, withdrawal_date=cmd.effective_at
        )
        if before is None:
            # Lost a race with another withdraw/cancel between the read and
            # the CAS. The winner owns the seat release and the outbox event.
            # Nothing has been written on the money side yet — the credit is
            # issued below, only by the caller that won this CAS.
            raise EnrollmentNotWithdrawable(
                "Enrollment was withdrawn or cancelled by another action.",
                enrollment_id=e.enrollment_id,
                status=e.status,
            )
        # Only the CAS winner reaches the money side, so a concurrent cancel
        # can never leave an APPROVED credit behind with no withdrawal event.
        billing_decision = await _decide_withdrawal_billing(
            self._billing,
            enrollment=e,
            outcome=cmd.outcome,
            effective_at=cmd.effective_at,
            actor_id=cmd.actor_id,
            reason=cmd.reason,
        )
        # Issue #674: withdrawals stamp the actor and reason too, so the
        # student's past-enrollment row is not blank for every withdrawal.
        # ``withdrawal_date`` was stamped by the CAS in the same write as the
        # status flip, so only the actor/reason are left to persist here.
        await _persist_lifecycle_dates(
            self._enrollments,
            e.enrollment_id,
            cancelled_by="admin",
            cancellation_reason=cmd.reason,
        )
        # Issue #651 (widened #697): a withdrawn student no longer holds a
        # seat. A paused row released its seat when it paused, so only an
        # active or held row releases — judged on the CAS pre-image, the
        # only read that cannot be stale. Stays here rather than moving into
        # the dependents bundle below: the disposition of the seat is what
        # this path and the reclaim path do DIFFERENTLY (#782).
        if self._sessions is not None and before.status in SEAT_HOLDING:
            await self._sessions.release_seat(e.session_id)
        billing = await _sync_billing(
            self._billing_sync,
            enrollment_id=e.enrollment_id,
            transition="withdrawn",
            effective_at=cmd.effective_at,
            reason=cmd.reason,
            actor_id=cmd.actor_id,
        )
        sync_result = _billing_result(billing)
        if self._billing_sync is not None and sync_result is not None:
            billing_decision = {
                **billing_decision,
                "billing_result": f"{billing_decision.get('billing_result')};{sync_result}",
            }
        await _record_lifecycle_event(
            self._enrollment_events,
            academy_id=e.academy_id,
            event_type="dropped",  # Issue #699: renamed from "withdrawn"
            enrollment_id=e.enrollment_id,
            session_id=e.session_id,
            student_id=e.student_id,
            actor_id=cmd.actor_id,
            reason=cmd.reason,
            reason_code=cmd.reason_code,
            effective_at=cmd.effective_at,
            occurred_at=now,
            billing_policy=billing_decision.get("billing_policy"),
            billing_result=billing_decision.get("billing_result"),
            credit_id=billing_decision.get("credit_id"),
            refund_id=billing_decision.get("refund_id"),
            metadata=billing_decision.get("metadata", {"outcome": cmd.outcome}),
        )
        # Issue #782: scheduled actions, future occurrence-roster rows, the
        # open pause/hold deferral, the `EnrollmentCancelled` that offers the
        # seat to the waitlist, and the staff alert — one bundle, shared with
        # `seat_broker.finalize_reclaim` so a reclaimed hold closes the same
        # dependents this path always did. Emitted once per successful CAS, so
        # a retry that lost the CAS above never re-offers a seat.
        await close_terminal_enrollment_dependents(
            e,
            effective_at=cmd.effective_at,
            reason="enrollment_withdrawn",
            actor_id=cmd.actor_id,
            roster_change="withdrawn",
            dependents=TerminalDependents(
                scheduled_actions=self._scheduled_actions,
                occurrence_roster=self._occurrence_roster,
                billing_deferrals=self._billing_deferrals,
                outbox=self._outbox,
                roster_notifier=self._roster_notifier,
            ),
        )
        if self._notifier is not None and cmd.notify_family:
            # Issue #743: the roster notice above is coach-facing. Without
            # this the family never learned an admin-initiated Drop (or Stop
            # all classes, which composes this use case) happened at all —
            # only system-initiated reclaim/expiry told them. Best-effort
            # like the roster notice — the drop is already committed and
            # must not be undone by a mail failure.
            try:
                await self._notifier.enrollment_dropped(
                    enrollment_id=e.enrollment_id,
                    session_id=e.session_id,
                    student_id=e.student_id,
                    effective_at=cmd.effective_at,
                    reason=cmd.reason,
                )
            except Exception:
                log.exception("withdraw_family_notify_failed")


class ResumeEnrollment:
    """Paused -> active. Reserves a seat first (CapacityExceeded when full).

    Issue #651: refuses to resume into a cancelled session with
    ``SessionNotEnrollable`` BEFORE touching the seat counter — the atomic
    reserve would refuse anyway, but reporting that as "session full" sent
    admins hunting a capacity problem that was not there (#610).
    """

    def __init__(
        self,
        enrollments: EnrollmentWriter,
        sessions: SessionWriter | None = None,
        students: StudentQuery | None = None,
        waitlist: WaitlistRepository | None = None,
        enrollment_events: EnrollmentEventRepository | None = None,
        billing_deferrals: BillingDeferralRepository | None = None,
        autopay_status: EnrollmentAutopayStatusGateway | None = None,
        billing_sync: EnrollmentBillingSync | None = None,
        roster_notifier: RosterChangeNotifier | None = None,
        seat_broker: SeatBroker | None = None,
        clock: Clock = lambda: datetime.now(UTC),
    ) -> None:
        self._enrollments = enrollments
        self._sessions = sessions
        self._students = students
        self._waitlist = waitlist
        self._enrollment_events = enrollment_events
        self._billing_deferrals = billing_deferrals
        self._autopay_status = autopay_status
        self._billing_sync = billing_sync
        self._roster_notifier = roster_notifier
        # See EditRosterAdd's constructor comment — optional so existing
        # callers/tests keep working unwired; production wiring injects this
        # via `set_seat_broker` from main.py.
        self._seat_broker = seat_broker
        self._now = clock

    def set_seat_broker(self, seat_broker: SeatBroker) -> None:
        self._seat_broker = seat_broker

    async def execute(
        self,
        enrollment_id: str,
        *,
        actor_id: str | None = None,
        reason: str | None = None,
        close_billing_deferral: bool = True,
        resume_autopay_collection: bool = True,
    ) -> None:
        e = await self._enrollments.get(enrollment_id)
        if e is None:
            raise EnrollmentNotFound("enrollment missing")
        if e.status != "paused":
            return
        if self._sessions is not None:
            session = await self._sessions.get(e.session_id)
            if session is not None and session.status == "cancelled":
                raise SessionNotEnrollable(
                    f"Session {e.session_id} is cancelled; the enrollment cannot resume.",
                    session_id=e.session_id,
                    status=session.status,
                )
            acquisition: SeatAcquisition | None = None
            if self._seat_broker is not None:
                acquisition = await self._seat_broker.acquire(
                    e.session_id, requested_by=f"resume:{e.enrollment_id}"
                )
                reserved = acquisition.granted
            else:
                reserved = await self._sessions.try_reserve_seat(e.session_id)
            if not reserved:
                raise CapacityExceeded("session full", session_id=e.session_id)
            # Contract §3.8: a failure between the acquire and the write that
            # actually claims the seat must compensate through
            # SeatBroker.release, not a bare release_seat — when the seat
            # came from a reclaim, only the broker knows to record the
            # `hold_reclaim_orphaned` audit event for the child who was
            # already dropped and emailed for it.
            try:
                await self._enrollments.update_status(e.enrollment_id, "active")
            except BaseException:
                await self._release_quietly(e.session_id, acquisition)
                raise
        else:
            await self._enrollments.update_status(e.enrollment_id, "active")
        if self._waitlist is not None:
            await self._waitlist.remove_waiting_for_session_student(e.session_id, e.student_id)
        now = self._now()
        # G5: paused on billing day, the month went unbilled; the daily
        # billing sweep bills the rest of it from this stamp.
        await self._enrollments.set_resumed_at(e.enrollment_id, now)
        await _record_lifecycle_event(
            self._enrollment_events,
            academy_id=e.academy_id,
            event_type="resumed",
            enrollment_id=e.enrollment_id,
            session_id=e.session_id,
            student_id=e.student_id,
            actor_id=actor_id,
            reason=reason,
            effective_at=now,
            occurred_at=now,
        )
        if resume_autopay_collection and self._autopay_status is not None:
            # App-owned autopay (Slice B): resume toggles THIS enrollment's
            # autopay_enrollment_status back to active (per-enrollment). No
            # Stripe subscription to resume collection on any more.
            applied = await self._autopay_status.set_enrollment_status(
                enrollment_id=e.enrollment_id,
                status="active",
            )
            if not applied:
                log.warning(
                    "autopay not resumed for enrollment_id=%s: rejected transition "
                    "or no billing enrollment (MEDIUM/BLOCKING#2 observability)",
                    e.enrollment_id,
                )
        if resume_autopay_collection and self._autopay_status is None:
            # Issue #651: standalone so it is reachable — it was an `elif`
            # behind `if resume_autopay_collection:` and could never fire.
            log.warning(
                "autopay resume skipped: autopay_status gateway unwired for enrollment_id=%s",
                enrollment_id,
            )
        if resume_autopay_collection:
            await _sync_billing(
                self._billing_sync,
                enrollment_id=e.enrollment_id,
                transition="resumed",
                effective_at=now,
                reason=reason,
                actor_id=actor_id,
            )
        if self._billing_deferrals is not None and close_billing_deferral:
            await self._billing_deferrals.close_active_for_enrollment(
                e.enrollment_id,
                closed_at=now,
                closed_by=actor_id or "system",
                reason="resume_succeeded",
            )
        # Issue #651: staff alert + the family's "you're back on the roster"
        # email, last, after every write has settled.
        await _notify_roster_change(
            self._roster_notifier,
            change="resumed",
            session_id=e.session_id,
            student_id=e.student_id,
            enrollment_id=e.enrollment_id,
            actor_id=actor_id,
        )

    async def _release_quietly(self, session_id: str, acquisition: SeatAcquisition | None) -> None:
        """Give a just-acquired seat back without masking the error being handled.

        Mirrors ``EditRosterAdd._release_quietly`` (contract §3.8): when the
        seat came from ``SeatBroker.acquire`` (``acquisition`` is not
        ``None``), compensation MUST go through ``SeatBroker.release`` rather
        than a bare ``sessions.release_seat`` — a reclaim-granted acquisition
        already dropped and emailed a different family, and only the broker
        records that as a ``hold_reclaim_orphaned`` audit event.
        """
        try:
            if self._seat_broker is not None and acquisition is not None:
                await self._seat_broker.release(acquisition)
            elif self._sessions is not None:
                await self._sessions.release_seat(session_id)
        except Exception:  # pragma: no cover - defensive
            log.exception(
                "enrollment.resume_seat_release_failed",
                extra={"session_id": session_id},
            )


# -- Waitlist writes ----------------------------------------------------


class JoinWaitlistCommand(BaseModel):
    model_config = {"frozen": True}
    session_id: str
    parent_id: str
    student_id: str
    actor_id: str | None = None
    reason: str | None = None


class JoinWaitlist:
    def __init__(
        self,
        *,
        waitlist: WaitlistRepository,
        academy_id: AcademyIdSource,
        enrollment_events: EnrollmentEventRepository | None = None,
        clock: Clock = lambda: datetime.now(UTC),
    ) -> None:
        self._waitlist = waitlist
        self._academy_id = academy_id
        self._enrollment_events = enrollment_events
        self._now = clock

    async def execute(self, cmd: JoinWaitlistCommand) -> WaitlistEntry:
        now = self._now()
        entry = WaitlistEntry(
            waitlist_id=str(new_ulid()),
            academy_id=_tenant_id(self._academy_id),
            session_id=cmd.session_id,
            student_id=cmd.student_id,
            parent_id=cmd.parent_id,
            joined_at=now,
            status="waiting",
        )
        await self._waitlist.add(entry)
        await _record_lifecycle_event(
            self._enrollment_events,
            academy_id=_tenant_id(self._academy_id),
            event_type="waitlisted",
            waitlist_id=entry.waitlist_id,
            session_id=entry.session_id,
            student_id=entry.student_id,
            actor_id=cmd.actor_id,
            reason=cmd.reason,
            effective_at=now,
            occurred_at=now,
        )
        return entry


class SkipFromWaitlist:
    def __init__(self, waitlist: WaitlistRepository) -> None:
        self._waitlist = waitlist

    async def execute(self, waitlist_id: str) -> None:
        await self._waitlist.update_status(waitlist_id, "skipped")


class RemoveFromWaitlist:
    def __init__(self, waitlist: WaitlistRepository) -> None:
        self._waitlist = waitlist

    async def execute(self, waitlist_id: str) -> None:
        await self._waitlist.update_status(waitlist_id, "removed")
