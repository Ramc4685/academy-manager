from __future__ import annotations

import inspect
import re
from datetime import datetime

import pytest
from pymongo.errors import DuplicateKeyError

from backend.v2.main import (
    _due_periods,
    _lifespan,
    _monthly_generation_retry_reason,
    _previous_period,
    _run_monthly_invoice_generation,
    _scheduler_academy_ids,
)
from backend.v2.shared.tenancy.context import current_academy_id


class _FakeAcademyRepo:
    def __init__(self, docs: list[dict[str, object]]) -> None:
        self._rows = [
            (str(doc.get("academy_id") or ""), doc.get("status") or None)  # type: ignore[misc]
            for doc in docs
        ]

    async def list_ids_with_status(self) -> list[tuple[str, str | None]]:
        return self._rows  # type: ignore[return-value]


@pytest.mark.asyncio
async def test_scheduler_academy_ids_are_unique_and_include_default() -> None:
    academies = _FakeAcademyRepo(
        [
            {"academy_id": "academy-a"},
            {"academy_id": "academy-b"},
            {"academy_id": "academy-a"},
            {"academy_id": ""},
        ]
    )

    assert await _scheduler_academy_ids(academies, "default-academy") == [
        "academy-a",
        "academy-b",
        "default-academy",
    ]


_LIFECYCLE = [
    {"academy_id": "active", "status": "active"},
    {"academy_id": "legacy-no-status"},
    {"academy_id": "provisioning", "status": "provisioning"},
    {"academy_id": "suspended", "status": "suspended"},
    {"academy_id": "cancelled", "status": "cancelled"},
    {"academy_id": "unknown", "status": "archived-someday"},
]


@pytest.mark.asyncio
async def test_suspended_and_cancelled_tenants_are_skipped_everything_else_runs() -> None:
    """L13: a denylist, so a missing or unknown status never stops billing."""
    ids = await _scheduler_academy_ids(_FakeAcademyRepo(_LIFECYCLE), "")

    assert ids == ["active", "legacy-no-status", "provisioning", "unknown"]


@pytest.mark.asyncio
async def test_include_suspended_keeps_every_tenant_for_inbound_truth_jobs() -> None:
    ids = await _scheduler_academy_ids(_FakeAcademyRepo(_LIFECYCLE), "", include_suspended=True)

    assert ids == [doc["academy_id"] for doc in _LIFECYCLE]


@pytest.mark.asyncio
async def test_a_suspended_fallback_academy_is_not_re_added() -> None:
    academies = _FakeAcademyRepo([{"academy_id": "primary", "status": "suspended"}])

    assert await _scheduler_academy_ids(academies, "primary") == []


@pytest.mark.asyncio
async def test_an_absent_fallback_academy_is_still_added() -> None:
    academies = _FakeAcademyRepo([{"academy_id": "other", "status": "active"}])

    assert await _scheduler_academy_ids(academies, "primary") == ["other", "primary"]


def test_only_the_inbound_truth_jobs_include_suspended_tenants() -> None:
    """The webhook drain and PaymentIntent reconcile keep suspended tenants so
    money Stripe already moved lands in the ledger; nothing else may."""
    import backend.v2.main as main_module

    source = inspect.getsource(main_module)
    assert source.count("include_suspended=True") == 2
    for job in ("process_stripe_webhook_events", "reconcile_stripe_payment_intents"):
        call = re.search(
            rf'_run_isolated_per_academy\(\s*"{job}",\s*await _scheduler_academy_ids\((.*?)\),\s*_',
            source,
            re.S,
        )
        assert call is not None and "include_suspended=True" in call.group(1)


@pytest.mark.asyncio
async def test_academy_repo_reports_status_per_academy() -> None:
    import mongomock_motor

    from backend.v2.contexts.identity.infrastructure.mongo_academy_repo import (
        MongoAcademyRepository,
    )

    db = mongomock_motor.AsyncMongoMockClient()["test"]

    await db["academies"].insert_many(
        [{"academy_id": "a", "status": "suspended"}, {"academy_id": "b"}, {"academy_id": ""}]
    )

    assert await MongoAcademyRepository(db).list_ids_with_status() == [
        ("a", "suspended"),
        ("b", None),
    ]


@pytest.mark.asyncio
async def test_scheduler_academy_ids_uses_configured_runtime_fallback() -> None:
    academies = _FakeAcademyRepo(
        [
            {"academy_id": "academy-a"},
            {"academy_id": "primary-academy"},
        ]
    )

    assert await _scheduler_academy_ids(academies, "primary-academy") == [
        "academy-a",
        "primary-academy",
    ]


def test_scheduler_registers_stripe_payment_intent_reconciliation_job() -> None:
    source = inspect.getsource(_lifespan)

    assert "_reconcile_stripe_payment_intents" in source
    assert 'id="reconcile_stripe_payment_intents"' in source


def test_scheduler_registers_dunning_retry_job() -> None:
    source = inspect.getsource(_lifespan)

    assert "_process_dunning_retries" in source
    assert 'id="process_dunning_retries"' in source


@pytest.mark.parametrize(
    ("job", "minute", "crontab"),
    [
        ("_process_dunning_retries", "minute=5,", "5 * * * *"),
        ("_reconcile_stripe_payment_intents", 'minute="*/10",', "*/10 * * * *"),
        ("_process_stalled_hold_reclaims", 'minute="*/15",', "*/15 * * * *"),
    ],
)
def test_money_timers_run_on_the_wall_clock(job: str, minute: str, crontab: str) -> None:
    """G:jobs_data_infra:3: an interval job's timer restarts at every boot, so
    each deploy pushed the next autopay charge out by up to an hour."""
    from backend.v2.main import SCHEDULED_JOB_MONITORS

    source = inspect.getsource(_lifespan)
    registration = source.split(f"scheduler.add_job(\n        {job},", 1)[1].split(")", 1)[0]
    assert '"cron"' in registration
    assert minute in registration
    assert SCHEDULED_JOB_MONITORS[job.lstrip("_")]["schedule"] == {
        "type": "crontab",
        "value": crontab,
    }


def test_scheduler_registers_monthly_invoice_generation_job() -> None:
    """Issue #288: the 2026-07-01 miss was caused by nothing *generating*
    invoices. Without this registration the whole feature is inert, which is
    exactly the failure mode that shipped."""
    source = inspect.getsource(_lifespan)

    assert "_generate_monthly_invoices" in source
    assert 'id="generate_monthly_invoices"' in source


def test_monthly_invoice_job_runs_daily_and_gates_on_billing_day() -> None:
    """The cron fires every day; the per-academy billing_day decides who is
    generated for. A monthly cron would silently skip any academy configured
    for a day other than the cron's own."""
    source = inspect.getsource(_lifespan)
    job = source.split("_generate_monthly_invoices,", 1)[1].split(")", 1)[0]

    assert '"cron"' in job
    assert "day=" not in job  # daily tick, not a fixed day-of-month
    # Issue #431: the gate is "billing_day has passed", not an exact-day match.
    gate = inspect.getsource(_due_periods)
    assert "if now.day >= billing_day:" in gate
    assert "billing_day != now.day" not in gate


def test_monthly_invoice_job_holds_a_distributed_lease() -> None:
    """Two Fly machines running generation concurrently would race on the same
    invoices; the lease is what keeps exactly one machine generating."""
    source = inspect.getsource(_lifespan)

    assert re.search(r'await _run_leased_job\(\s*"generate_monthly_invoices"', source)
    helper = source.split("async def _run_leased_job(", 1)[1].split("async def ", 1)[0]
    assert "async with job_lease(db, name, ttl, scheduler_worker_id) as acquired:" in helper
    assert "if not acquired:" in helper


def test_scheduler_job_tables_cover_every_registered_job() -> None:
    """The dead-man tables are keyed by APScheduler job id. A job registered
    without a stale threshold would be invisible to the digest, and one without
    a monitor config would KeyError inside the lease at its first tick."""
    from backend.v2.main import SCHEDULED_JOB_MONITORS
    from backend.v2.shared.observability.ops_digest import JOB_STALE_AFTER

    source = inspect.getsource(_lifespan)
    registered = set(re.findall(r'id="(\w+)"', source))

    assert (
        len(registered) == 30
    )  # +level-ups, +evening wins, +report cards, +account deletions, +3 trial nudges, +nurture,
    # +owner alert resend (L9), +referrals (L9 C2), +campaign queue (L11), +pending seats
    assert registered == set(JOB_STALE_AFTER)
    assert registered == set(SCHEDULED_JOB_MONITORS)
    # Every leased wrapper names a registered job, so a typo cannot leave a
    # job leased under one id and monitored under another.
    assert set(re.findall(r'_run_leased_job\(\s*"(\w+)"', source)) == registered


def test_every_scheduled_job_records_a_heartbeat_after_its_body() -> None:
    """The stale-job check reads ``ops_job_runs``; a job that never writes a
    heartbeat is permanently stale, and one that writes it *before* the body
    would look alive while crashing on every tick."""
    source = inspect.getsource(_lifespan)
    helper = source.split("async def _run_leased_job(", 1)[1].split("async def ", 1)[0]

    body_call = helper.index("await body()")
    heartbeat = helper.index("await record_job_run(")
    assert body_call < heartbeat
    # Settings Phase 4: the academy-clock jobs mark their heartbeat as the new
    # code's, so it never reads as the old fixed-hour cron having run today.
    assert "local_clock=name in LOCAL_DAILY_JOBS" in helper
    # Heartbeat-only: it must never clobber the invoice generator's totals.
    assert "meaningful=False" in helper


# --- issue #431: monthly generation catch-up window -------------------------


class _FakeGenerationRuns:
    """Minimal stand-in for the ``billing_generation_runs`` collection."""

    def __init__(self) -> None:
        self.docs: list[dict[str, object]] = []
        self.write_error: Exception | None = None

    async def find_one(
        self,
        query: dict[str, object],
        _projection: dict[str, int] | None = None,
    ) -> dict[str, object] | None:
        for doc in self.docs:
            if all(doc.get(key) == value for key, value in query.items()):
                return doc
        return None

    async def update_one(
        self,
        query: dict[str, object],
        update: dict[str, dict[str, object]],
        upsert: bool = False,
    ) -> None:
        if self.write_error is not None:
            raise self.write_error
        existing = await self.find_one(query)
        if existing is None:
            assert upsert
            existing = dict(update.get("$setOnInsert") or {})
            self.docs.append(existing)
        existing.update(update.get("$set") or {})

    def periods_for(self, academy_id: str) -> list[str]:
        return [str(doc["period"]) for doc in self.docs if doc.get("academy_id") == academy_id]


class _FakeDb:
    def __init__(self) -> None:
        self.generation_runs = _FakeGenerationRuns()

    def __getitem__(self, name: str) -> _FakeGenerationRuns:
        assert name == "billing_generation_runs", name
        return self.generation_runs


class _FakeSettings:
    def __init__(self, billing_day: int) -> None:
        self.billing_day = billing_day


class _FakeResult:
    def __init__(
        self,
        created: int = 0,
        skipped_existing: int = 0,
        failed_repair: int = 0,
        failed_rows: int = 0,
    ) -> None:
        self.created = created
        self.skipped_existing = skipped_existing
        self.failed_repair = failed_repair
        self.failed_rows = failed_rows


def _settings_getter(by_academy: dict[str, object]):
    async def _get() -> object:
        value = by_academy[current_academy_id()]
        if isinstance(value, Exception):
            raise value
        return value

    return _get


def _seed_history(db: _FakeDb, academy_id: str, *periods: str) -> None:
    """Pretend the academy already generated these periods."""
    for period in periods:
        db.generation_runs.docs.append({"academy_id": academy_id, "period": period})


def test_previous_period_wraps_the_year() -> None:
    assert _previous_period("2026-09") == "2026-08"
    assert _previous_period("2026-01") == "2025-12"
    assert _previous_period("2026-11") == "2026-10"


@pytest.mark.asyncio
async def test_catch_up_generates_when_billing_day_already_passed() -> None:
    """The 03:00 run on billing_day failed (nothing recorded). Two days later
    the daily tick must still invoice the month instead of skipping it."""
    db = _FakeDb()
    _seed_history(db, "academy-a", "2026-08")
    calls: list[str] = []

    async def _generate(period: str) -> _FakeResult:
        calls.append(period)
        return _FakeResult(created=4)

    totals = await _run_monthly_invoice_generation(
        db=db,
        academy_ids=["academy-a"],
        get_billing_settings=_settings_getter({"academy-a": _FakeSettings(5)}),
        generate=_generate,
        now=datetime(2026, 9, 7, 3, 0),
    )

    assert calls == ["2026-09"]
    assert totals["created"] == 4
    assert totals["catch_up_run_count"] == 1
    assert db.generation_runs.periods_for("academy-a") == ["2026-08", "2026-09"]


@pytest.mark.asyncio
async def test_no_regeneration_the_day_after_a_successful_run() -> None:
    """Without the run record the catch-up window would re-walk every academy
    every day for the rest of the month."""
    db = _FakeDb()
    _seed_history(db, "academy-a", "2026-08")
    calls: list[str] = []

    async def _generate(period: str) -> _FakeResult:
        calls.append(period)
        return _FakeResult(created=4)

    settings = _settings_getter({"academy-a": _FakeSettings(5)})
    await _run_monthly_invoice_generation(
        db=db,
        academy_ids=["academy-a"],
        get_billing_settings=settings,
        generate=_generate,
        now=datetime(2026, 9, 5, 3, 0),
    )
    totals = await _run_monthly_invoice_generation(
        db=db,
        academy_ids=["academy-a"],
        get_billing_settings=settings,
        generate=_generate,
        now=datetime(2026, 9, 6, 3, 0),
    )

    assert calls == ["2026-09"]  # generated once, not twice
    assert totals["academy_count"] == 0
    assert db.generation_runs.periods_for("academy-a") == ["2026-08", "2026-09"]


@pytest.mark.asyncio
async def test_before_billing_day_nothing_is_generated() -> None:
    db = _FakeDb()
    _seed_history(db, "academy-a", "2026-08")
    calls: list[str] = []

    async def _generate(period: str) -> _FakeResult:
        calls.append(period)
        return _FakeResult(created=1)

    totals = await _run_monthly_invoice_generation(
        db=db,
        academy_ids=["academy-a"],
        get_billing_settings=_settings_getter({"academy-a": _FakeSettings(5)}),
        generate=_generate,
        now=datetime(2026, 9, 4, 3, 0),
    )

    assert calls == []
    assert totals["academy_count"] == 0
    assert db.generation_runs.periods_for("academy-a") == ["2026-08"]


@pytest.mark.asyncio
async def test_unreadable_billing_settings_falls_back_to_the_default_day() -> None:
    """The billing context's rule is that settings "must never block the
    monthly run" — an unreadable doc must degrade to the default billing_day,
    not turn into a permanent silent skip for that academy."""
    db = _FakeDb()
    _seed_history(db, "academy-a", "2026-08")
    calls: list[str] = []

    async def _generate(period: str) -> _FakeResult:
        calls.append(period)
        return _FakeResult(created=2)

    totals = await _run_monthly_invoice_generation(
        db=db,
        academy_ids=["academy-a"],
        get_billing_settings=_settings_getter(
            {"academy-a": RuntimeError("billing_settings unreadable")}
        ),
        generate=_generate,
        # Default billing_day is 1, so the 3rd is past it.
        now=datetime(2026, 9, 3, 3, 0),
    )

    assert calls == ["2026-09"]
    assert totals["created"] == 2


@pytest.mark.asyncio
async def test_one_academys_settings_failure_does_not_abort_the_rest() -> None:
    """The settings read moved inside the per-academy try (issue #431): a
    single unreadable billing_settings document used to abort the whole run,
    silently skipping every academy after it."""
    db = _FakeDb()
    _seed_history(db, "academy-bad", "2026-08")
    _seed_history(db, "academy-good", "2026-08")
    generated: list[str] = []

    async def _generate(period: str) -> _FakeResult:
        generated.append(current_academy_id())
        return _FakeResult(created=2)

    totals = await _run_monthly_invoice_generation(
        db=db,
        academy_ids=["academy-bad", "academy-good"],
        get_billing_settings=_settings_getter(
            {
                "academy-bad": RuntimeError("billing_settings unreadable"),
                "academy-good": _FakeSettings(1),
            }
        ),
        generate=_generate,
        now=datetime(2026, 9, 3, 3, 0),
    )

    assert generated == ["academy-bad", "academy-good"]
    assert totals["academy_count"] == 2
    assert totals["created"] == 4


@pytest.mark.asyncio
async def test_one_academys_generation_failure_does_not_abort_the_rest() -> None:
    db = _FakeDb()
    _seed_history(db, "academy-bad", "2026-08")
    _seed_history(db, "academy-good", "2026-08")
    attempted: list[str] = []

    async def _generate(period: str) -> _FakeResult:
        academy_id = current_academy_id()
        attempted.append(academy_id)
        if academy_id == "academy-bad":
            raise RuntimeError("mongo blip")
        return _FakeResult(created=2)

    totals = await _run_monthly_invoice_generation(
        db=db,
        academy_ids=["academy-bad", "academy-good"],
        get_billing_settings=_settings_getter(
            {"academy-bad": _FakeSettings(1), "academy-good": _FakeSettings(1)}
        ),
        generate=_generate,
        now=datetime(2026, 9, 3, 3, 0),
    )

    assert attempted == ["academy-bad", "academy-good"]
    assert totals["academy_count"] == 1
    assert totals["created"] == 2
    # The failed academy leaves no record for 2026-09, so the next tick retries.
    assert db.generation_runs.periods_for("academy-bad") == ["2026-08"]


@pytest.mark.asyncio
async def test_generation_failure_leaves_no_record_so_the_next_tick_retries() -> None:
    db = _FakeDb()
    _seed_history(db, "academy-a", "2026-08")
    attempts: list[str] = []

    async def _flaky(period: str) -> _FakeResult:
        attempts.append(period)
        if len(attempts) == 1:
            raise RuntimeError("mongo blip")
        return _FakeResult(created=3)

    settings = _settings_getter({"academy-a": _FakeSettings(1)})
    first = await _run_monthly_invoice_generation(
        db=db,
        academy_ids=["academy-a"],
        get_billing_settings=settings,
        generate=_flaky,
        now=datetime(2026, 9, 1, 3, 0),
    )
    assert first["academy_count"] == 0
    assert db.generation_runs.periods_for("academy-a") == ["2026-08"]

    second = await _run_monthly_invoice_generation(
        db=db,
        academy_ids=["academy-a"],
        get_billing_settings=settings,
        generate=_flaky,
        now=datetime(2026, 9, 2, 3, 0),
    )

    assert attempts == ["2026-09", "2026-09"]
    assert second["created"] == 3
    assert second["catch_up_run_count"] == 1


# --- partial failures must not record success -------------------------------


@pytest.mark.asyncio
async def test_partial_run_with_failed_repair_is_not_recorded() -> None:
    """generate_monthly_payments swallows per-enrollment repair failures and
    still returns normally. Recording success there would switch off the daily
    retry for exactly the enrollments that still need it."""
    db = _FakeDb()
    _seed_history(db, "academy-a", "2026-08")
    attempts: list[str] = []

    async def _partial_then_clean(period: str) -> _FakeResult:
        attempts.append(period)
        if len(attempts) == 1:
            return _FakeResult(created=12, failed_repair=1)
        return _FakeResult(created=1)

    settings = _settings_getter({"academy-a": _FakeSettings(1)})
    first = await _run_monthly_invoice_generation(
        db=db,
        academy_ids=["academy-a"],
        get_billing_settings=settings,
        generate=_partial_then_clean,
        now=datetime(2026, 9, 1, 3, 0),
    )

    # The run counted (invoices were created) but was NOT recorded.
    assert first["created"] == 12
    assert first["failed_repair"] == 1
    assert first["partial_run_count"] == 1
    assert db.generation_runs.periods_for("academy-a") == ["2026-08"]

    second = await _run_monthly_invoice_generation(
        db=db,
        academy_ids=["academy-a"],
        get_billing_settings=settings,
        generate=_partial_then_clean,
        now=datetime(2026, 9, 2, 3, 0),
    )

    # Retried, and the clean re-run finally records the period.
    assert attempts == ["2026-09", "2026-09"]
    assert second["partial_run_count"] == 0
    assert db.generation_runs.periods_for("academy-a") == ["2026-08", "2026-09"]


@pytest.mark.asyncio
async def test_a_run_with_a_failed_enrollment_row_is_not_recorded() -> None:
    """G4: the generator now logs and counts a row whose billing raised instead
    of aborting the academy. The period stays unrecorded so the next tick
    retries that row; the rows that worked are idempotent."""
    db = _FakeDb()
    _seed_history(db, "academy-a", "2026-08")

    async def _one_bad_row(period: str) -> _FakeResult:
        return _FakeResult(created=11, failed_rows=1)

    totals = await _run_monthly_invoice_generation(
        db=db,
        academy_ids=["academy-a"],
        get_billing_settings=_settings_getter({"academy-a": _FakeSettings(1)}),
        generate=_one_bad_row,
        now=datetime(2026, 9, 1, 3, 0),
    )

    assert totals["created"] == 11
    assert totals["failed_rows"] == 1
    assert totals["partial_run_count"] == 1
    assert db.generation_runs.periods_for("academy-a") == ["2026-08"]


@pytest.mark.asyncio
async def test_a_late_run_with_a_failed_row_is_still_retried() -> None:
    """A run after billing_day is a catch-up for the CURRENT month: a failed row
    must still leave the month unrecorded, or that family is never billed."""
    db = _FakeDb()
    _seed_history(db, "academy-a", "2026-08")

    async def _one_bad_row(period: str) -> _FakeResult:
        return _FakeResult(created=7, failed_rows=1)

    totals = await _run_monthly_invoice_generation(
        db=db,
        academy_ids=["academy-a"],
        get_billing_settings=_settings_getter({"academy-a": _FakeSettings(1)}),
        generate=_one_bad_row,
        now=datetime(2026, 9, 2, 3, 0),
    )

    assert totals["partial_run_count"] == 1
    assert db.generation_runs.periods_for("academy-a") == ["2026-08"]


# --- run-record write failures are not generation failures ------------------


@pytest.mark.asyncio
async def test_duplicate_key_on_the_run_record_is_benign() -> None:
    """Two machines can race the 0151 unique index across a lease handover.
    The loser must not report a generation failure for a run that created
    invoices, nor drop the academy from the summary."""
    db = _FakeDb()
    _seed_history(db, "academy-a", "2026-08")
    db.generation_runs.write_error = DuplicateKeyError("racing machine won")

    async def _generate(period: str) -> _FakeResult:
        return _FakeResult(created=5)

    totals = await _run_monthly_invoice_generation(
        db=db,
        academy_ids=["academy-a"],
        get_billing_settings=_settings_getter({"academy-a": _FakeSettings(1)}),
        generate=_generate,
        now=datetime(2026, 9, 1, 3, 0),
    )

    assert totals["academy_count"] == 1
    assert totals["created"] == 5


@pytest.mark.asyncio
async def test_run_record_write_blip_does_not_mask_a_successful_generation() -> None:
    db = _FakeDb()
    _seed_history(db, "academy-a", "2026-08")
    db.generation_runs.write_error = RuntimeError("write blip")

    async def _generate(period: str) -> _FakeResult:
        return _FakeResult(created=5)

    totals = await _run_monthly_invoice_generation(
        db=db,
        academy_ids=["academy-a"],
        get_billing_settings=_settings_getter({"academy-a": _FakeSettings(1)}),
        generate=_generate,
        now=datetime(2026, 9, 1, 3, 0),
    )

    # Counted as a successful generation; the lost record only costs a
    # redundant idempotent pass next tick.
    assert totals["academy_count"] == 1
    assert totals["created"] == 5


# --- the catch-up window survives the month boundary ------------------------


@pytest.mark.asyncio
async def test_prior_period_is_caught_up_after_the_month_boundary() -> None:
    """A failure that persists past month end used to lose the month forever:
    ``period`` derives from the same ``now`` as the gate, so on the 1st the
    scheduler only ever looked at the new month."""
    db = _FakeDb()
    _seed_history(db, "academy-a", "2026-07")  # ran in July, lost August
    calls: list[str] = []

    async def _generate(period: str) -> _FakeResult:
        calls.append(period)
        return _FakeResult(created=6)

    totals = await _run_monthly_invoice_generation(
        db=db,
        academy_ids=["academy-a"],
        get_billing_settings=_settings_getter({"academy-a": _FakeSettings(1)}),
        generate=_generate,
        now=datetime(2026, 9, 1, 3, 0),
    )

    # Oldest first: August is repaired before September is generated.
    assert calls == ["2026-08", "2026-09"]
    assert totals["period_run_count"] == 2
    assert totals["catch_up_run_count"] == 1  # August only; September is on time
    assert db.generation_runs.periods_for("academy-a") == ["2026-07", "2026-08", "2026-09"]


@pytest.mark.asyncio
async def test_february_billing_day_28_still_gets_a_catch_up_attempt() -> None:
    """billing_day=28 in February leaves exactly one in-month tick. The prior
    period window is what gives that academy a second chance at all."""
    db = _FakeDb()
    _seed_history(db, "academy-a", "2026-01")
    calls: list[str] = []

    async def _generate(period: str) -> _FakeResult:
        calls.append(period)
        return _FakeResult(created=3)

    totals = await _run_monthly_invoice_generation(
        db=db,
        academy_ids=["academy-a"],
        get_billing_settings=_settings_getter({"academy-a": _FakeSettings(28)}),
        generate=_generate,
        # 1 March: February's only tick (the 28th) failed and left no record.
        now=datetime(2026, 3, 1, 3, 0),
    )

    assert calls == ["2026-02"]  # March is not due yet (billing_day 28)
    assert totals["catch_up_run_count"] == 1
    assert db.generation_runs.periods_for("academy-a") == ["2026-01", "2026-02"]


@pytest.mark.asyncio
async def test_prior_period_is_not_backfilled_without_generation_history() -> None:
    """Guard against retro-invoicing. On first deploy the collection is empty;
    attempting the prior period for every academy would invoice enrollments
    for a month they may not have been enrolled in — generation charges every
    currently-active enrollment for the requested period regardless of when it
    was created."""
    db = _FakeDb()
    calls: list[str] = []

    async def _generate(period: str) -> _FakeResult:
        calls.append(period)
        return _FakeResult(created=7)

    totals = await _run_monthly_invoice_generation(
        db=db,
        academy_ids=["academy-fresh"],
        get_billing_settings=_settings_getter({"academy-fresh": _FakeSettings(1)}),
        generate=_generate,
        now=datetime(2026, 9, 10, 3, 0),
    )

    assert calls == ["2026-09"]  # current period only, no August backfill
    assert totals["period_run_count"] == 1
    assert db.generation_runs.periods_for("academy-fresh") == ["2026-09"]


@pytest.mark.asyncio
async def test_prior_period_is_not_re_attempted_once_recorded() -> None:
    db = _FakeDb()
    _seed_history(db, "academy-a", "2026-08", "2026-09")
    calls: list[str] = []

    async def _generate(period: str) -> _FakeResult:
        calls.append(period)
        return _FakeResult(created=1)

    totals = await _run_monthly_invoice_generation(
        db=db,
        academy_ids=["academy-a"],
        get_billing_settings=_settings_getter({"academy-a": _FakeSettings(1)}),
        generate=_generate,
        now=datetime(2026, 9, 20, 3, 0),
    )

    assert calls == []
    assert totals["academy_count"] == 0


# ---------------------------------------------------------------------------
# Post-generation invoice emails (issue #430)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_generated_invoices_are_emailed_per_academy_and_period() -> None:
    """Generation creating invoices is only half the job — nothing collected
    money until the send pass ran."""
    db = _FakeDb()
    _seed_history(db, "academy-a", "2026-08")
    _seed_history(db, "academy-b", "2026-08")
    sent: list[str] = []

    async def _generate(period: str) -> _FakeResult:
        return _FakeResult(created=2)

    async def _send(period: str) -> dict[str, int]:
        sent.append(period)
        return {"emailed": 2, "email_failed": 0, "skipped_autopay": 1, "autopay_notified": 3}

    totals = await _run_monthly_invoice_generation(
        db=db,
        academy_ids=["academy-a", "academy-b"],
        get_billing_settings=_settings_getter(
            {"academy-a": _FakeSettings(1), "academy-b": _FakeSettings(1)}
        ),
        generate=_generate,
        now=datetime(2026, 9, 5, 3, 0),
        send_invoices=_send,
    )

    assert sent == ["2026-09", "2026-09"]  # once per academy
    assert totals["invoices_emailed"] == 4
    assert totals["invoice_emails_skipped_autopay"] == 2
    assert totals["invoice_emails_failed"] == 0
    assert totals["invoice_autopay_notices_sent"] == 6


@pytest.mark.asyncio
async def test_the_send_pass_runs_on_ticks_that_generate_nothing() -> None:
    """The send pass is its own retry mechanism. `_due_periods` stops yielding
    a period the moment generation is recorded, so gating the emails on it
    would give every month exactly one delivery attempt — one Resend blip on
    billing day and nobody is ever told they owe money."""
    db = _FakeDb()
    _seed_history(db, "academy-a", "2026-08", "2026-09")
    generated: list[str] = []
    sent: list[str] = []

    async def _generate(period: str) -> _FakeResult:
        generated.append(period)
        return _FakeResult(created=1)

    async def _send(period: str) -> dict[str, int]:
        sent.append(period)
        return {"emailed": 1}

    totals = await _run_monthly_invoice_generation(
        db=db,
        academy_ids=["academy-a"],
        get_billing_settings=_settings_getter({"academy-a": _FakeSettings(1)}),
        generate=_generate,
        now=datetime(2026, 9, 20, 3, 0),
        send_invoices=_send,
    )

    assert generated == []  # nothing left to generate this month
    assert sent == ["2026-09"]  # but yesterday's undelivered invoices are retried
    assert totals["invoices_emailed"] == 1


@pytest.mark.asyncio
async def test_a_catch_up_period_is_emailed_on_the_tick_that_generates_it() -> None:
    db = _FakeDb()
    _seed_history(db, "academy-a", "2026-07")
    sent: list[str] = []

    async def _generate(period: str) -> _FakeResult:
        return _FakeResult(created=1)

    async def _send(period: str) -> dict[str, int]:
        sent.append(period)
        return {"emailed": 1}

    await _run_monthly_invoice_generation(
        db=db,
        academy_ids=["academy-a"],
        get_billing_settings=_settings_getter({"academy-a": _FakeSettings(1)}),
        generate=_generate,
        now=datetime(2026, 9, 5, 3, 0),
        send_invoices=_send,
    )

    # August (catch-up) and September, oldest first.
    assert sent == ["2026-08", "2026-09"]


@pytest.mark.asyncio
async def test_a_failing_send_pass_does_not_abort_the_remaining_academies() -> None:
    """An email provider outage must not cost the second academy its invoice
    generation record — that would re-walk every enrollment tomorrow."""
    db = _FakeDb()
    _seed_history(db, "academy-a", "2026-08")
    _seed_history(db, "academy-b", "2026-08")

    async def _generate(period: str) -> _FakeResult:
        return _FakeResult(created=1)

    async def _send(period: str) -> dict[str, int]:
        raise RuntimeError("resend is down")

    totals = await _run_monthly_invoice_generation(
        db=db,
        academy_ids=["academy-a", "academy-b"],
        get_billing_settings=_settings_getter(
            {"academy-a": _FakeSettings(1), "academy-b": _FakeSettings(1)}
        ),
        generate=_generate,
        now=datetime(2026, 9, 5, 3, 0),
        send_invoices=_send,
    )

    assert totals["academy_count"] == 2
    assert totals["created"] == 2
    assert totals["invoices_emailed"] == 0
    # Both academies still recorded generation, so tomorrow's tick will not
    # regenerate — only the undelivered invoices get retried.
    assert db.generation_runs.periods_for("academy-a") == ["2026-08", "2026-09"]
    assert db.generation_runs.periods_for("academy-b") == ["2026-08", "2026-09"]


@pytest.mark.asyncio
async def test_generation_without_a_send_pass_behaves_as_before() -> None:
    db = _FakeDb()
    _seed_history(db, "academy-a", "2026-08")

    async def _generate(period: str) -> _FakeResult:
        return _FakeResult(created=3)

    totals = await _run_monthly_invoice_generation(
        db=db,
        academy_ids=["academy-a"],
        get_billing_settings=_settings_getter({"academy-a": _FakeSettings(1)}),
        generate=_generate,
        now=datetime(2026, 9, 5, 3, 0),
    )

    assert totals["created"] == 3
    assert totals["invoices_emailed"] == 0


# --- G:jobs_data_infra:2: a failed run retries hourly, not tomorrow ---------


async def _one_run(generate, send=None):
    db = _FakeDb()
    _seed_history(db, "academy-a", "2026-08")
    return await _run_monthly_invoice_generation(
        db=db,
        academy_ids=["academy-a"],
        get_billing_settings=_settings_getter({"academy-a": _FakeSettings(1)}),
        generate=generate,
        now=datetime(2026, 9, 1, 3, 0),
        send_invoices=send,
    )


async def _ok(period: str) -> _FakeResult:
    return _FakeResult(created=1)


@pytest.mark.asyncio
async def test_a_clean_run_needs_no_retry() -> None:
    async def _send(period: str) -> dict[str, int]:
        return {"emailed": 1}

    assert _monthly_generation_retry_reason(await _one_run(_ok, _send)) is None


@pytest.mark.asyncio
async def test_a_failed_generation_needs_a_retry() -> None:
    async def _boom(period: str) -> _FakeResult:
        raise RuntimeError("mongo blip")

    reason = _monthly_generation_retry_reason(await _one_run(_boom))
    assert reason == "generation_failed=1"


@pytest.mark.asyncio
async def test_a_partial_generation_needs_a_retry() -> None:
    async def _partial(period: str) -> _FakeResult:
        return _FakeResult(created=3, failed_repair=1)

    assert _monthly_generation_retry_reason(await _one_run(_partial)) == "partial_run_count=1"


@pytest.mark.asyncio
async def test_a_crashed_email_pass_needs_a_retry_but_single_failed_emails_do_not() -> None:
    # A failed email is already recorded as delivery_failed and re-sent by the next
    # run's send pass; retrying for it hourly could re-send an autopay notice.
    async def _some_failed(period: str) -> dict[str, int]:
        return {"emailed": 1, "email_failed": 2}

    async def _send_down(period: str) -> dict[str, int]:
        raise RuntimeError("resend is down")

    assert _monthly_generation_retry_reason(await _one_run(_ok, _some_failed)) is None
    assert (
        _monthly_generation_retry_reason(await _one_run(_ok, _send_down))
        == "invoice_email_pass_failed=1"
    )


def test_the_invoice_job_fails_the_academy_run_when_it_needs_a_retry() -> None:
    """Without the raise, run_daily_at_local_time marks the local day done and
    a 03:00 blip pushes invoices (and every due date) to the next day."""
    source = inspect.getsource(_lifespan)
    body = source.split("async def _generate_monthly_invoices_body", 1)[1].split(
        "await _run_local_daily(", 1
    )[0]
    assert "_monthly_generation_retry_reason(academy_totals)" in body
    assert "raise RuntimeError(" in body


# --- Row 24: no phantom ``default-academy`` tenant in multi-academy mode ------


def _settings(**overrides: object):
    from types import SimpleNamespace

    base: dict[str, object] = {
        "tenancy_mode": "single_academy",
        "primary_academy_id": "acad_blno_badminton",
        "default_academy_id": "default-academy",
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def test_single_academy_scheduler_fallback_is_the_primary_academy() -> None:
    from backend.v2.main import _scheduler_fallback_academy_id

    # BLNO prod: single_academy, PRIMARY_ACADEMY_ID set. Unchanged.
    assert _scheduler_fallback_academy_id(_settings()) == "acad_blno_badminton"


def test_multi_academy_scheduler_has_no_fallback_academy() -> None:
    from backend.v2.main import _scheduler_fallback_academy_id

    assert _scheduler_fallback_academy_id(_settings(tenancy_mode="multi_academy")) == ""


@pytest.mark.asyncio
async def test_single_mode_still_runs_blno_when_the_academies_list_is_empty() -> None:
    from backend.v2.main import _scheduler_fallback_academy_id

    fallback = _scheduler_fallback_academy_id(_settings())
    assert await _scheduler_academy_ids(_FakeAcademyRepo([]), fallback) == ["acad_blno_badminton"]


@pytest.mark.asyncio
async def test_multi_mode_loops_only_real_academies() -> None:
    from backend.v2.main import _scheduler_fallback_academy_id

    fallback = _scheduler_fallback_academy_id(_settings(tenancy_mode="multi_academy"))
    academies = _FakeAcademyRepo([{"academy_id": "academy-a"}, {"academy_id": "academy-b"}])
    assert await _scheduler_academy_ids(academies, fallback) == ["academy-a", "academy-b"]


def test_every_scheduler_loop_uses_the_mode_aware_fallback() -> None:
    import backend.v2.main as main_module

    source = inspect.getsource(main_module)
    calls = [m.start() for m in re.finditer(r"_scheduler_academy_ids\(", source)]
    call_args = [
        source[start : source.index(")", source.index(",", start))]
        for start in calls
        if not source[max(0, start - 10) : start].endswith("def ")
    ]
    assert call_args, "expected scheduler loops"
    offenders = [args for args in call_args if "scheduler_fallback_academy_id" not in args]
    assert not offenders, offenders


# --- First-month billing: daily sweep for enrollments created after billing_day


@pytest.mark.asyncio
async def test_new_enrollment_sweep_runs_once_the_period_is_recorded() -> None:
    """A student added on the 12th, after a billing_day=5 run, is invoiced by
    the next daily tick instead of waiting for next month's run."""
    db = _FakeDb()
    _seed_history(db, "academy-a", "2026-08", "2026-09")
    generated: list[str] = []
    swept: list[str] = []

    async def _generate(period: str) -> _FakeResult:
        generated.append(period)
        return _FakeResult(created=4)

    async def _sweep(period: str) -> _FakeResult:
        swept.append(period)
        return _FakeResult(created=1)

    totals = await _run_monthly_invoice_generation(
        db=db,
        academy_ids=["academy-a"],
        get_billing_settings=_settings_getter({"academy-a": _FakeSettings(5)}),
        generate=_generate,
        now=datetime(2026, 9, 12, 3, 0),
        generate_new_enrollments=_sweep,
    )

    assert generated == []
    # Past the 2nd the prior month is left alone: sweeping it all month would
    # bill old adds staff settled by hand.
    assert swept == ["2026-09"]
    assert totals["new_enrollment_sweep_created"] == 1
    assert _monthly_generation_retry_reason(totals) is None


@pytest.mark.asyncio
async def test_new_enrollment_sweep_waits_for_billing_day() -> None:
    """Before billing_day the period is unrecorded: the billing_day run itself
    will bill every enrollment, new ones included."""
    db = _FakeDb()
    _seed_history(db, "academy-a", "2026-08")
    swept: list[str] = []

    async def _generate(period: str) -> _FakeResult:
        return _FakeResult(created=0)

    async def _sweep(period: str) -> _FakeResult:
        swept.append(period)
        return _FakeResult(created=1)

    await _run_monthly_invoice_generation(
        db=db,
        academy_ids=["academy-a"],
        get_billing_settings=_settings_getter({"academy-a": _FakeSettings(15)}),
        generate=_generate,
        now=datetime(2026, 9, 2, 3, 0),
        generate_new_enrollments=_sweep,
    )

    assert swept == ["2026-08"]  # recorded prior month only


@pytest.mark.asyncio
async def test_new_enrollment_sweep_skips_the_tick_that_just_generated() -> None:
    db = _FakeDb()
    _seed_history(db, "academy-a", "2026-08")
    swept: list[str] = []

    async def _generate(period: str) -> _FakeResult:
        return _FakeResult(created=4)

    async def _sweep(period: str) -> _FakeResult:
        swept.append(period)
        return _FakeResult(created=1)

    await _run_monthly_invoice_generation(
        db=db,
        academy_ids=["academy-a"],
        get_billing_settings=_settings_getter({"academy-a": _FakeSettings(2)}),
        generate=_generate,
        now=datetime(2026, 9, 2, 3, 0),
        generate_new_enrollments=_sweep,
    )

    assert swept == ["2026-08"]  # not the month this tick just generated


@pytest.mark.asyncio
async def test_new_enrollment_sweep_failure_is_counted_not_retried() -> None:
    db = _FakeDb()
    _seed_history(db, "academy-a", "2026-08", "2026-09")

    async def _generate(period: str) -> _FakeResult:
        return _FakeResult(created=0)

    async def _sweep(period: str) -> _FakeResult:
        raise RuntimeError("mongo blip")

    totals = await _run_monthly_invoice_generation(
        db=db,
        academy_ids=["academy-a"],
        get_billing_settings=_settings_getter({"academy-a": _FakeSettings(5)}),
        generate=_generate,
        now=datetime(2026, 9, 12, 3, 0),
        generate_new_enrollments=_sweep,
    )

    assert totals["new_enrollment_sweep_failed"] == 1
    assert _monthly_generation_retry_reason(totals) is None


@pytest.mark.asyncio
async def test_new_enrollment_sweep_covers_prior_month_on_first_days_only() -> None:
    """A last-evening add whose creation-time call failed is swept on the 1st
    or 2nd; on the 3rd the prior month is no longer swept."""
    swept_by_day: dict[int, list[str]] = {}
    for day in (1, 2, 3):
        db = _FakeDb()
        _seed_history(db, "academy-a", "2026-08", "2026-09")
        swept: list[str] = []

        async def _generate(period: str) -> _FakeResult:
            return _FakeResult(created=0)

        async def _sweep(period: str, swept: list[str] = swept) -> _FakeResult:
            swept.append(period)
            return _FakeResult(created=0)

        await _run_monthly_invoice_generation(
            db=db,
            academy_ids=["academy-a"],
            get_billing_settings=_settings_getter({"academy-a": _FakeSettings(28)}),
            generate=_generate,
            now=datetime(2026, 9, day, 3, 0),
            generate_new_enrollments=_sweep,
        )
        swept_by_day[day] = swept

    assert swept_by_day == {
        1: ["2026-08", "2026-09"],
        2: ["2026-08", "2026-09"],
        3: ["2026-09"],
    }
