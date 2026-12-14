"""Billing audit trail domain model.

Append-only record of who did what to billing money-movement (refunds, manual payments,
invoice line edits, voids, discounts). Mirrors the payout audit trail so billing has the
same actor/before/after accountability. One document per mutation.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel

BillingAuditAction = Literal[
    "refund_issued",
    "manual_payment_recorded",
    "invoice_line_added",
    "invoice_line_removed",
    "invoice_voided",
    # Payments page: an owner voided a test/erroneous payment. The row stays
    # (no hard delete) but stops counting anywhere, so who did it and why has
    # to be recoverable (#619).
    "payment_voided",
    # Family billing page: an admin hand-billed one enrollment's month instead of
    # waiting for the monthly generator, creating a real receivable.
    "invoice_hand_billed",
    # Family billing page: an admin opened a blank draft with "Create invoice"
    # and will add the charges by hand (#727).
    "invoice_hand_created",
    "discount_set",
    "discount_removed",
    # Charge-routing config, not money movement: flipping the temporary
    # platform-charge fallback changes where money settles, so it gets the
    # same actor/before/after trail.
    "platform_fallback_toggled",
    "admin_charge_initiated",
    "autopay_resumed",
    # Family billing page: the owner/admin switched autopay OFF for every
    # active enrollment of one parent (spec 2026-09-05-family-billing §5).
    "autopay_paused",
    # Invoicing config, not money movement: billing_day/invoice_due_days decide
    # when invoices are generated and when the dunning ladder's first autopay
    # charge fires, so changes get the same actor/before/after trail.
    "invoice_schedule_changed",
    # Settings -> Billing rules: one owner write that can touch the invoice
    # schedule, the academy late-fee values and the cancellation policy at
    # once. Fee changes were previously unaudited entirely
    # (UpdateAcademyFeesUseCase writes no entry), so this is the trail for
    # them (spec 2026-09-07-billing-rules-design SS4.1).
    "billing_rules_changed",
    # Unattended: the late-fee policy charged an overdue invoice the academy's
    # configured fee (#552). Nobody clicked anything, so the trail is the only
    # place the parent's extra charge can be explained from.
    "late_fee_applied",
    # Platform config, not money movement: a PLATFORM admin changed this
    # academy's application fee (roadmap L9b), which changes how much of every
    # future destination charge the platform keeps. Same actor/before/after
    # trail as the other charge-routing settings.
    "application_fee_changed",
    # Platform config, not money movement: a PLATFORM admin changed this
    # academy's invoice-number prefix (Settings overhaul Phase 1 PR 2). Only
    # possible before the academy's first numbered invoice; the trail shows
    # who chose the prefix parents see on every invoice.
    "invoice_prefix_changed",
    # Settings -> Billing rules -> Offline payments: the owner changed which
    # offline methods (cash, check, Zelle...) the payment dialogs offer.
    "payment_methods_changed",
    # Settings overhaul Phase 1 PR 5 (money is owner-only): the owner changed
    # one class's monthly fee. Every family on that class is charged the new
    # amount from the next invoice, so the trail shows who changed it.
    "session_fee_changed",
    # Same PR: the owner changed the academy timezone, which moves the local
    # midnight every billing month and due date is counted from.
    "academy_timezone_changed",
    # Pricing page (Settings overhaul PR 11b): the owner linked one class to
    # a plan or marked it custom. A label, never an amount: the class fee is
    # unchanged, but the trail shows who decided which plan a class uses.
    "class_plan_link_changed",
    # Same page: the owner ran "Link matching classes", which linked every
    # undecided class to the one plan at its exact fee. One entry per run.
    "class_plan_links_matched",
    # Pricing page, change a plan price (Settings overhaul PR 26): the owner
    # scheduled a new plan price from a future month, cancelled one before it
    # started, or the scheduler moved the linked class fees and the plan price
    # once the month began.
    "plan_price_change_scheduled",
    "plan_price_change_cancelled",
    "plan_price_change_applied",
    # Settings -> Billing rules -> Family offers (L9 C1): the owner changed the
    # referral programme or the automatic sibling discount. Before/after carry
    # the whole block. Applies to invoices generated afterwards only.
    "referral_program_changed",
    "sibling_discount_changed",
    # Unattended: the bank took part of a payment back that was never applied
    # to an invoice, so no attempt row can carry it (attempts need an invoice).
    # The payment is marked partially refunded; this is the owner's trail.
    "payment_return_unreconciled",
    # Settings -> Billing rules -> Coach payroll (L7): the owner changed how a
    # percent coach's invoiced-tuition base is counted. Applies to periods
    # generated or recomputed afterwards; approved and paid ones never move.
    "payroll_settings_changed",
    # Student Sessions panel / family Billing tab: the owner marked one
    # enrollment "Not billed" (billing_type NoCharge, with a reason) or started
    # billing it again. Going forward only; before/after carry the type, the
    # reason and any invoices voided with it.
    "enrollment_billing_changed",
    # Unattended: a first month paid at online registration checkout was put
    # into the ledger (invoice + payment + allocation) once the enrollment
    # existed, by approval or by the repair script.
    "registration_checkout_recorded",
]


class BillingAuditEntry(BaseModel):
    model_config = {"frozen": True}

    audit_id: str
    academy_id: str
    action: BillingAuditAction
    actor_id: str
    at: datetime
    invoice_id: str | None = None
    payment_id: str | None = None
    # Family-level actions (autopay_paused) have no invoice; the family
    # timeline finds them by parent instead.
    parent_id: str | None = None
    reason: str | None = None
    before: dict[str, Any] | None = None
    after: dict[str, Any] | None = None
