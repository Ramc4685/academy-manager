"""QuoteEnrollment application use case.

Applies FirstMonthProrationPolicy and persists an OPEN snapshot.
Repos and BFFs must not call FirstMonthProrationPolicy directly;
they delegate here instead.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from typing import Any
from zoneinfo import ZoneInfo

from backend.v2.contexts.billing.application.ports import (
    ClassFeeForPeriod,
    OccurrenceCatalog,
    SessionLoader,
    SnapshotWriter,
)
from backend.v2.contexts.billing.domain.errors import (
    NoClassesScheduled,
    PaymentNotFound,
    PriceChangeInFlight,
)
from backend.v2.contexts.billing.domain.plan_price_change import next_period
from backend.v2.contexts.billing.domain.proration import (
    BillingCalculationSnapshot,
    BillingPeriod,
    FirstMonthProrationPolicy,
    is_eligible_class,
)
from backend.v2.shared.time import AcademyTimezoneReader, resolve_session_timezone


@dataclass(frozen=True)
class QuoteEnrollmentCommand:
    session_id: str
    billing_start_at: datetime
    calculated_by: str
    parent_id: str | None = None
    student_id: str | None = None
    enrollment_id: str | None = None
    ttl_minutes: int = 15
    #: A caller-chosen *calendar* start date, when the caller has one. It is
    #: resolved to local midnight of the session's own timezone inside
    #: ``execute`` — a calendar date has no meaning until you know whose clock
    #: it is on, and only the use case has the session doc (#541). When set it
    #: supersedes ``billing_start_at``, which then only carries the "no start
    #: date given, start now" fallback.
    billing_start_date: date | None = None
    #: Price as the first-month INVOICE does (every class from the start on),
    #: not as a parent's live checkout does (classes already begun or inside
    #: the same-day cutoff dropped). Staff roster adds are invoiced, so the
    #: amount staff collect at the desk must match the invoice to the cent.
    count_from_billing_start: bool = False


#: How many months past the quoted one a class's next class may be and still
#: register now. The quoted month is $0; later months are left to the monthly run.
_START_LOOKAHEAD_MONTHS = 12

#: Tries at a quote that keeps overlapping an owner's plan price change edit.
#: An edit holds a change for well under a second, so a short wait is enough.
_FENCE_ATTEMPTS = 4


class QuoteEnrollment:
    """Compute a first-month proration quote and store it as an OPEN snapshot."""

    def __init__(
        self,
        *,
        sessions: SessionLoader,
        snapshots: SnapshotWriter,
        occurrences: OccurrenceCatalog,
        clock=lambda: datetime.now(UTC),
        academy_timezone: AcademyTimezoneReader | None = None,
        class_fees: ClassFeeForPeriod | None = None,
        fence_retry_delay: float = 0.25,
    ) -> None:
        self._sessions = sessions
        self._snapshots = snapshots
        self._occurrences = occurrences
        self._clock = clock
        # Zone for a legacy session doc with no ``timezone`` of its own. Unset
        # (tests, old wiring) means the legacy constant, i.e. today's behaviour.
        self._academy_timezone = academy_timezone
        # The class fee for the quoted month, with a scheduled plan price
        # change applied (PR 26). Unset (tests, old wiring) reads the stored
        # fee, i.e. today's behaviour.
        self._class_fees = class_fees
        self._fence_retry_delay = fence_retry_delay

    async def execute(self, cmd: QuoteEnrollmentCommand) -> BillingCalculationSnapshot:
        session_doc = await self._sessions.get_by_id(cmd.session_id)
        if session_doc is None:
            raise PaymentNotFound("session not found", payment_id=cmd.session_id)

        now = self._clock()
        timezone_name = await self._session_timezone(session_doc)
        billing_start_at = _resolve_billing_start(
            instant=cmd.billing_start_at,
            start_date=cmd.billing_start_date,
            timezone_name=timezone_name,
        )
        period = BillingPeriod.from_label(
            _period_label(billing_start_at, timezone_name),
            timezone_name=timezone_name,
        )
        occ_list = await self._occurrences.list_for_session(session_doc, period)
        if not any(is_eligible_class(occurrence, period) for occurrence in occ_list):
            await self._require_classes_ahead(session_doc, period)

        def _quote(monthly_price_cents: int) -> BillingCalculationSnapshot:
            return FirstMonthProrationPolicy().quote(
                monthly_price_cents=monthly_price_cents,
                discount_cents=0,
                period=period,
                occurrences=occ_list,
                billing_start_at=billing_start_at,
                calculated_at=now,
                calculated_by=cmd.calculated_by,
                count_from_billing_start=cmd.count_from_billing_start,
            )

        async def _persist(snapshot: BillingCalculationSnapshot) -> BillingCalculationSnapshot:
            return await self._snapshots.persist_open(
                snapshot=snapshot,
                session_id=cmd.session_id,
                parent_id=cmd.parent_id,
                student_id=cmd.student_id,
                enrollment_id=cmd.enrollment_id,
                ttl_minutes=cmd.ttl_minutes,
                now=now,
            )

        class_fees = self._class_fees
        if class_fees is None:
            return await _persist(_quote(_session_amount_cents(session_doc)))

        # A plan price change the owner is cancelling (or moving this class
        # in or out of) right now must not be priced half-way: read the
        # change fence, price, store, read the fence again. A different
        # fence means an edit overlapped: withdraw the quote and price again.
        next_label = next_period(period.label)
        for attempt in range(_FENCE_ATTEMPTS):
            if attempt:
                await asyncio.sleep(self._fence_retry_delay)
            try:
                fence = await class_fees.price_fence(cmd.session_id)
            except PriceChangeInFlight:
                continue
            fee = await class_fees.fee_cents_for_period(session_doc, period.label)
            # "Starting next month, tuition is $X": the fee the next monthly
            # invoice will charge, which a scheduled plan price change may move.
            next_fee = await class_fees.fee_cents_for_period(session_doc, next_label)
            stored = await _persist(
                _quote(fee).model_copy(update={"next_billing_period_label": next_label})
            )
            try:
                settled = await class_fees.price_fence(cmd.session_id) == fence
            except PriceChangeInFlight:
                settled = False
            if settled:
                return stored.model_copy(update={"next_monthly_price_cents": next_fee})
            if stored.snapshot_id:
                await class_fees.withdraw_quote(stored.snapshot_id)
        raise PriceChangeInFlight(
            "Prices for this class are being updated. Try again in a moment.",
            session_id=cmd.session_id,
        )

    async def _require_classes_ahead(
        self, session_doc: dict[str, Any], period: BillingPeriod
    ) -> None:
        """Refuse a month with no classes unless a later month has one.

        Zero classes priced as $0, and checkout then marked the month settled:
        a free month whenever the schedule had nothing on it (2026-09-01). A
        class that starts later, or a month of holidays, has classes ahead and
        keeps its $0 quote. A schedule with nothing ahead is one staff have to
        fix, so nothing is stored and checkout cannot go ahead. (A month whose
        classes are all behind the start, such as a late signup or a one-off
        class inside the cutoff, still quotes $0: its schedule is fine.)
        """
        label = period.label
        for _ in range(_START_LOOKAHEAD_MONTHS):
            label = next_period(label)
            ahead = BillingPeriod.from_label(label, timezone_name=period.timezone)
            occurrences = await self._occurrences.list_for_session(session_doc, ahead)
            if any(is_eligible_class(occurrence, ahead) for occurrence in occurrences):
                return
        month = period.start_at.strftime("%B %Y")
        raise NoClassesScheduled(
            f"This class has no upcoming sessions scheduled in {month} or later. "
            "Fix the class schedule before families register.",
            session_id=str(session_doc.get("session_id") or session_doc.get("_id") or ""),
            billing_period_label=period.label,
        )

    async def _session_timezone(self, session_doc: dict[str, Any]) -> str:
        """Session zone, else the session's academy zone, else the legacy zone."""
        session_tz = str(session_doc.get("timezone") or "")
        if session_tz or self._academy_timezone is None:
            return resolve_session_timezone(session_tz, None)
        academy_tz = await self._academy_timezone(str(session_doc.get("academy_id") or ""))
        return resolve_session_timezone(None, academy_tz)


def _zone(timezone_name: str) -> ZoneInfo:
    """The session's timezone, falling back to UTC on an unknown name.

    Follows the local-bucketing pattern from the #510 fix (commit 118f4622).
    Swallowing the bad name here changes nothing observable: every caller
    hands the same name to ``BillingPeriod.from_label`` a line later, which
    constructs its own ``ZoneInfo`` and raises exactly as it did before.
    """
    try:
        return ZoneInfo(timezone_name)
    except (KeyError, ValueError):
        return ZoneInfo("UTC")


def _resolve_billing_start(
    *,
    instant: datetime,
    start_date: date | None,
    timezone_name: str,
) -> datetime:
    """Pin the billing start to the session's own clock.

    A caller-chosen ``start_date`` is a calendar date, not an instant: "start
    on September 1st" means local midnight *for that session*. The composition
    layer cannot resolve it, because only the use case has loaded the session
    doc and therefore its timezone.

    This matters because ``_period_label`` now reads the instant in the
    session's zone. Converting a date at some *other* zone's midnight (the
    composition helpers hardcoded ``America/Chicago``) lands on the previous
    day for any session west of it — 2026-09-01 Chicago midnight is
    2026-08-31 22:00 in Los Angeles — which would silently label, price and
    persist the wrong month (#541).
    """
    if start_date is None:
        return instant
    return datetime.combine(start_date, time.min, tzinfo=_zone(timezone_name))


def _period_label(instant: datetime, timezone_name: str) -> str:
    """``YYYY-MM`` label of ``instant`` in the session's own timezone.

    ``BillingPeriod.from_label`` builds the period bounds from *local* month
    boundaries, so the label has to be local too. Deriving it from a UTC
    instant labels the next month for a US evening near month-end — 8pm
    Chicago on Aug 31 is 01:00 UTC Sep 1 — which skips current-month
    proration and misaligns the zero-amount skip period (#541).

    Naive datetimes are treated as UTC instants, since that is what Mongo
    hands back after dropping tzinfo.
    """
    moment = instant if instant.tzinfo is not None else instant.replace(tzinfo=UTC)
    return moment.astimezone(_zone(timezone_name)).strftime("%Y-%m")


def _session_amount_cents(doc: dict) -> int:
    if doc.get("amount_cents") is not None:
        return int(doc["amount_cents"])
    if doc.get("monthly_price_cents") is not None:
        return int(doc["monthly_price_cents"])
    if doc.get("monthly_price") is not None:
        return round(float(doc["monthly_price"]) * 100)
    return 0
