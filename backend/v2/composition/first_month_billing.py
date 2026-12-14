"""Adapter for the enrollment context's ``EnrollmentFirstMonthBilling`` port.

Lives outside ``composition/admin.py`` (line-budget cap, see
``test_composition_is_wiring``) and is attached onto the already-built use
cases in ``main.py`` the way ``set_seat_broker`` is.

It runs billing's own monthly generator scoped to the one new enrollment, so a
first month is priced, discounted and skipped (not billed, paused, deferred)
exactly like the billing_day run would have done it. ``main.py`` hands it a
generator without the mint-time email: the scheduler's next send pass mails the
invoice, so a request never races the job's own send pass.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from backend.v2.contexts.billing.application.use_cases.admin_payment_ops import (
    GenerateMonthlyPayments,
    GenerateMonthlyPaymentsCommand,
)
from backend.v2.contexts.billing.infrastructure.mongo_monthly_billing import (
    academy_local_period,
)


class GeneratorFirstMonthBilling:
    """``EnrollmentFirstMonthBilling`` over ``GenerateMonthlyPayments``."""

    def __init__(
        self,
        db: Any,
        generate: GenerateMonthlyPayments,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._db = db
        self._generate = generate
        self._clock = clock

    async def bill_new_enrollment(self, enrollment_id: str) -> None:
        period = await academy_local_period(self._db, self._clock())
        await self._generate.execute(
            GenerateMonthlyPaymentsCommand(period=period, enrollment_ids=(enrollment_id,))
        )
