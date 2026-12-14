"""Billing proration domain policy.

The policy is intentionally pure: it receives occurrences and returns an
auditable quote. Repositories, BFFs, and Stripe adapters do not calculate
tuition.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field

ClassStatus = Literal["scheduled", "completed", "canceled", "makeup", "holiday", "cancelled"]
SnapshotStatus = Literal["OPEN", "CONSUMED", "EXPIRED", "SUPERSEDED"]

#: A date the academy called OFF after the month was already laid out (#671).
#:
#: It is deliberately not the same thing as ``holiday`` (a date that was never
#: part of the schedule) or ``canceled`` (the legacy per-student spelling).
#: A cancelled date stays in the first-month proration DENOMINATOR — the month
#: still costs what it cost, and every family enrolled when it was priced is
#: credited its share through ``ApplyOccurrenceCancellation`` — but it can
#: never appear in the NUMERATOR, because nobody will attend it. Dropping it
#: from both would make each remaining class more expensive for a family
#: enrolling after the cancellation, i.e. charge them more because a class
#: they were never going to attend was called off.
CANCELLED_AFTER_PRICING_STATUS = "cancelled"

#: ``excluded_occurrences`` reason stamped on such a date.
CANCELLED_EXCLUSION_REASON = "CLASS_CANCELLED"

#: The monthly tuition buys this many classes PER WEEKLY MEETING. A session
#: that meets once a week sells 4 classes a month at ``monthly price / 4``,
#: whether the month lays out 4 or 5 dates, so a 5th class is free. A session
#: that meets twice a week sells 8 (``4 * 2``) — see
#: ``billable_classes_per_period``: capping such a session at 4 would charge a
#: joiner with 5 of 8 classes left the whole month.
BILLABLE_CLASSES_PER_MONTH = 4


def weekly_meeting_count(occurrences: list[ClassOccurrence], *, timezone_name: str) -> int:
    """How many times a week this schedule meets: its distinct local weekdays.

    ``days_of_week`` is a list and multi-day sessions are fully supported, so
    the month's class count is ``4-5 * meetings``. Derived from the priced
    occurrences rather than the session document because the policy is pure and
    the occurrence list is what was actually laid out for the period.
    """
    tz = ZoneInfo(timezone_name)
    weekdays = {occurrence.start_at.astimezone(tz).weekday() for occurrence in occurrences}
    return max(len(weekdays), 1)


def billable_classes_per_period(
    occurrences: list[ClassOccurrence],
    *,
    timezone_name: str,
    per_meeting: int = BILLABLE_CLASSES_PER_MONTH,
) -> int:
    """The classes one month of tuition buys for this schedule (the denominator).

    ``4 * weekly meetings``, never more than the month actually lays out: a
    session cannot sell more classes than it schedules, and the weekday count
    of a sparse or irregular month (two dates on two different weekdays) must
    not be read as a twice-weekly cadence.

    The floor stays at ``per_meeting`` for a month with fewer dates than that,
    so a schedule too sparse to price — most importantly a degraded one-date
    synthesis standing in for an unreadable weekly template — charges the
    owner's ``remaining / 4``, never a whole month for a single class.
    """
    per_period = per_meeting * weekly_meeting_count(occurrences, timezone_name=timezone_name)
    if not occurrences:
        return per_period
    return min(per_period, max(len(occurrences), per_meeting))


def first_month_charge_description(
    billable_classes: int,
    denominator: int = BILLABLE_CLASSES_PER_MONTH,
) -> str:
    """Parent-facing description of what a first-month charge buys."""
    extra = "5th class free" if denominator == BILLABLE_CLASSES_PER_MONTH else "extra classes free"
    if billable_classes >= denominator:
        return f"Monthly tuition ({denominator} classes; {extra})"
    return (
        f"{billable_classes} of {denominator} classes — monthly rate covers "
        f"{denominator} classes; any additional class in the month is free."
    )


class BillingPeriod(BaseModel):
    model_config = {"frozen": True}

    label: str = Field(pattern=r"^\d{4}-\d{2}$")
    start_at: datetime
    end_at: datetime
    timezone: str

    @classmethod
    def from_label(cls, label: str, *, timezone_name: str) -> BillingPeriod:
        year, month = (int(part) for part in label.split("-"))
        tz = ZoneInfo(timezone_name)
        start = datetime(year, month, 1, 0, 0, tzinfo=tz)
        if month == 12:
            end = datetime(year + 1, 1, 1, 0, 0, tzinfo=tz)
        else:
            end = datetime(year, month + 1, 1, 0, 0, tzinfo=tz)
        return cls(label=label, start_at=start, end_at=end, timezone=timezone_name)


class ClassOccurrence(BaseModel):
    model_config = {"frozen": True}

    occurrence_id: str
    session_id: str
    start_at: datetime
    end_at: datetime
    status: ClassStatus
    is_billable: bool
    timezone: str


class BillingCalculationSnapshot(BaseModel):
    model_config = {"frozen": True}

    snapshot_id: str | None = None
    parent_snapshot_id: str | None = None
    status: SnapshotStatus = "OPEN"
    calculation_type: str = "FIRST_MONTH_PRORATION"
    monthly_price_cents: int
    discount_cents: int = 0
    billing_period_start: datetime
    billing_period_end: datetime
    billing_period_label: str
    timezone: str
    total_eligible_classes: int
    billable_remaining_classes: int
    #: The classes the charge bought — the denominator of ``proration_ratio``.
    #: ``4 * weekly meetings`` for a first-month quote, the period's whole class
    #: list for a full month. ``None`` on snapshots written before the
    #: four-classes-per-meeting rule; callers fall back to
    #: ``billable_remaining_classes``, which is what those were priced against.
    billable_classes_denominator: int | None = None
    proration_ratio: str
    final_amount_cents: int
    rounding_mode: str = "HALF_UP_FINAL_CENT"
    included_occurrence_ids: list[str]
    excluded_occurrences: dict[str, str]
    policy_version: str = "first-month-proration-v1"
    settings_version: str = "billing-settings-v1"
    schedule_signature: str | None = None
    override_reason: str | None = None
    expires_at: datetime | None = None
    calculated_at: datetime
    calculated_by: str
    #: The class's monthly fee for the month AFTER ``billing_period_label``
    #: (a scheduled plan price change may move it, PR 26). Set on a fresh
    #: registration quote only, never stored (``exclude``); ``None`` means
    #: the same as ``monthly_price_cents``.
    next_monthly_price_cents: int | None = Field(default=None, exclude=True)
    #: The month ``next_monthly_price_cents`` was quoted for, stored on a
    #: registration quote (PR 26): the parent was told that month's price,
    #: so a plan price change cannot be cancelled (or a class moved) under it.
    next_billing_period_label: str | None = None


def schedule_signature(occurrences: list[ClassOccurrence], *, timezone_name: str) -> str:
    tz = ZoneInfo(timezone_name)
    payload = [
        {
            "occurrence_id": occurrence.occurrence_id,
            "status": occurrence.status,
            "start_at": occurrence.start_at.astimezone(tz).isoformat(),
            "is_billable": occurrence.is_billable,
        }
        for occurrence in sorted(occurrences, key=lambda o: o.occurrence_id)
    ]
    body = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class FirstMonthProrationPolicy:
    cutoff_hours: int = 2
    billable_classes_per_month: int = BILLABLE_CLASSES_PER_MONTH

    def quote(
        self,
        *,
        monthly_price_cents: int,
        discount_cents: int,
        period: BillingPeriod,
        occurrences: list[ClassOccurrence],
        billing_start_at: datetime,
        calculated_at: datetime,
        calculated_by: str,
        count_from_billing_start: bool = False,
    ) -> BillingCalculationSnapshot:
        """Price the classes of ``period`` from ``billing_start_at`` on.

        A parent's live checkout quote (the default) also drops classes
        already behind ``calculated_at`` or inside the same-day cutoff: they
        pay only for what is still ahead. An invoice (``count_from_billing_start``)
        counts every class from the join date, whenever it is calculated:
        measured from run time, a Dec 2 joiner billed on Dec 15 paid half the
        month and on Dec 29 nothing (G2).
        """
        eligible = [
            occurrence
            for occurrence in sorted(occurrences, key=lambda o: o.occurrence_id)
            if self._is_eligible(occurrence, period)
        ]
        included: list[str] = []
        excluded: dict[str, str] = {}
        for occurrence in eligible:
            if occurrence.status == CANCELLED_AFTER_PRICING_STATUS:
                # Counted above (it is part of what the month costs), never
                # charged for: the class will not run. See #671.
                excluded[occurrence.occurrence_id] = CANCELLED_EXCLUSION_REASON
                continue
            if occurrence.start_at < billing_start_at:
                excluded[occurrence.occurrence_id] = "BEFORE_BILLING_START"
                continue
            if count_from_billing_start:
                included.append(occurrence.occurrence_id)
                continue
            if occurrence.start_at < calculated_at:
                excluded[occurrence.occurrence_id] = "ELAPSED_BEFORE_ENROLLMENT"
                continue
            seconds_until_class = (occurrence.start_at - calculated_at).total_seconds()
            if seconds_until_class < self.cutoff_hours * 3600:
                excluded[occurrence.occurrence_id] = "SAME_DAY_CUTOFF"
                continue
            included.append(occurrence.occurrence_id)

        total = len(eligible)
        remaining = len(included)
        denominator = billable_classes_per_period(
            eligible,
            timezone_name=period.timezone,
            per_meeting=self.billable_classes_per_month,
        )
        billable = min(remaining, denominator)
        amount = 0
        if total > 0 and billable > 0:
            base_after_discount = max(monthly_price_cents - discount_cents, 0)
            amount = _round_half_up_rational(base_after_discount * billable, denominator)
        ratio = f"{billable}/{denominator}" if total else "0/0"
        return BillingCalculationSnapshot(
            monthly_price_cents=monthly_price_cents,
            discount_cents=discount_cents,
            billing_period_start=period.start_at,
            billing_period_end=period.end_at,
            billing_period_label=period.label,
            timezone=period.timezone,
            total_eligible_classes=total,
            billable_remaining_classes=remaining,
            billable_classes_denominator=denominator,
            proration_ratio=ratio,
            final_amount_cents=amount,
            included_occurrence_ids=included,
            excluded_occurrences=excluded,
            schedule_signature=schedule_signature(eligible, timezone_name=period.timezone),
            calculated_at=calculated_at,
            calculated_by=calculated_by,
        )

    @staticmethod
    def _is_eligible(occurrence: ClassOccurrence, period: BillingPeriod) -> bool:
        return is_eligible_class(occurrence, period)


def is_eligible_class(occurrence: ClassOccurrence, period: BillingPeriod) -> bool:
    """Whether ``occurrence`` counts toward ``period``'s first-month denominator."""
    local_start = occurrence.start_at.astimezone(ZoneInfo(period.timezone))
    if not (period.start_at <= local_start < period.end_at):
        return False
    if occurrence.status == CANCELLED_AFTER_PRICING_STATUS:
        # In the denominator despite ``is_billable=False``: the month was
        # priced with this date in it (#671).
        return True
    return occurrence.is_billable and occurrence.status in {"scheduled", "completed", "makeup"}


def snapshot_charge_denominator(snapshot: BillingCalculationSnapshot) -> int:
    """The classes ``final_amount_cents`` bought — the credit/refund divisor.

    Falls back to ``billable_remaining_classes`` for snapshots written before
    the four-classes-per-meeting rule, which is exactly what those were priced
    against, so an old snapshot keeps crediting at the rate it charged.
    """
    denominator = snapshot.billable_classes_denominator
    if denominator is None or denominator <= 0:
        return snapshot.billable_remaining_classes
    return denominator


def snapshot_classes_charged(snapshot: BillingCalculationSnapshot) -> int:
    """How many of the paid classes this snapshot actually charged for."""
    return min(snapshot.billable_remaining_classes, snapshot_charge_denominator(snapshot))


def unused_paid_classes(
    *,
    billable_remaining_classes: int,
    billable_classes_denominator: int | None,
    scheduled_unused: int,
) -> tuple[int, int]:
    """``(paid_classes, unused)`` — the one consumed-first rule (#729).

    ``scheduled_unused`` is how many of the classes the charge covered are
    still to come at the cutoff. Classes already consumed come out of the PAID
    ones FIRST, so what is left to give back is ``paid - consumed``: a 5-date
    month sells 4 classes, and a family who attended two has two paid classes
    left, not three. Every credit path — early withdrawal, class cancellation
    and the from-side of a mid-period move — must divide by the same
    ``paid_classes`` and credit the same ``unused``, or the same family gets a
    different number back depending on which button the admin pressed.

    ``billable_classes_denominator`` is ``None`` on snapshots written before
    the four-classes-per-weekly-meeting rule; those were priced against
    ``billable_remaining_classes``, so they keep crediting at the rate they
    charged.
    """
    denominator = billable_classes_denominator
    if denominator is None or denominator <= 0:
        denominator = billable_remaining_classes
    paid = max(min(billable_remaining_classes, denominator), 0)
    consumed = max(billable_remaining_classes - max(scheduled_unused, 0), 0)
    return paid, max(paid - consumed, 0)


def _round_half_up_rational(numerator: int, denominator: int) -> int:
    if denominator <= 0:
        return 0
    quotient, remainder = divmod(numerator, denominator)
    return quotient + (1 if remainder * 2 >= denominator else 0)


# ---------------------------------------------------------------------------
# Mid-period move between sessions (issue #669).
# ---------------------------------------------------------------------------


#: ``source_type`` stamped on a move adjustment invoice and on every
#: ``move_proration`` line. Lives in the domain because the monthly generator's
#: invoice lookup has to be able to exclude adjustments without importing an
#: application use case.
MOVE_SOURCE_TYPE = "MOVE_PRORATION"


class MoveProrationQuote(BaseModel):
    """Price delta owed (positive) or owed back (negative) for the rest of a period.

    Each side is the session's monthly price NET of the enrollment's active
    recurring tuition discount, scaled by the share of its billable occurrences
    that start at or after ``effective_at``: ``(price - discount) * remaining /
    total`` rounded half-up on the final cent, the same rounding
    ``FirstMonthProrationPolicy`` uses. Pricing net of the discount is what
    keeps the delta consistent with the invoice it lands on, which the monthly
    generator built net of the same policy (issue #669 review).
    ``delta_cents`` is ``to_share_cents - from_share_cents``; the family
    already paid (or owes) the from-session's full month, so only the
    difference moves.

    The from-side is a CREDIT of tuition already charged, so when the period's
    charge is known (``from_paid``) it is valued consumed-first against what
    that charge bought — the same rule early withdrawal and class cancellation
    use — rather than from the schedule alone, which cannot see how many of
    the paid classes the family already took (#729).
    """

    model_config = {"frozen": True}

    billing_period_label: str
    from_session_id: str
    to_session_id: str
    from_price_cents: int
    to_price_cents: int
    from_discount_cents: int = 0
    to_discount_cents: int = 0
    from_total_classes: int
    from_remaining_classes: int
    to_total_classes: int
    to_remaining_classes: int
    from_share_cents: int
    to_share_cents: int
    delta_cents: int
    policy_version: str = "move-proration-v4"


@dataclass(frozen=True)
class PaidPeriodCharge:
    """What the family was charged for the from-session's period, and how much
    of it is still unused at the move's cutoff (#729).

    Supplied by the application layer from the period's billing snapshot. The
    from-side of a move is a CREDIT of tuition already charged, so it has to be
    valued the way the other two credit paths value one — consumed-first
    against the classes the charge bought (see ``unused_paid_classes``) — and
    not from the forward-looking schedule, which cannot see what was consumed.
    """

    charge_cents: int
    paid_classes: int
    unused_classes: int

    @property
    def credit_cents(self) -> int:
        """``charge * unused / paid``, half-up on the final cent."""
        if self.charge_cents <= 0 or self.paid_classes <= 0 or self.unused_classes <= 0:
            return 0
        unused = min(self.unused_classes, self.paid_classes)
        return _round_half_up_rational(self.charge_cents * unused, self.paid_classes)


def remaining_share_cents(
    *,
    monthly_price_cents: int,
    period: BillingPeriod,
    occurrences: list[ClassOccurrence],
    effective_at: datetime,
    discount_cents: int = 0,
) -> tuple[int, int, int]:
    """``(share_cents, remaining, total)`` for the classes from ``effective_at`` on.

    ``total`` counts every billable occurrence of the period (the classes the
    monthly price buys); ``remaining`` counts those starting at or after
    ``effective_at``. ``discount_cents`` is the enrollment's recurring tuition
    discount expressed at monthly scale and is subtracted BEFORE prorating, the
    way ``FirstMonthProrationPolicy.quote`` does, so a discounted family's move
    delta matches the discounted invoice it lands on. An empty schedule yields
    ``(0, 0, 0)`` — callers must treat a ``total`` of 0 as "schedule unknown"
    rather than "nothing left to bill" (issue #669 review).

    The share is priced at the SAME per-class rate as a first-month quote —
    ``net_price * min(remaining, 4 * weekly meetings) / (4 * weekly meetings)``
    — not ``remaining / total``. The two agree in every month whose class count
    is at or below the cap; where they differ (a 5-class week, a family with
    more classes left than the month sold), dividing by ``total`` would price
    the move against a per-class rate the family was never charged and leave
    the enrollment under- or over-paid after the move.
    """
    eligible = [
        occurrence
        for occurrence in occurrences
        if FirstMonthProrationPolicy._is_eligible(occurrence, period)
    ]
    total = len(eligible)
    remaining = sum(1 for occurrence in eligible if occurrence.start_at >= effective_at)
    net_price = max(monthly_price_cents - max(discount_cents, 0), 0)
    if total == 0 or remaining == 0 or net_price <= 0:
        return 0, remaining, total
    denominator = billable_classes_per_period(eligible, timezone_name=period.timezone)
    billable = min(remaining, denominator)
    return _round_half_up_rational(net_price * billable, denominator), remaining, total


def quote_move_proration(
    *,
    period: BillingPeriod,
    from_session_id: str,
    to_session_id: str,
    from_price_cents: int,
    to_price_cents: int,
    from_occurrences: list[ClassOccurrence],
    to_occurrences: list[ClassOccurrence],
    effective_at: datetime,
    from_discount_cents: int = 0,
    to_discount_cents: int = 0,
    from_paid: PaidPeriodCharge | None = None,
) -> MoveProrationQuote:
    """``from_paid`` is what the period's charge actually bought on the
    from-session. When it is known the from-side is credited consumed-first
    against it (#729); without it — no snapshot for the period, so no paid
    amount to reconcile against — the forward-looking share stands."""
    from_share, from_remaining, from_total = remaining_share_cents(
        monthly_price_cents=from_price_cents,
        period=period,
        occurrences=from_occurrences,
        effective_at=effective_at,
        discount_cents=from_discount_cents,
    )
    to_share, to_remaining, to_total = remaining_share_cents(
        monthly_price_cents=to_price_cents,
        period=period,
        occurrences=to_occurrences,
        effective_at=effective_at,
        discount_cents=to_discount_cents,
    )
    if from_paid is not None and from_total > 0:
        from_share = from_paid.credit_cents
    return MoveProrationQuote(
        billing_period_label=period.label,
        from_session_id=from_session_id,
        to_session_id=to_session_id,
        from_price_cents=from_price_cents,
        to_price_cents=to_price_cents,
        from_discount_cents=from_discount_cents,
        to_discount_cents=to_discount_cents,
        from_total_classes=from_total,
        from_remaining_classes=from_remaining,
        to_total_classes=to_total,
        to_remaining_classes=to_remaining,
        from_share_cents=from_share,
        to_share_cents=to_share,
        delta_cents=to_share - from_share,
    )
