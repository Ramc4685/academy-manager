"""Pure bucket classification for the admin Payments collections view.

Spec: ``docs/superpowers/specs/2026-09-05-payments-buckets-design.md`` §2.

Everything here works on plain fact dataclasses — no Mongo, no clock. The
infrastructure read model gathers the facts in a fixed number of batched
queries and hands each family to :func:`classify_family`; the interface layer
serialises the dict returned by :func:`build_collections_view` verbatim.

Autopay eligibility is never re-derived here: it comes from
:mod:`autopay_eligibility`, the same predicates the dunning worker runs, so the
page never promises a charge the worker would skip.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import date, datetime, tzinfo
from typing import Any
from zoneinfo import ZoneInfo

from backend.v2.contexts.billing.application.autopay_eligibility import (
    AUTOPAY_ACTIVE_STATUS,
    CHARGEABLE_INVOICE_STATUSES,
    Eligibility,
    autopay_eligibility,
    invoice_is_chargeable,
)
from backend.v2.contexts.billing.domain.dunning import (
    AUTOPAY_OFF_OUTCOME_UNKNOWN,
    EXISTING_CHARGE_NEEDS_REVIEW,
    MAX_DUNNING_ATTEMPTS,
    TECHNICAL_FAILURE_CAPPED,
)
from backend.v2.contexts.billing.domain.ledger import charge_date
from backend.v2.shared.comms.phone_country import DEFAULT_CALLING_CODE
from backend.v2.shared.comms.whatsapp import dues_reminder_text, whatsapp_deep_link

BUCKET_ORDER: tuple[str, ...] = (
    "failed_autopay",
    "past_due",
    "awaiting",
    "autopay_scheduled",
    "paused",
    "paid",
)

# Buckets whose rows carry the WhatsApp link. The Dues page was the only
# surface with one; it moves here (month close spec §7) and nowhere else —
# a scheduled autopay or a paid family has nothing to chase.
WHATSAPP_BUCKETS: frozenset[str] = frozenset({"past_due", "awaiting"})

BUCKET_ACTIONS: dict[str, list[str]] = {
    "failed_autopay": ["message", "record_payment"],
    "past_due": ["send_reminder", "record_payment"],
    "awaiting": ["send_reminder", "record_payment"],
    "autopay_scheduled": ["skip_month"],
    "paused": ["resume"],
    "paid": [],
}

# The ladder length is owned by the dunning domain; "attempt N of M" must never drift
# from what the worker actually does.
MAX_AUTOPAY_ATTEMPTS = MAX_DUNNING_ATTEMPTS

# A ladder that has actually tried (and failed) at least once, or one that ran
# out of retries and disabled autopay. ``resolved`` / ``suppressed`` never count.
_FAILED_LADDER_STATUSES: frozenset[str] = frozenset({"active", "processing"})
_DUNNED_STATUS = "dunned"

# The one rule, shared with the family page: a ``draft`` is the manual
# invoicing working state and owes nothing until it is sent, so it never lands
# a family in a reminder bucket (#736).
_OWING_STATUSES: frozenset[str] = CHARGEABLE_INVOICE_STATUSES

# The read model already excludes voids; the classifier ignores them anyway so a
# stray void can never put a family in the Paid bucket (spec §2).
_VOID_STATUS = "void"


@dataclass(frozen=True)
class InvoiceFacts:
    invoice_id: str
    invoice_number: str | None
    period: str
    status: str
    total_cents: int
    balance_due_cents: int
    due_date: date
    delivery_status: str
    last_sent_at: datetime | None
    enrollment_id: str | None
    student_id: str | None
    autopay_enrollment_status: str | None  # from student_billing_enrollments
    dunning_status: str | None  # dunning_states.status
    dunning_attempt_count: int
    dunning_next_attempt_at: datetime | None
    latest_attempt_status: str | None
    latest_attempt_reason: str | None
    paid_cents: int  # from allocations
    paid_method: str | None
    paid_at: datetime | None
    #: Issue #774: when the automated due+N reminder job last emailed about
    #: this invoice. Distinct from ``last_sent_at``, which is invoice
    #: DELIVERY. Defaulted so invoices written before the job existed — and
    #: the fixtures that predate it — read as "never reminded".
    last_reminder_at: datetime | None = None
    #: The monthly generator's autopay charge stamp (L8); None charges on the
    #: due date. Read through ``charge_date``.
    autopay_charge_date: date | None = None
    dunning_suppression_reason: str | None = None  # dunning_states.suppression_reason


@dataclass(frozen=True)
class StudentFacts:
    student_id: str
    name: str
    session_title: str | None


@dataclass(frozen=True)
class PauseFacts:
    enrollment_id: str
    student_name: str
    session_title: str | None
    resume_on: date | None
    review_on: date | None


@dataclass(frozen=True)
class FamilyFacts:
    parent_id: str
    parent_name: str | None
    parent_email: str | None
    students: tuple[StudentFacts, ...]
    invoices: tuple[InvoiceFacts, ...]  # this period, non-void
    leftover_balance_cents: int
    paused: tuple[PauseFacts, ...]
    has_payment_method: bool | None
    card_last4: str | None
    connected_account_ready: bool | None
    # Optional so every existing caller (and every test fixture) keeps working;
    # a family with no usable phone simply gets no WhatsApp action (spec §7).
    parent_phone: str | None = None


@dataclass(frozen=True)
class WhatsAppContext:
    """Per-build facts the reminder message needs, resolved once, not per row.

    Mirrors what the Dues page's ``list_dues_followup`` closure resolved: the
    academy's own parent-payments URL (ADR-0007) and its display name.
    """

    pay_url: str | None = None
    academy_name: str | None = None
    #: The academy's phone calling code for bare national numbers (from
    #: ``academies.country``; "1" when unset, every academy today).
    country_code: str = DEFAULT_CALLING_CODE


@dataclass(frozen=True)
class FamilyRow:
    bucket: str
    payload: dict[str, Any]  # payload == spec §3 family JSON


# --------------------------------------------------------------------------- helpers


def _iso(value: date | datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _date_iso(value: date | datetime | None, zone: tzinfo | None = None) -> str | None:
    """Calendar date of ``value``; datetimes are read on the academy clock (``zone``)."""
    if value is None:
        return None
    if isinstance(value, datetime):
        if zone is not None and value.tzinfo is not None:
            value = value.astimezone(zone)
        return value.date().isoformat()
    return value.isoformat()


def _zone_for(timezone: str | None) -> tzinfo | None:
    if not timezone:
        return None
    try:
        return ZoneInfo(timezone)
    except Exception:
        return None


def _is_owing(invoice: InvoiceFacts) -> bool:
    return invoice.status in _OWING_STATUSES and invoice.balance_due_cents > 0


def _is_chargeable_owing(invoice: InvoiceFacts) -> bool:
    return invoice_is_chargeable(invoice.status, invoice.balance_due_cents)


def _eligibility(family: FamilyFacts, invoice: InvoiceFacts) -> Eligibility:
    return autopay_eligibility(
        invoice_status=invoice.status,
        balance_due_cents=invoice.balance_due_cents,
        enrollment_id=invoice.enrollment_id,
        autopay_enrollment_status=invoice.autopay_enrollment_status,
        has_payment_method=family.has_payment_method,
        connected_account_ready=family.connected_account_ready,
    )


def has_failed_attempt(
    dunning_status: str | None, attempt_count: int, suppression_reason: str | None = None
) -> bool:
    """A ladder that has failed at least once, or gave up (the Failed autopay rule)."""
    if dunning_status == _DUNNED_STATUS:
        return True
    # Capped after a day of technical failures: no rung spent, but not scheduled (A7-6).
    # Parked for a person to review a charge Stripe already holds: not scheduled.
    # Autopay turned off while a charge's outcome was unknown: never re-armed, so a
    # person must check whether the money arrived.
    if suppression_reason in (
        TECHNICAL_FAILURE_CAPPED,
        EXISTING_CHARGE_NEEDS_REVIEW,
        AUTOPAY_OFF_OUTCOME_UNKNOWN,
    ):
        return True
    return dunning_status in _FAILED_LADDER_STATUSES and attempt_count >= 1


def _by_due_date(invoices: Iterable[InvoiceFacts]) -> list[InvoiceFacts]:
    return sorted(invoices, key=lambda inv: (inv.due_date, inv.invoice_id))


# --------------------------------------------------------------------------- classification


def _pick_bucket(
    family: FamilyFacts,
    owing: list[InvoiceFacts],
    eligibility: dict[str, Eligibility],
    *,
    today: date,
) -> tuple[str | None, InvoiceFacts | None]:
    """Spec §2 rules, top to bottom. Returns (bucket, triggering invoice)."""
    for inv in owing:
        if _is_chargeable_owing(inv) and has_failed_attempt(
            inv.dunning_status, inv.dunning_attempt_count, inv.dunning_suppression_reason
        ):
            return "failed_autopay", inv
    for inv in owing:
        if not eligibility[inv.invoice_id].eligible and inv.due_date < today:
            return "past_due", inv
    for inv in owing:
        if not eligibility[inv.invoice_id].eligible and inv.due_date >= today:
            return "awaiting", inv
    for inv in owing:
        if eligibility[inv.invoice_id].eligible:
            return "autopay_scheduled", inv
    if family.paused:
        return "paused", None
    if family.invoices:
        return "paid", None
    return None, None


def _autopay_payload(
    family: FamilyFacts,
    bucket: str,
    owing: list[InvoiceFacts],
    eligibility: dict[str, Eligibility],
    trigger: InvoiceFacts | None = None,
) -> dict[str, Any] | None:
    if not owing:
        return None
    if bucket == "autopay_scheduled":
        # The charge date is the ELIGIBLE invoice's (the one the worker will
        # take), not the earliest owing one, which may not be chargeable.
        charged = trigger or owing[0]
        return {
            "status": "eligible",
            "card_last4": family.card_last4,
            "charge_on": charge_date(charged.due_date, charged.autopay_charge_date).isoformat(),
            "notice_sent_at": _iso(charged.last_sent_at),
        }
    if bucket not in {"past_due", "awaiting"}:
        return None
    # Autopay is switched on but the worker would not charge: surface the
    # reason ("no_card_on_file", "card_state_unknown", ...) so the admin can act.
    for inv in owing:
        elig = eligibility[inv.invoice_id]
        if inv.autopay_enrollment_status == AUTOPAY_ACTIVE_STATUS and not elig.eligible:
            return {
                "status": elig.reason or elig.status,
                "card_last4": family.card_last4,
                "charge_on": charge_date(inv.due_date, inv.autopay_charge_date).isoformat(),
                "notice_sent_at": _iso(inv.last_sent_at),
            }
    return None


def _failure_payload(trigger: InvoiceFacts, zone: tzinfo | None = None) -> dict[str, Any]:
    return {
        "reason": trigger.latest_attempt_reason,
        "attempt_count": trigger.dunning_attempt_count,
        "max_attempts": MAX_AUTOPAY_ATTEMPTS,
        "next_retry_on": _date_iso(trigger.dunning_next_attempt_at, zone),
        "disabled": trigger.dunning_status == _DUNNED_STATUS,
    }


def _pause_payload(family: FamilyFacts) -> dict[str, Any] | None:
    if not family.paused:
        return None
    first = family.paused[0]
    return {
        "enrollment_id": first.enrollment_id,
        "resume_on": _iso(first.resume_on),
        "review_on": _iso(first.review_on),
        "session_title": first.session_title,
        "student_name": first.student_name,
    }


def _paid_payload(family: FamilyFacts, bucket: str) -> dict[str, Any] | None:
    with_payments = [inv for inv in family.invoices if inv.paid_cents > 0]
    if with_payments:
        latest = max(
            with_payments,
            key=lambda inv: (inv.paid_at is not None, inv.paid_at or datetime.min),
        )
        return {
            "amount_cents": sum(inv.paid_cents for inv in with_payments),
            "method": latest.paid_method,
            "paid_at": _iso(latest.paid_at),
        }
    if bucket == "paid":
        return {
            "amount_cents": sum(
                max(inv.total_cents - inv.balance_due_cents, 0) for inv in family.invoices
            ),
            "method": None,
            "paid_at": None,
        }
    return None


def _last_reminder_at(owing: list[InvoiceFacts]) -> str | None:
    """The most recent time this family heard about an owed invoice.

    Both axes count (issue #774): the invoice delivery itself, and the
    automated due+N reminder. Reading only the former made an automatically
    chased family look untouched, so staff chased it again by hand.
    """
    sent = [
        at for inv in owing for at in (inv.last_sent_at, inv.last_reminder_at) if at is not None
    ]
    return _iso(max(sent)) if sent else None


def _invoice_payload(inv: InvoiceFacts) -> dict[str, Any]:
    return {
        "invoice_id": inv.invoice_id,
        "invoice_number": inv.invoice_number,
        "student_id": inv.student_id,
        "allocated_payment_cents": inv.paid_cents,
        "period": inv.period,
        "status": inv.status,
        "total_cents": inv.total_cents,
        "balance_due_cents": inv.balance_due_cents,
        "due_date": inv.due_date.isoformat(),
        "delivery_status": inv.delivery_status,
    }


def _whatsapp_url(
    family: FamilyFacts,
    bucket: str,
    owing: list[InvoiceFacts],
    whatsapp: WhatsAppContext | None,
) -> str | None:
    """The Dues page's WhatsApp deep link, on the two chase buckets only.

    Same helper, same message body as ``list_dues_followup`` built: this is a
    move, not a rewrite. ``None`` when the bucket does not chase money, when the
    build has no WhatsApp context, or when the stored phone cannot be dialled.
    """
    if whatsapp is None or bucket not in WHATSAPP_BUCKETS:
        return None
    total_due_cents = sum(inv.balance_due_cents for inv in owing)
    if total_due_cents <= 0:
        return None
    return whatsapp_deep_link(
        phone=family.parent_phone,
        message=dues_reminder_text(
            display_name=family.parent_name,
            total_due_cents=total_due_cents,
            pending_count=len(owing),
            currency="usd",
            pay_url=whatsapp.pay_url,
            academy_name=whatsapp.academy_name,
        ),
        default_country_code=whatsapp.country_code,
    )


def classify_family(
    family: FamilyFacts,
    *,
    today: date,
    zone: tzinfo | None = None,
    whatsapp: WhatsAppContext | None = None,
) -> FamilyRow | None:
    """Place one family in the first matching spec §2 bucket, or ``None``.

    ``zone`` is the academy timezone used to turn instants (next retry) into
    calendar dates; ``None`` keeps the instant's own date.
    """
    invoices = tuple(inv for inv in family.invoices if inv.status != _VOID_STATUS)
    if len(invoices) != len(family.invoices):
        family = replace(family, invoices=invoices)
    owing = _by_due_date(inv for inv in invoices if _is_owing(inv))
    eligibility = {inv.invoice_id: _eligibility(family, inv) for inv in owing}

    bucket, trigger = _pick_bucket(family, owing, eligibility, today=today)
    if bucket is None:
        return None

    whatsapp_url = _whatsapp_url(family, bucket, owing, whatsapp)
    # A link, not a mutation: the action only exists when there is a URL behind
    # it, so the row never renders a dead button.
    actions = list(BUCKET_ACTIONS[bucket])
    if whatsapp_url:
        actions.append("whatsapp")

    payload: dict[str, Any] = {
        "parent_id": family.parent_id,
        "parent_name": family.parent_name,
        "parent_email": family.parent_email,
        "students": [
            {
                "student_id": s.student_id,
                "name": s.name,
                "session_title": s.session_title,
            }
            for s in family.students
        ],
        "invoices": [_invoice_payload(inv) for inv in family.invoices],
        "balance_cents": sum(inv.balance_due_cents for inv in owing),
        "leftover_balance_cents": family.leftover_balance_cents,
        # The invoice the bucket rule fired on: the target for Skip this month /
        # Record payment, so the UI never has to guess which invoice the rule meant.
        "action_invoice_id": trigger.invoice_id if trigger is not None else None,
        "autopay": _autopay_payload(family, bucket, owing, eligibility, trigger),
        "failure": (
            _failure_payload(trigger, zone)
            if bucket == "failed_autopay" and trigger is not None
            else None
        ),
        "pause": _pause_payload(family) if bucket == "paused" else None,
        "paid": _paid_payload(family, bucket),
        "last_reminder_at": _last_reminder_at(owing),
        "whatsapp_url": whatsapp_url,
        "actions": actions,
    }
    return FamilyRow(bucket=bucket, payload=payload)


# --------------------------------------------------------------------------- view


def _bucket_total(bucket: str, rows: list[FamilyRow]) -> int:
    if bucket == "paused":
        return sum(r.payload["leftover_balance_cents"] for r in rows)
    if bucket == "paid":
        return sum((r.payload["paid"] or {}).get("amount_cents", 0) for r in rows)
    return sum(r.payload["balance_cents"] for r in rows)


def build_collections_view(
    families: Iterable[FamilyFacts],
    *,
    period: str,
    today: date,
    timezone: str,
    generated_at: datetime,
    unclassified: list[dict[str, Any]] | None = None,
    whatsapp: WhatsAppContext | None = None,
) -> dict[str, Any]:
    """Spec §3 ``AdminCollectionsView`` as a plain dict, buckets in ``BUCKET_ORDER``."""
    zone = _zone_for(timezone)
    rows = [
        row
        for family in families
        if (row := classify_family(family, today=today, zone=zone, whatsapp=whatsapp)) is not None
    ]
    return build_collections_view_from_rows(
        rows,
        period=period,
        timezone=timezone,
        generated_at=generated_at,
        unclassified=unclassified,
    )


def build_collections_view_from_rows(
    rows: Iterable[FamilyRow],
    *,
    period: str,
    timezone: str,
    generated_at: datetime,
    unclassified: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Assemble the view from already-classified rows (callers that classify
    once themselves, e.g. to trap per-family failures, use this directly)."""
    grouped: dict[str, list[FamilyRow]] = {key: [] for key in BUCKET_ORDER}
    for row in rows:
        grouped[row.bucket].append(row)

    buckets = [
        {
            "key": key,
            "count": len(rows),
            "total_cents": _bucket_total(key, rows),
            "families": [row.payload for row in rows],
        }
        for key, rows in ((key, grouped[key]) for key in BUCKET_ORDER)
    ]

    owed_cents = sum(
        r.payload["balance_cents"]
        for key in ("failed_autopay", "past_due", "awaiting")
        for r in grouped[key]
    )
    collected_cents = sum(
        r.payload["paid"]["amount_cents"]
        for rows in grouped.values()
        for r in rows
        if r.payload["paid"] is not None
    )

    view: dict[str, Any] = {
        "period": period,
        "generated_at": generated_at.isoformat(),
        "timezone": timezone,
        "totals": {
            "owed_cents": owed_cents,
            "autopay_scheduled_cents": _bucket_total(
                "autopay_scheduled", grouped["autopay_scheduled"]
            ),
            "autopay_scheduled_count": len(grouped["autopay_scheduled"]),
            "needs_action_count": len(grouped["failed_autopay"]) + len(grouped["past_due"]),
            "collected_cents": collected_cents,
        },
        "buckets": buckets,
    }
    if unclassified is not None:
        view["unclassified"] = unclassified
    return view
