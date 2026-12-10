"""First-month billing at enrollment creation.

The monthly invoice run bills each period once, on the academy's billing_day.
A family added after that day used to get no invoice until the NEXT month's
run. A registration approved in a later month than it started now asks
billing to invoice the current month right away, prorated from the day the
student joined. Staff roster adds and confirmed waitlist offers are left to
the scheduler's daily sweep (the next morning), so a comp seat can be marked
Not billed first. The sweep also catches any row this call missed, so the call is
best-effort.
"""

from __future__ import annotations

import logging
from typing import Protocol

log = logging.getLogger(__name__)


class EnrollmentFirstMonthBilling(Protocol):
    """Cross-context port, adapted in the composition root onto billing's
    scoped monthly run. Idempotent: an enrollment already invoiced for the
    month, skipped (not billed, paused, deferred) or whose first month
    checkout owns is left alone."""

    async def bill_new_enrollment(self, enrollment_id: str) -> None: ...


async def bill_new_enrollment_quietly(
    billing: EnrollmentFirstMonthBilling | None, enrollment_id: str
) -> None:
    """Invoice ``enrollment_id``'s current month. Never raises.

    The enrollment has already committed when this runs, so a billing failure
    must not fail the add. The scheduler's daily sweep retries it.
    """
    if billing is None:
        return
    try:
        await billing.bill_new_enrollment(enrollment_id)
    except Exception:
        log.exception(
            "enrollment_first_month_billing_failed",
            extra={"enrollment_id": enrollment_id},
        )
