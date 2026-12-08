"""A seat held for a family until they pay (pay-first activation, 2026-12-08).

Staff roster adds ("send payment link") and waitlist offer confirmations used
to create an ``active`` enrollment at once, with no invoice; the monthly run
then billed it a month later, or never. Now the seat is reserved and a
``PendingSeat`` row records it next to a first-month invoice. The enrollment
row is created only when that invoice is paid. Unpaid after the hold window,
the seat is released and the invoice voided.

The hold reserves the session's seat counter exactly like a waitlist offer
does, so the class cannot be oversold while the family pays, but it is NOT an
enrollment: it is not on the roster, cannot be marked present and is not
billed by the monthly run.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Literal

from pydantic import BaseModel

#: How long an unpaid seat is held (owner default, 2026-12-08; flagged in the PR).
PAYMENT_HOLD_WINDOW = timedelta(hours=48)

PendingSeatSource = Literal["roster_add", "waitlist_offer"]
#: ``pending`` holds a seat; ``activating`` is the claim taken while the
#: enrollment row is written; the rest are terminal.
PendingSeatStatus = Literal["pending", "activating", "activated", "expired", "cancelled"]


class PendingSeat(BaseModel):
    model_config = {"frozen": True}

    hold_id: str
    academy_id: str
    session_id: str
    student_id: str
    parent_id: str
    student_name: str = ""
    source: PendingSeatSource
    #: The id the enrollment row will get on payment. The first-month invoice
    #: is written under it, so the monthly run sees that month as billed.
    enrollment_id: str
    #: Set when payment re-activates an existing (ended) row instead of
    #: creating one, e.g. a waitlist family whose old row was dropped.
    reactivates_existing: bool = False
    waitlist_id: str | None = None
    invoice_id: str | None = None
    amount_cents: int = 0
    period: str | None = None
    #: A waitlisted registration's checkout payment that already paid
    #: ``period``; activation stamps it as a skip period, and no other hold
    #: can claim the same payment.
    checkout_payment_id: str | None = None
    #: False when the hold waits on an invoice it did not create; an expiry
    #: or cancel never voids that one.
    owns_invoice: bool = True
    status: PendingSeatStatus = "pending"
    expires_at: datetime
    created_at: datetime
    created_by: str | None = None
    activated_at: datetime | None = None
    ended_at: datetime | None = None
    end_reason: str | None = None
