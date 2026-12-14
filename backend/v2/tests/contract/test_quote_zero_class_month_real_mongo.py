"""A first-month quote never turns "no classes on the schedule" into a free month.

Regression for 2026-09-01: two BLNO families registered online for the
Wednesday 5:45 Beginner class while its September schedule was incomplete.
The quote counted zero eligible classes, priced the month at $0 (ratio 0/0),
checkout skipped Stripe, and approval stamped September into
``skip_periods``, so nobody was ever charged for September.

Runs on a real mongod through ``MongoPaymentRepository``, the occurrence
catalog production uses: whether a month has classes is decided by the
template synthesis and its date bounds, which an in-memory fake would only
restate.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from backend.v2.contexts.billing.application.use_cases.quote_enrollment import (
    QuoteEnrollment,
    QuoteEnrollmentCommand,
)
from backend.v2.contexts.billing.domain.errors import NoClassesScheduled
from backend.v2.contexts.billing.infrastructure.mongo_payment_repo import MongoPaymentRepository

pytestmark = pytest.mark.asyncio

#: 2026-09-01 11:00 Chicago, a Tuesday: the morning the two families registered.
NOW = datetime(2026, 9, 1, 16, 0, tzinfo=UTC)


async def _seed_session(db: Any, acad: str, session_id: str, **fields: Any) -> None:
    await db["sessions"].insert_one(
        {
            "academy_id": acad,
            "session_id": session_id,
            "title": "Beginner Wed 5:45",
            "timezone": "America/Chicago",
            "days_of_week": ["Wed"],
            "start_time": "17:45",
            "end_time": "18:45",
            "status": "active",
            "amount_cents": 8_000,
            **fields,
        }
    )


def _quote(db: Any) -> QuoteEnrollment:
    payments = MongoPaymentRepository(db, clock=lambda: NOW)
    return QuoteEnrollment(
        sessions=payments, snapshots=payments, occurrences=payments, clock=lambda: NOW
    )


def _cmd(session_id: str) -> QuoteEnrollmentCommand:
    return QuoteEnrollmentCommand(
        session_id=session_id, billing_start_at=NOW, calculated_by="parent-1", parent_id="parent-1"
    )


async def test_a_month_with_no_classes_and_none_ahead_is_refused(real_db, acad) -> None:
    # The term's end date was never pushed into September: no Wednesday
    # exists in September or any month after it.
    await _seed_session(
        real_db, acad, "wed-beginner", start_date="2026-06-03", end_date="2026-08-26"
    )

    with pytest.raises(NoClassesScheduled) as refused:
        await _quote(real_db).execute(_cmd("wed-beginner"))

    assert refused.value.details["billing_period_label"] == "2026-09"
    assert "September 2026" in refused.value.message
    # A refused quote stores nothing checkout could consume.
    assert await real_db["billing_calculation_snapshots"].count_documents({}) == 0


async def test_an_unexpandable_template_with_a_stale_start_is_refused(real_db, acad) -> None:
    # The production shape: no date bounds, a wall-clock time the weekly
    # expansion cannot read, so pricing falls back to the one-off ``start_at``
    # left over from the class's first meeting in August.
    await _seed_session(
        real_db,
        acad,
        "wed-legacy",
        start_time="5:45 PM",
        end_time="6:45 PM",
        start_at=datetime(2026, 8, 19, 22, 45, tzinfo=UTC),
        end_at=datetime(2026, 8, 19, 23, 45, tzinfo=UTC),
    )

    with pytest.raises(NoClassesScheduled):
        await _quote(real_db).execute(_cmd("wed-legacy"))


async def test_a_month_of_holidays_with_classes_ahead_still_registers(real_db, acad) -> None:
    await _seed_session(real_db, acad, "wed-break", start_date="2026-06-03", end_date="2026-12-16")
    await real_db["session_occurrence_overrides"].insert_many(
        [
            {
                "academy_id": acad,
                "session_id": "wed-break",
                "occurrence_id": f"wed-break:2026-09-{day:02d}:17:45",
                "status": "holiday",
                "is_billable": False,
            }
            for day in (2, 9, 16, 23, 30)
        ]
    )

    quote = await _quote(real_db).execute(_cmd("wed-break"))

    assert quote.total_eligible_classes == 0
    assert quote.final_amount_cents == 0


async def test_a_class_that_starts_next_month_still_registers(real_db, acad) -> None:
    await _seed_session(
        real_db, acad, "oct-beginner", start_date="2026-10-07", end_date="2026-12-16"
    )

    quote = await _quote(real_db).execute(_cmd("oct-beginner"))

    # Nothing to charge in September; the monthly run bills October in full.
    assert quote.billing_period_label == "2026-09"
    assert quote.total_eligible_classes == 0
    assert quote.final_amount_cents == 0
    assert quote.status == "OPEN"


async def test_a_genuinely_free_class_still_quotes_zero(real_db, acad) -> None:
    await _seed_session(
        real_db, acad, "free-trial", start_date="2026-06-03", end_date="2026-12-16", amount_cents=0
    )

    quote = await _quote(real_db).execute(_cmd("free-trial"))

    # September has 5 Wednesdays (2, 9, 16, 23, 30); all are ahead of the clock.
    assert quote.total_eligible_classes == 5
    assert quote.final_amount_cents == 0
    assert quote.status == "OPEN"
