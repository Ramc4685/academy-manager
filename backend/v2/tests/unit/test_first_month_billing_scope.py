"""First-month billing: which enrollments a scoped (new-enrollment) run may bill,
and how the use case and the composition adapter hand that scope down."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from backend.v2.composition.first_month_billing import GeneratorFirstMonthBilling
from backend.v2.contexts.billing.application.use_cases.admin_payment_ops import (
    GenerateMonthlyPayments,
    GenerateMonthlyPaymentsCommand,
    GenerateMonthlyPaymentsResult,
    NewEnrollmentScope,
)
from backend.v2.contexts.billing.infrastructure.mongo_monthly_billing import (
    in_new_enrollment_scope,
)
from backend.v2.shared.tenancy import tenant_scope

TZ = "America/Chicago"
DEC_16 = datetime(2026, 12, 16, 18, tzinfo=UTC)


def _scoped(**enrollment: Any) -> bool:
    return in_new_enrollment_scope(enrollment, period="2026-12", academy_timezone=TZ)


def test_a_row_created_this_month_is_in_scope() -> None:
    assert _scoped(created_at=DEC_16, enrolled_at=DEC_16)


def test_a_row_with_no_created_at_predates_first_month_billing() -> None:
    assert not _scoped(enrolled_at=DEC_16)


def test_a_row_created_last_month_is_out_of_scope() -> None:
    assert not _scoped(created_at=datetime(2026, 11, 20, tzinfo=UTC))


def test_the_local_month_decides_not_utc() -> None:
    # 01:30 UTC Dec 1 is still Nov 30 in Chicago.
    assert not _scoped(created_at=datetime(2026, 12, 1, 1, 30, tzinfo=UTC))


def test_a_registration_first_month_belongs_to_checkout() -> None:
    assert not _scoped(
        created_at=DEC_16,
        enrolled_at=datetime(2026, 12, 2, 18, tzinfo=UTC),
        registration_application_id="app-1",
    )


def test_a_registration_without_a_start_is_left_alone() -> None:
    assert not _scoped(created_at=DEC_16, registration_application_id="app-1")


def test_a_registration_approved_a_month_late_is_in_scope() -> None:
    assert _scoped(
        created_at=DEC_16,
        enrolled_at=datetime(2026, 11, 20, 18, tzinfo=UTC),
        registration_application_id="app-1",
    )


class _Payments:
    def __init__(self) -> None:
        self.calls: list[tuple[str, NewEnrollmentScope | None]] = []

    async def generate_monthly_payments(
        self, period: str, *, scope: NewEnrollmentScope | None = None
    ) -> GenerateMonthlyPaymentsResult:
        self.calls.append((period, scope))
        return GenerateMonthlyPaymentsResult(created=0)


@pytest.mark.asyncio
async def test_an_unscoped_command_keeps_the_plain_call() -> None:
    payments = _Payments()
    await GenerateMonthlyPayments(payments=payments).execute(  # type: ignore[arg-type]
        GenerateMonthlyPaymentsCommand(period="2026-12")
    )
    assert payments.calls == [("2026-12", None)]


@pytest.mark.asyncio
async def test_new_enrollments_only_passes_an_open_scope() -> None:
    payments = _Payments()
    await GenerateMonthlyPayments(payments=payments).execute(  # type: ignore[arg-type]
        GenerateMonthlyPaymentsCommand(period="2026-12", new_enrollments_only=True)
    )
    assert payments.calls == [("2026-12", NewEnrollmentScope())]


class _Db(dict):
    """``db["academies"].find_one`` for the academy timezone lookup."""

    def __init__(self, timezone: str | None) -> None:
        super().__init__()
        self["academies"] = self
        self._tz = timezone

    async def find_one(self, *_args: Any, **_kwargs: Any) -> dict[str, Any] | None:
        return {"timezone": self._tz} if self._tz else None


@pytest.mark.asyncio
async def test_adapter_bills_the_academy_local_month() -> None:
    payments = _Payments()
    adapter = GeneratorFirstMonthBilling(
        _Db(TZ),
        GenerateMonthlyPayments(payments=payments),  # type: ignore[arg-type]
        # 02:00 UTC Dec 1 is Nov 30, 8pm in Chicago.
        clock=lambda: datetime(2026, 12, 1, 2, tzinfo=UTC),
    )

    with tenant_scope("acad-1"):
        await adapter.bill_new_enrollment("enr-1")

    assert payments.calls == [("2026-11", NewEnrollmentScope(enrollment_ids=("enr-1",)))]


def test_creation_time_billing_is_wired_where_the_family_chose_the_seat() -> None:
    """Registration approval bills at once. Staff roster adds (admin and
    coach) wait for the daily sweep so a comp seat can be marked Not billed
    first; checkout's ConfirmEnrollment already charged. Waitlist offer
    confirm is left to the sweep too (a pay-first confirm replaces it)."""
    import inspect

    from backend.v2 import main

    source = inspect.getsource(main)
    assert "app.state.admin.admin_registration_review.set_first_month_billing(" in source
    for target in (
        "app.state.parent.confirm_waitlist_offer",
        "app.state.admin.edit_roster_add",
        "app.state.coach.add_student_to_roster",
        "app.state.parent.confirm_enrollment",
    ):
        assert f"{target}.set_first_month_billing(" not in source, target
