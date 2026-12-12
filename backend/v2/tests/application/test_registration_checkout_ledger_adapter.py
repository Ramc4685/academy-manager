"""The approval adapter tries an older checkout attempt only while the newer
one never took money (2026-12-12 review)."""

from __future__ import annotations

from typing import Any

import pytest

from backend.v2.composition.registration_checkout_ledger import LedgerRegistrationCheckout
from backend.v2.contexts.billing.application.use_cases.record_registration_checkout import (
    RecordRegistrationCheckoutResult,
)

pytestmark = pytest.mark.asyncio


class _Record:
    def __init__(self, results: dict[str, RecordRegistrationCheckoutResult]) -> None:
        self.results = results
        self.tried: list[str] = []

    async def execute(self, cmd: Any) -> RecordRegistrationCheckoutResult:
        self.tried.append(cmd.payment_id)
        return self.results[cmd.payment_id]


def _skip(reason: str) -> RecordRegistrationCheckoutResult:
    return RecordRegistrationCheckoutResult(outcome="skipped", reason=reason)


async def _run(record: _Record) -> None:
    await LedgerRegistrationCheckout(record).record_first_month(  # type: ignore[arg-type]
        payment_ids=["pay-new", "pay-old"],
        enrollment_id="enr-1",
        student_id="kid-1",
        parent_id="parent-1",
        actor_id="admin-1",
    )


async def test_an_abandoned_newest_attempt_falls_back_to_the_one_that_paid() -> None:
    record = _Record(
        {
            "pay-new": _skip("payment_expired"),
            "pay-old": RecordRegistrationCheckoutResult(outcome="recorded"),
        }
    )
    await _run(record)
    assert record.tried == ["pay-new", "pay-old"]


@pytest.mark.parametrize(
    "reason", ["payment_intent_already_in_ledger", "month_already_invoiced", "parent_mismatch"]
)
async def test_a_paid_newest_attempt_never_hands_the_month_to_an_older_charge(
    reason: str,
) -> None:
    record = _Record({"pay-new": _skip(reason), "pay-old": _skip("unused")})
    await _run(record)
    assert record.tried == ["pay-new"]


async def test_a_crash_never_fails_the_approval() -> None:
    class _Boom:
        async def execute(self, cmd: Any) -> None:
            raise RuntimeError("ledger down")

    await LedgerRegistrationCheckout(_Boom()).record_first_month(  # type: ignore[arg-type]
        payment_ids=["pay-new"],
        enrollment_id="enr-1",
        student_id="kid-1",
        parent_id="parent-1",
        actor_id="admin-1",
    )
