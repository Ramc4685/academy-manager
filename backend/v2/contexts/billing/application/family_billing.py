"""Pure rules for the admin Family billing view.

Spec: ``docs/superpowers/specs/2026-09-05-family-billing-design.md`` §3.3 (autopay
state), §3.4 (actions), §4 (timeline). No Mongo, no clock: the infrastructure read
model gathers :class:`FamilyFacts` in a fixed number of batched queries and calls
:func:`build_family_billing_view`; the interface layer strips owner-only actions
for non-owners with :func:`strip_owner_actions` and serialises the dict.

Chargeability is never re-derived here — it comes from :mod:`autopay_eligibility`,
the predicates the dunning worker runs.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, tzinfo
from typing import Any
from zoneinfo import ZoneInfo

from backend.v2.contexts.billing.application.autopay_eligibility import (
    AUTOPAY_ACTIVE_STATUS,
    CHARGEABLE_INVOICE_STATUSES,
    Eligibility,
    autopay_eligibility,
)
from backend.v2.contexts.billing.application.family_money import (
    open_balance,
    registration_state,
)
from backend.v2.contexts.billing.domain.ledger import charge_date
from backend.v2.shared.comms.email_theme import format_money

TIMELINE_CAP = 200

#: Billing-tab actions hidden from non-owners: every money-moving action
#: (staff tiers, roadmap 2026-09-22 section 6 item 2). ``charge_card`` joined
#: in #928; ``record_payment`` stays open to billing staff.
OWNER_ONLY_ACTIONS: frozenset[str] = frozenset(
    {"void", "refund", "discount_once", "recurring_discount", "charge_card"}
)

# Charge-outcome attempt statuses that mean "the charge did not take money".
FAILURE_ATTEMPT_STATUSES: frozenset[str] = frozenset(
    {"failed", "declined", "requires_action", "error", "canceled", "cancelled"}
)

_PAUSED = "paused"
AUTOPAY_NOTICE_KIND = "autopay_notice"
#: Terminal ("dead") enrollment statuses, in BOTH the legacy and #699
#: canonical spellings ("withdrawn"->"dropped", "cancelled"->"deleted").
#: Billing cannot import contexts.enrollment.domain.models.canonical_status
#: (Rule 5, no cross-context imports — enforced by
#: tests/structural/test_layering.py::test_no_cross_context_imports), so the
#: dual-spelling set is duplicated here rather than normalized through a
#: shared function. Before this widened, a dropped/deleted enrollment
#: written by #699-migrated code read as neither "cancelled" nor "withdrawn"
#: and therefore counted as LIVE here — the family billing page kept billing
#: (and computing autopay eligibility for) a child who had actually left.
_CANCELLED_ENROLLMENT_STATUSES: frozenset[str] = frozenset(
    {"cancelled", "deleted", "withdrawn", "dropped"}
)
#: Issue #697's "held" (keeps the seat, unlike "paused") plus
#: "reclaim_pending" (the transient in-flight state between a reclaim claim
#: and its finalize() — the row is still the family's, mid-handover, not yet
#: dropped). Billing cannot import contexts.enrollment.domain.models.SEAT_HOLDING
#: (Rule 5, no cross-context imports), so this is duplicated here rather than
#: normalized through a shared function, same reasoning as
#: _CANCELLED_ENROLLMENT_STATUSES above. Before this existed, a held row
#: landed in none of active/paused/cancelled and silently under-reported the
#: family's enrollment_counts.
_HELD_ENROLLMENT_STATUSES: frozenset[str] = frozenset({"held", "reclaim_pending"})
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_EPOCH = datetime.min.replace(tzinfo=UTC)


# --------------------------------------------------------------------------- facts


class FamilyBillingUnavailable(RuntimeError):
    """A primary source (parent, students, invoices) could not be read."""


@dataclass(frozen=True)
class ParentFacts:
    parent_id: str
    name: str | None
    email: str | None
    phone: str | None


@dataclass(frozen=True)
class EnrollmentFacts:
    enrollment_id: str
    student_id: str
    session_id: str | None
    session_title: str | None
    schedule: str | None
    status: str
    monthly_price_cents: int | None
    override_price_cents: int | None
    autopay_status: str | None
    recurring_discount: dict[str, Any] | None
    resume_on: date | None
    #: What the class is actually billed per month, read the way the monthly
    #: invoice does (Settings overhaul PR 11b display fix). Display only:
    #: ``monthly_price_cents`` above is unchanged because the manual invoice
    #: dialog pre-fills from it.
    class_fee_cents: int | None = None
    #: "Not billed" (billing_type outside the invoiced types): attends, never
    #: invoiced, out of every headcount. Reason/note when an admin set it.
    not_billed: bool = False
    not_billed_reason: str | None = None
    not_billed_note: str | None = None
    #: When the child joined (``enrolled_at``, else the row's ``created_at``),
    #: billing started, the class ended, and a scheduled end-of-period drop
    #: takes effect. Instants; the view shows them as academy-local days.
    enrolled_at: datetime | None = None
    billing_start_at: datetime | None = None
    ended_at: datetime | None = None
    leaving_at: datetime | None = None


@dataclass(frozen=True)
class StudentFacts:
    student_id: str
    name: str
    status: str | None
    enrollments: tuple[EnrollmentFacts, ...]


@dataclass(frozen=True)
class AllocationFacts:
    payment_id: str
    amount_cents: int
    method: str | None
    paid_at: datetime | None
    stripe_payment_intent_id: str | None
    #: The WHOLE payment's cumulative refund (#929), not this allocation's share:
    #: one payment can settle many invoices and Stripe refunds the payment.
    payment_refunded_cents: int = 0


@dataclass(frozen=True)
class CreditFacts:
    credit_id: str
    amount_cents: int


@dataclass(frozen=True)
class FamilyCreditFacts:
    """One account credit the family holds or held (#1207): what, why, who, where it went."""

    credit_id: str
    type: str
    status: str
    amount_cents: int
    remaining_amount_cents: int
    reason: str
    created_at: datetime | None
    approved_by_name: str | None
    #: Invoice numbers (or ids) the credit was spent on, oldest first.
    applied_invoices: tuple[str, ...] = ()


@dataclass(frozen=True)
class ManualPaymentFacts:
    """A live, non-Stripe ledger payment that settled one of this family's invoices.

    Listed so an owner can void one recorded by mistake. ``credit_*`` are the
    OVERPAYMENT credits its allocations minted; once any of that credit has
    been spent the void is refused (the reversal cannot take it back).
    """

    payment_id: str
    method: str | None
    amount_cents: int
    paid_at: datetime | None
    #: (invoice_id, cents) per allocation that moved money; the $0
    #: overpayment row a credit hangs off is left out.
    allocations: tuple[tuple[str, int], ...]
    credit_cents: int
    credit_spent_cents: int
    #: A pre-0130 allocation with no idempotency key: void refuses those too.
    has_legacy_allocation: bool = False


@dataclass(frozen=True)
class InvoiceFacts:
    invoice_id: str
    invoice_number: str | None
    period: str
    student_id: str | None
    student_name: str | None
    enrollment_id: str | None
    status: str
    total_cents: int
    balance_due_cents: int
    due_date: date | None
    created_at: datetime | None
    paid_at: datetime | None
    voided_at: datetime | None
    void_reason: str | None
    delivery_status: str
    last_sent_at: datetime | None
    autopay_status: str | None  # the enrollment's autopay status (labels the send)
    allocations: tuple[AllocationFacts, ...]
    credits: tuple[CreditFacts, ...]
    #: What the send actually was, stamped at send time (#692):
    #: "invoice_email" | "autopay_notice". None for sends that pre-date the
    #: field, which fall back to ``autopay_status`` — the drifting guess.
    delivery_kind: str | None = None
    #: Cumulative refunds against this invoice (#929). Written by the admin
    #: refund route and by the Stripe ``charge.refunded`` webhook, so a refund
    #: made in the Stripe dashboard (no audit row) is counted here too.
    refunded_cents: int = 0
    #: Autopay charge stamp (L8); None charges on the due date.
    autopay_charge_date: date | None = None


@dataclass(frozen=True)
class AttemptFacts:
    attempt_id: str
    invoice_id: str
    status: str
    failure_message: str | None
    amount_cents: int
    created_at: datetime | None


@dataclass(frozen=True)
class DunningFacts:
    invoice_id: str
    status: str | None
    attempt_count: int
    autopay_disabled_at: datetime | None
    last_notification_at: datetime | None


@dataclass(frozen=True)
class AuditFacts:
    audit_id: str
    action: str
    actor_id: str
    at: datetime
    invoice_id: str | None
    payment_id: str | None
    reason: str | None
    before: dict[str, Any] | None
    after: dict[str, Any] | None


@dataclass(frozen=True)
class EventFacts:
    event_id: str
    event_type: str
    enrollment_id: str
    student_name: str | None
    occurred_at: datetime
    actor_id: str | None
    reason: str | None
    effective_at: datetime | None
    #: The event's recorded intent, e.g. a pause's ``resume_on``/``review_on``.
    metadata: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class CustomerFacts:
    has_card: bool | None  # None = lookup failed (unknown)
    card_last4: str | None
    card_label: str | None
    last_invited_at: datetime | None
    has_login_account: bool


@dataclass(frozen=True)
class EmailDeliveryFacts:
    """What the provider knows about this family's address (#778).

    Sourced from the suppression list (#556), which has recorded hard bounces
    and spam complaints since it was built but had no admin-facing surface:
    a dead address was invoiced, dunned and eventually dropped in silence.

    Deliberately flat and provider-agnostic — the billing context never
    imports communications; the read model translates one ``EmailSuppression``
    into this and nothing else crosses the boundary.
    """

    email: str | None
    reason: str | None
    since: datetime | None

    @property
    def undeliverable(self) -> bool:
        return bool(self.reason and self.since)


@dataclass(frozen=True)
class FamilyFacts:
    parent: ParentFacts
    students: tuple[StudentFacts, ...]
    invoices: tuple[InvoiceFacts, ...]  # newest first
    attempts: tuple[AttemptFacts, ...]
    dunning: tuple[DunningFacts, ...]
    audit: tuple[AuditFacts, ...]
    events: tuple[EventFacts, ...]
    customer: CustomerFacts
    available_credit_cents: int
    connected_account_ready: bool | None
    warnings: tuple[str, ...]
    #: Defaults to None so every existing caller/test keeps working, and so a
    #: suppression-lookup failure degrades to "no known problem" rather than
    #: taking the whole family page down (the #748 503 pattern).
    email_delivery: EmailDeliveryFacts | None = None
    manual_payments: tuple[ManualPaymentFacts, ...] = ()
    credits: tuple[FamilyCreditFacts, ...] = ()


# --------------------------------------------------------------------------- helpers


def _iso(value: date | datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _sent_as_notice(inv: InvoiceFacts) -> bool:
    """Was the parent sent an autopay notice rather than a pay-link email?

    The kind persisted at send time wins (#692). Only a send that pre-dates
    that field falls back to the enrollment's *current* autopay status, which
    relabels old sends every time a family turns autopay on or off.
    """
    if inv.delivery_kind is not None:
        return inv.delivery_kind == AUTOPAY_NOTICE_KIND
    return inv.autopay_status == AUTOPAY_ACTIVE_STATUS


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _local_day(value: date | datetime | None, zone: tzinfo) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return _as_utc(value).astimezone(zone).date()
    return value


def _money(cents: int) -> str:
    # The timeline's short form: "$60", "$60.50", "$1,200" (USD is locked).
    return format_money(cents, "USD", drop_zero_cents=True)


def _period_label(period: str) -> str:
    try:
        year, month = period.split("-")
        return f"{_MONTHS[int(month) - 1]} {year}"
    except (ValueError, IndexError):
        return period


def _day_label(value: date | datetime | None, zone: tzinfo) -> str | None:
    day = _local_day(value, zone)
    if day is None:
        return None
    return f"{_MONTHS[day.month - 1]} {day.day}"


def _method_label(method: str | None, card_last4: str | None = None) -> str:
    if method in (None, "", "card", "stripe") and card_last4:
        return f"card ••{card_last4}"
    return (method or "payment").replace("_", " ")


def _live(enrollments: Iterable[EnrollmentFacts]) -> list[EnrollmentFacts]:
    return [e for e in enrollments if e.status not in _CANCELLED_ENROLLMENT_STATUSES]


def _all_enrollments(facts: FamilyFacts) -> list[EnrollmentFacts]:
    return [e for s in facts.students for e in s.enrollments]


def _stripe_paid_cents(inv: InvoiceFacts) -> int:
    return sum(a.amount_cents for a in inv.allocations if a.stripe_payment_intent_id)


def _refundable_cents(inv: InvoiceFacts) -> int:
    """Card money on this invoice not yet given back (#929)."""
    return max(_stripe_paid_cents(inv) - inv.refunded_cents, 0)


def _paid_cents(inv: InvoiceFacts) -> int:
    # Invoices settled before payment_allocations existed carry no rows; report
    # total - balance (spec §3.2, flagged ``settlement_unlinked`` on the row).
    if inv.status == "paid" and not inv.allocations:
        return inv.total_cents - inv.balance_due_cents
    return sum(a.amount_cents for a in inv.allocations)


def _net_paid_cents(inv: InvoiceFacts) -> int:
    return max(_paid_cents(inv) - inv.refunded_cents, 0)


# --------------------------------------------------------------------------- rules


def autopay_state(enrollments: Iterable[EnrollmentFacts]) -> str:
    """Spec §3.3 over the parent's non-cancelled enrollments."""
    statuses = [e.autopay_status for e in _live(enrollments)]
    active = sum(1 for s in statuses if s == AUTOPAY_ACTIVE_STATUS)
    if statuses and active == len(statuses):
        return "on"
    if active:
        return "partial"
    if any(s == _PAUSED for s in statuses):
        return "off"
    return "needs_consent"


def invoice_actions(inv: InvoiceFacts, *, eligibility: Eligibility) -> list[str]:
    """Spec §3.4 per-invoice table. Order is the button order on the page."""
    if inv.status == "draft":
        # A draft is the manual-invoicing working state: it is sent (draft →
        # open, which is what mails the parent) or abandoned. Nothing is owed
        # on it yet, so no payment/charge action applies.
        return ["send", "void"]
    actions: list[str] = []
    if inv.status in CHARGEABLE_INVOICE_STATUSES:
        actions.append("send")
        if inv.balance_due_cents > 0:
            actions.append("record_payment")
            if eligibility.eligible:
                actions.append("charge_card")
        if not inv.allocations:
            actions.append("void")
    if inv.status in {"paid", "partially_paid"} and _refundable_cents(inv) > 0:
        actions.append("refund")
    if inv.status == "open" and inv.balance_due_cents > 0:
        actions.append("discount_once")
    return actions


def family_actions(
    *, state: str, has_card: bool | None, invoices: Sequence[InvoiceFacts]
) -> list[str]:
    actions: list[str] = []
    if not has_card:
        actions.append("send_invite")
    if state in {"off", "partial"}:
        actions.append("autopay_on")
    if state in {"on", "partial"}:
        actions.append("autopay_off")
    open_invoices = [i for i in invoices if i.status in CHARGEABLE_INVOICE_STATUSES]
    if open_invoices:
        actions.append("send_invoice")
    if any(i.balance_due_cents > 0 for i in open_invoices):
        actions.append("record_payment")
    return actions


def _is_unsent_draft(inv: dict[str, Any]) -> bool:
    """A draft nobody has been sent yet — the manual-invoicing working state.

    ``send`` finalizes a draft into ``open``, so in practice a draft never
    carries a ``last_sent_at``; the check is belt and braces so a row that
    somehow did would not be treated as fresh.
    """
    delivery = inv.get("delivery") or {}
    return inv.get("status") == "draft" and delivery.get("last_sent_at") is None


def _visible_invoice_actions(inv: dict[str, Any]) -> list[str]:
    # #726: a plain admin can create a draft (Create invoice / Bill this
    # month are both admin routes), so a plain admin must be able to discard
    # one — otherwise the draft blocks that month's generator until the owner
    # logs in. Matches `ensure_owner_for_invoice_void` on the write side.
    hidden = OWNER_ONLY_ACTIONS - {"void"} if _is_unsent_draft(inv) else OWNER_ONLY_ACTIONS
    return [a for a in inv["actions"] if a not in hidden]


def strip_owner_actions(view: dict[str, Any]) -> dict[str, Any]:
    """Remove owner-only actions for a non-owner caller (interface layer)."""
    out = dict(view)
    out["invoices"] = [
        {**inv, "actions": _visible_invoice_actions(inv)} for inv in view["invoices"]
    ]
    out["students"] = [
        {
            **student,
            "enrollments": [
                {**e, "actions": [a for a in e["actions"] if a not in OWNER_ONLY_ACTIONS]}
                for e in student["enrollments"]
            ],
        }
        for student in view["students"]
    ]
    out["actions"] = [a for a in view["actions"] if a not in OWNER_ONLY_ACTIONS]
    return out


# --------------------------------------------------------------------------- timeline


def _entry(
    *,
    at: datetime,
    kind: str,
    code: str,
    summary: str,
    invoice_id: str | None = None,
    enrollment_id: str | None = None,
    student_name: str | None = None,
    actor_id: str | None = None,
    reason: str | None = None,
    amount_cents: int | None = None,
    invoice_ids: list[str] | None = None,
    refunded_cents: int | None = None,
) -> dict[str, Any]:
    return {
        "at": _as_utc(at),
        "kind": kind,
        "code": code,
        "summary": summary,
        "invoice_id": invoice_id,
        "invoice_ids": invoice_ids or ([invoice_id] if invoice_id else []),
        "enrollment_id": enrollment_id,
        "student_name": student_name,
        "actor_id": actor_id,
        "reason": reason,
        "amount_cents": amount_cents,
        # #929: on a payment entry, how much of that payment went back.
        "refunded_cents": refunded_cents,
        "muted": kind == "comms",
    }


_AUDIT_SUMMARIES: dict[str, str] = {
    "manual_payment_recorded": "Payment recorded by admin",
    "refund_issued": "Refund issued",
    "admin_charge_initiated": "Card charged by admin",
    "autopay_resumed": "Autopay turned on",
    "autopay_paused": "Autopay turned off",
    "invoice_voided": "Invoice voided by admin",
    "invoice_hand_billed": "Invoice created by admin",
    "invoice_hand_created": "Invoice created by admin",
    "invoice_line_added": "Charge added to invoice",
    "invoice_line_removed": "Charge removed from invoice",
    "discount_set": "Discount set",
    "discount_removed": "Discount removed",
    "platform_fallback_toggled": "Charge routing changed",
    "invoice_schedule_changed": "Invoice schedule changed",
    "late_fee_applied": "Late fee added automatically",
}

#: Every value backend.v2.contexts.enrollment.domain.events.EnrollmentLifecycleEventType
#: can take must have an entry here or it renders as its raw event_type in
#: the family timeline instead of admin-readable text. Billing cannot import
#: that Literal directly (Rule 5, no cross-context imports), so
#: tests/unit/test_family_billing_event_summaries.py hardcodes the same
#: type's members and asserts coverage against them — update both together.
_EVENT_SUMMARIES: dict[str, str] = {
    "created": "enrolled",
    "paused": "paused",
    "resumed": "resumed",
    "cancelled": "cancelled",
    "removed": "removed",
    "withdrawn": "withdrawn",
    "dropped": "dropped",
    "deleted": "deleted",
    "moved": "moved to another class",
    "promoted": "promoted from waitlist",
    "waitlisted": "waitlisted",
    "occurrence_cancelled": "class cancelled for one occurrence",
    "cancellation_scheduled": "cancellation scheduled for end of period",
    # Issue #697: hold lifecycle.
    "held": "put on hold",
    "returned": "returned from hold",
    "hold_reclaimed": "hold ended — seat given to another family",
    "hold_expired": "hold expired",
    "hold_reclaim_orphaned": "hold reclaim needs review",
}


def _invoice_entries(facts: FamilyFacts) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for inv in facts.invoices:
        label = _period_label(inv.period)
        who = f" · {inv.student_name}" if inv.student_name else ""
        if inv.created_at is not None:
            entries.append(
                _entry(
                    at=inv.created_at,
                    kind="money",
                    code="invoice_generated",
                    summary=f"{label} invoice generated{who} · {_money(inv.total_cents)}",
                    invoice_id=inv.invoice_id,
                    student_name=inv.student_name,
                    amount_cents=inv.total_cents,
                )
            )
        if inv.voided_at is not None:
            why = f" · {inv.void_reason}" if inv.void_reason else ""
            entries.append(
                _entry(
                    at=inv.voided_at,
                    kind="money",
                    code="invoice_voided",
                    summary=f"{label} invoice voided{who}{why}",
                    invoice_id=inv.invoice_id,
                    student_name=inv.student_name,
                    reason=inv.void_reason,
                )
            )
        if inv.last_sent_at is not None:
            notice = _sent_as_notice(inv)
            entries.append(
                _entry(
                    at=inv.last_sent_at,
                    kind="comms",
                    code="autopay_notice_emailed" if notice else "invoice_emailed",
                    summary=(
                        f"Autopay notice emailed · {label}{who}"
                        if notice
                        else f"{label} invoice emailed{who}"
                    ),
                    invoice_id=inv.invoice_id,
                    student_name=inv.student_name,
                )
            )
    return entries


def _payment_entries(facts: FamilyFacts) -> list[dict[str, Any]]:
    """One entry per payment, listing every invoice it settled (PR #645 invariant)."""
    payments: dict[str, dict[str, Any]] = {}
    for inv in facts.invoices:
        for alloc in inv.allocations:
            slot = payments.setdefault(
                alloc.payment_id,
                {
                    "amount_cents": 0,
                    "invoice_ids": [],
                    "method": alloc.method,
                    "paid_at": alloc.paid_at,
                },
            )
            slot["amount_cents"] += alloc.amount_cents
            if inv.invoice_id not in slot["invoice_ids"]:
                # Two allocations of one payment to one invoice list it once.
                slot["invoice_ids"].append(inv.invoice_id)
            if slot["paid_at"] is None:
                slot["paid_at"] = alloc.paid_at
    refunds = _payment_refunds(facts)
    entries: list[dict[str, Any]] = []
    for payment_id, slot in payments.items():
        if slot["paid_at"] is None:
            continue
        method = _method_label(slot["method"], facts.customer.card_last4)
        refunded = refunds.get(payment_id, 0)
        tail = f" · {_money(refunded)} refunded" if refunded > 0 else ""
        entries.append(
            _entry(
                at=slot["paid_at"],
                kind="money",
                code="payment_received",
                summary=f"{_money(slot['amount_cents'])} received · {method}{tail}",
                invoice_ids=sorted(slot["invoice_ids"]),
                amount_cents=slot["amount_cents"],
                refunded_cents=refunded,
                reason=payment_id,
            )
        )
    return entries


def _attempt_entries(facts: FamilyFacts) -> list[dict[str, Any]]:
    invoice_by_id = {inv.invoice_id: inv for inv in facts.invoices}
    failed_by_invoice: dict[str, int] = {}
    entries: list[dict[str, Any]] = []
    ordered = sorted(
        facts.attempts,
        key=lambda a: (_as_utc(a.created_at) if a.created_at else _EPOCH, a.attempt_id),
    )
    for attempt in ordered:
        if attempt.status not in FAILURE_ATTEMPT_STATUSES or attempt.created_at is None:
            continue
        n = failed_by_invoice.get(attempt.invoice_id, 0) + 1
        failed_by_invoice[attempt.invoice_id] = n
        inv = invoice_by_id.get(attempt.invoice_id)
        detail = f" · {attempt.failure_message}" if attempt.failure_message else ""
        entries.append(
            _entry(
                at=attempt.created_at,
                kind="money",
                code="charge_failed",
                summary=f"Card declined · {_money(attempt.amount_cents)} · attempt {n}{detail}",
                invoice_id=attempt.invoice_id,
                student_name=inv.student_name if inv else None,
                amount_cents=attempt.amount_cents,
            )
        )
    return entries


def _dunning_entries(facts: FamilyFacts) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for d in facts.dunning:
        if d.autopay_disabled_at is not None:
            entries.append(
                _entry(
                    at=d.autopay_disabled_at,
                    kind="money",
                    code="autopay_disabled_by_ladder",
                    summary=f"Autopay disabled after {d.attempt_count} failed attempts",
                    invoice_id=d.invoice_id,
                )
            )
        if d.last_notification_at is not None:
            entries.append(
                _entry(
                    at=d.last_notification_at,
                    kind="comms",
                    code="failure_notice_emailed",
                    summary="Payment failure notice emailed",
                    invoice_id=d.invoice_id,
                )
            )
    return entries


def _refund_amount(a: AuditFacts) -> int | None:
    """What THIS refund gave back (#929).

    The audit row stores the invoice's cumulative ``refunded_cents`` before and
    after, so the event's own amount is the difference on the same row, never
    ``after`` alone (a second partial refund would show the running total).
    """
    if a.action != "refund_issued":
        return None
    after = (a.after or {}).get("refunded_cents")
    if after is None:
        return None
    try:
        delta = int(after) - int((a.before or {}).get("refunded_cents") or 0)
    except (TypeError, ValueError):
        return None
    return delta if delta > 0 else None


def _payment_refunds(facts: FamilyFacts) -> dict[str, int]:
    """Each payment's cumulative refund: the best lower bound we hold (#929).

    Three records each undercount in a known way, so the largest wins and none
    are added: the payment stores (a Stripe-dashboard refund lands there, but
    the admin route's payment write can miss the store this view reads when a
    legacy ``payments`` row shadows the ledger row), and the sum of this
    payment's ``refund_issued`` audit deltas (exact for refunds issued here,
    blind to the Stripe dashboard).
    """
    out: dict[str, int] = {}
    for inv in facts.invoices:
        for alloc in inv.allocations:
            out[alloc.payment_id] = max(out.get(alloc.payment_id, 0), alloc.payment_refunded_cents)
    audited: dict[str, int] = {}
    for a in facts.audit:
        amount = _refund_amount(a)
        if amount is not None and a.payment_id:
            audited[a.payment_id] = audited.get(a.payment_id, 0) + amount
    for pid, total in audited.items():
        if pid in out:
            out[pid] = max(out[pid], total)
    return out


def _audit_entries(facts: FamilyFacts) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for a in facts.audit:
        base = _AUDIT_SUMMARIES.get(a.action, a.action.replace("_", " ").capitalize())
        if a.action == "invoice_line_added" and int((a.after or {}).get("amount_cents") or 0) < 0:
            base = "Discount added to invoice"  # a negative adjustment is not a charge (#1035)
        amount = _refund_amount(a)
        how_much = f" · {_money(amount)}" if amount is not None else ""
        why = f" · {a.reason}" if a.reason else ""
        entries.append(
            _entry(
                at=a.at,
                kind="admin",
                code=f"audit:{a.action}",
                summary=f"{base}{how_much}{why}",
                invoice_id=a.invoice_id,
                actor_id=a.actor_id,
                reason=a.reason,
                amount_cents=amount,
            )
        )
    return entries


def _pause_tail(ev: EventFacts, zone: tzinfo) -> str:
    """#1052: "resumes" only for a scheduled return; a review pause names its review.

    The dates are calendar dates as the admin picked them, never the event's
    own timestamp; the year is shown when it differs from the event's
    academy-local year.
    """
    event_year = _as_utc(ev.occurred_at).astimezone(zone).year
    for key, verb in (("resume_on", "resumes"), ("review_on", "review")):
        raw = ev.metadata.get(key)
        try:
            day = date.fromisoformat(raw) if raw else None
        except ValueError:
            day = None
        if day is not None:
            year = f", {day.year}" if day.year != event_year else ""
            return f"{verb} {_MONTHS[day.month - 1]} {day.day}{year}"
    return "review required"


def _event_entries(facts: FamilyFacts, zone: tzinfo) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for ev in facts.events:
        verb = _EVENT_SUMMARIES.get(ev.event_type, ev.event_type)
        who = ev.student_name or "Student"
        tail = ""
        if ev.event_type == "paused":
            tail = f" · {_pause_tail(ev, zone)}"
        elif ev.reason:
            tail = f" · {ev.reason}"
        entries.append(
            _entry(
                at=ev.occurred_at,
                kind="lifecycle",
                code=f"enrollment:{ev.event_type}",
                summary=f"{who} {verb}{tail}",
                enrollment_id=ev.enrollment_id,
                student_name=ev.student_name,
                actor_id=ev.actor_id,
                reason=ev.reason,
            )
        )
    return entries


_UNDELIVERABLE_SUMMARIES: dict[str, str] = {
    "hard_bounce": "Email to {email} bounced — nothing reaches this address",
    "complaint": "{email} marked our email as spam — digests and news are blocked",
    "manual": "{email} was put on the do-not-email list",
}


def _email_delivery_entries(facts: FamilyFacts) -> list[dict[str, Any]]:
    """One entry, so "why did this family never reply?" has an answer in place.

    Muted like every other ``comms`` row: it is context for the money rows
    above it, not an event an admin has to act on in the timeline itself —
    the header chip is what asks for action.
    """
    delivery = facts.email_delivery
    if delivery is None or not delivery.undeliverable or delivery.since is None:
        return []
    address = delivery.email or facts.parent.email or "this address"
    template = _UNDELIVERABLE_SUMMARIES.get(
        delivery.reason or "", "Email to {email} is undeliverable"
    )
    return [
        _entry(
            at=delivery.since,
            kind="comms",
            code="email_undeliverable",
            summary=template.format(email=address),
            reason=delivery.reason,
        )
    ]


def build_timeline(facts: FamilyFacts, *, zone: tzinfo) -> list[dict[str, Any]]:
    """Spec §4: one merged list, newest first (ties by code), capped, comms muted."""
    entries = [
        *_invoice_entries(facts),
        *_payment_entries(facts),
        *_attempt_entries(facts),
        *_dunning_entries(facts),
        *_audit_entries(facts),
        *_event_entries(facts, zone),
        *_email_delivery_entries(facts),
    ]
    # Two stable sorts: ascending code as the tiebreak, then newest first.
    entries.sort(key=lambda e: e["code"])
    entries.sort(key=lambda e: e["at"], reverse=True)
    for e in entries:
        e["at"] = _iso(e["at"])
    return entries[:TIMELINE_CAP]


# --------------------------------------------------------------------------- view


def _enrollment_payload(e: EnrollmentFacts, zone: tzinfo) -> dict[str, Any]:
    live = e.status not in _CANCELLED_ENROLLMENT_STATUSES
    return {
        "enrollment_id": e.enrollment_id,
        "session_id": e.session_id,
        "session_title": e.session_title,
        "schedule": e.schedule,
        "status": e.status,
        "monthly_price_cents": e.monthly_price_cents,
        "override_price_cents": e.override_price_cents,
        "class_fee_cents": e.class_fee_cents,
        "autopay_status": e.autopay_status,
        "recurring_discount": e.recurring_discount,
        "resume_on": _iso(e.resume_on),
        "not_billed": e.not_billed,
        "not_billed_reason": e.not_billed_reason,
        "not_billed_note": e.not_billed_note,
        "enrolled_on": _iso(_local_day(e.enrolled_at, zone)),
        "billing_start_on": _iso(_local_day(e.billing_start_at, zone)),
        # An end stamp on a live row (a re-activated class) is history, not "left".
        "ended_on": None if live else _iso(_local_day(e.ended_at, zone)),
        "leaving_on": _iso(_local_day(e.leaving_at, zone)) if live else None,
        "actions": ["recurring_discount"] if live else [],
    }


def _invoice_payload(inv: InvoiceFacts, *, eligibility: Eligibility) -> dict[str, Any]:
    unlinked = inv.status == "paid" and not inv.allocations
    notice = _sent_as_notice(inv)
    return {
        "invoice_id": inv.invoice_id,
        "invoice_number": inv.invoice_number,
        "period": inv.period,
        "student_id": inv.student_id,
        "student_name": inv.student_name,
        "enrollment_id": inv.enrollment_id,
        "status": inv.status,
        "total_cents": inv.total_cents,
        "paid_cents": _paid_cents(inv),
        # #929: a refund never reopens the balance; it lowers what was kept.
        "refunded_cents": inv.refunded_cents,
        "net_paid_cents": _net_paid_cents(inv),
        "balance_due_cents": inv.balance_due_cents,
        "due_date": _iso(inv.due_date),
        "created_at": _iso(inv.created_at),
        "paid_at": _iso(inv.paid_at),
        "voided_at": _iso(inv.voided_at),
        "void_reason": inv.void_reason,
        "settlement_unlinked": unlinked,
        "delivery": {
            "status": inv.delivery_status,
            "last_sent_at": _iso(inv.last_sent_at),
            "kind": "autopay_notice" if notice else "invoice",
        },
        "allocations": [
            {
                "payment_id": a.payment_id,
                "amount_cents": a.amount_cents,
                "method": a.method,
                "paid_at": _iso(a.paid_at),
                "stripe_payment_intent_id": a.stripe_payment_intent_id,
            }
            for a in inv.allocations
        ],
        "credits": [
            {"credit_id": c.credit_id, "amount_cents": c.amount_cents} for c in inv.credits
        ],
        "chargeable": eligibility.eligible,
        "actions": invoice_actions(inv, eligibility=eligibility),
    }


def _manual_payment_payload(p: ManualPaymentFacts) -> dict[str, Any]:
    blocked = (
        "legacy_allocation"
        if p.has_legacy_allocation
        else "credit_spent"
        if p.credit_spent_cents > 0
        else None
    )
    return {
        "payment_id": p.payment_id,
        "method": p.method,
        "amount_cents": p.amount_cents,
        "paid_at": _iso(p.paid_at),
        "allocations": [
            {"invoice_id": invoice_id, "amount_cents": cents} for invoice_id, cents in p.allocations
        ],
        "credit_cents": p.credit_cents,
        "credit_spent_cents": p.credit_spent_cents,
        "void_blocked_reason": blocked,
    }


def _last_payment(facts: FamilyFacts) -> dict[str, Any] | None:
    newest: tuple[datetime, str] | None = None
    for inv in facts.invoices:
        for a in inv.allocations:
            if a.paid_at is None:
                continue
            candidate = (_as_utc(a.paid_at), a.payment_id)
            if newest is None or candidate[0] > newest[0]:
                newest = candidate
    if newest is None:
        return None
    paid_at, pid = newest
    settled = [inv for inv in facts.invoices if any(a.payment_id == pid for a in inv.allocations)]
    allocs = [a for inv in settled for a in inv.allocations if a.payment_id == pid]
    amount = sum(a.amount_cents for a in allocs)
    refunded = _payment_refunds(facts).get(pid, 0)
    return {
        "amount_cents": amount,
        "refunded_cents": refunded,
        "net_cents": max(amount - refunded, 0),
        "method": allocs[0].method if allocs else None,
        "paid_at": _iso(paid_at),
        "invoice_ids": [inv.invoice_id for inv in settled],
    }


def _last_failure(facts: FamilyFacts) -> dict[str, Any] | None:
    newest: tuple[datetime, str] | None = None
    for attempt in facts.attempts:
        if attempt.status not in FAILURE_ATTEMPT_STATUSES or attempt.created_at is None:
            continue
        at = _as_utc(attempt.created_at)
        if newest is None or at > newest[0]:
            newest = (at, attempt.failure_message or attempt.status)
    if newest is None:
        return None
    return {"code": newest[1], "at": _iso(newest[0])}


def build_family_billing_view(
    facts: FamilyFacts,
    *,
    timezone: str,
    generated_at: datetime,
    today: date,
) -> dict[str, Any]:
    zone = ZoneInfo(timezone)
    enrollments = _all_enrollments(facts)
    live = _live(enrollments)
    state = autopay_state(enrollments)
    autopay_by_enrollment = {e.enrollment_id: e.autopay_status for e in enrollments}

    invoice_rows: list[dict[str, Any]] = []
    next_charge: tuple[date, str] | None = None
    for inv in facts.invoices:
        elig = autopay_eligibility(
            invoice_status=inv.status,
            balance_due_cents=inv.balance_due_cents,
            enrollment_id=inv.enrollment_id,
            autopay_enrollment_status=autopay_by_enrollment.get(
                inv.enrollment_id or "", inv.autopay_status
            ),
            has_payment_method=facts.customer.has_card,
            connected_account_ready=facts.connected_account_ready,
        )
        invoice_rows.append(_invoice_payload(inv, eligibility=elig))
        if elig.eligible and inv.due_date is not None:
            candidate = (charge_date(inv.due_date, inv.autopay_charge_date), inv.invoice_id)
            if next_charge is None or candidate < next_charge:
                next_charge = candidate

    # The one balance rule, shared with the People CRM family index (#A3).
    balance_cents, open_invoice_count = open_balance(facts.invoices)
    registration = registration_state(
        has_card=facts.customer.has_card, last_invited_at=facts.customer.last_invited_at
    )

    return {
        "generated_at": _iso(generated_at),
        "timezone": timezone,
        "today": today.isoformat(),
        "parent": {
            "parent_id": facts.parent.parent_id,
            "name": facts.parent.name,
            "email": facts.parent.email,
            "phone": facts.parent.phone,
        },
        "header": {
            "balance_cents": balance_cents,
            "open_invoice_count": open_invoice_count,
            # #929 family totals over the invoices on this page (every open one
            # plus settled history up to the read model's cap).
            "paid_cents": sum(_paid_cents(inv) for inv in facts.invoices),
            "refunded_cents": sum(inv.refunded_cents for inv in facts.invoices),
            "net_paid_cents": sum(_net_paid_cents(inv) for inv in facts.invoices),
            "available_credit_cents": facts.available_credit_cents,
            "last_payment": _last_payment(facts),
            "autopay": {
                "state": state,
                "active_count": sum(1 for e in live if e.autopay_status == AUTOPAY_ACTIVE_STATUS),
                "total_count": len(live),
                "card_last4": facts.customer.card_last4,
                "card_label": facts.customer.card_label,
                "next_charge_on": _iso(next_charge[0]) if next_charge else None,
                "next_charge_invoice_id": next_charge[1] if next_charge else None,
                "last_failure": _last_failure(facts),
            },
            "registration": {
                "state": registration,
                "card_on_file": bool(facts.customer.has_card),
                "last_invited_at": _iso(facts.customer.last_invited_at),
            },
            # #778: the admin's only sign that this family hears nothing we send.
            "email_delivery": {
                "undeliverable": facts.email_delivery is not None
                and facts.email_delivery.undeliverable,
                "since": _iso(facts.email_delivery.since) if facts.email_delivery else None,
                "reason": facts.email_delivery.reason if facts.email_delivery else None,
                "email": (facts.email_delivery.email if facts.email_delivery else None)
                or facts.parent.email,
            },
            "enrollment_counts": {
                # Not-billed classes are not headcount; counted on their own.
                "active": sum(1 for e in enrollments if e.status == "active" and not e.not_billed),
                "not_billed": sum(1 for e in enrollments if e.status == "active" and e.not_billed),
                "paused": sum(1 for e in enrollments if e.status == _PAUSED),
                "held": sum(1 for e in enrollments if e.status in _HELD_ENROLLMENT_STATUSES),
                "cancelled": sum(
                    1 for e in enrollments if e.status in _CANCELLED_ENROLLMENT_STATUSES
                ),
            },
        },
        "students": [
            {
                "student_id": s.student_id,
                "name": s.name,
                "status": s.status,
                "enrollments": [_enrollment_payload(e, zone) for e in s.enrollments],
            }
            for s in facts.students
        ],
        "invoices": invoice_rows,
        "manual_payments": [_manual_payment_payload(p) for p in facts.manual_payments],
        "credits": [
            {
                "credit_id": c.credit_id,
                "type": c.type,
                "status": c.status,
                "amount_cents": c.amount_cents,
                "remaining_amount_cents": c.remaining_amount_cents,
                "reason": c.reason,
                "created_at": _iso(c.created_at),
                "approved_by_name": c.approved_by_name,
                "applied_invoices": list(c.applied_invoices),
            }
            for c in facts.credits
        ],
        "timeline": build_timeline(facts, zone=zone),
        "actions": family_actions(
            state=state, has_card=facts.customer.has_card, invoices=facts.invoices
        ),
        "warnings": list(facts.warnings),
    }
