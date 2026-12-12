"""Daily owner ops digest (issue #428).

Quarantined webhooks, dead-letter events, and dunning terminals accumulate in
Mongo with nothing pointing at them. This module assembles a small
cross-cutting snapshot and renders it as an email body; ``main.py`` owns the
cron job, the lease, and the Resend/stub send port.

Deliberately read-only, cross-tenant, and collection-name-driven (no repository
imports): the digest spans billing, events, and scheduler collections, so
binding it to any one context's repositories would drag a bounded context into
shared/. It is registered as a documented cross-tenant exception in
``v2/tests/test_no_raw_tenant_mongo_access.py``.

Attention-signal design — the subject line must stay actionable:

* ``quarantined`` is a terminal state that needs a human replay, but it is
  *all-time*: one unreplayed event from months ago would otherwise pin the
  subject to "attention needed" forever. The flag therefore uses the windowed
  count; the all-time total still appears in the body.
* ``failed`` is a *transient* retry state — most failed events self-heal on the
  next 60s drain tick — so the raw count is informational only. The flag uses
  the events whose ``next_retry_at`` is well past due, i.e. the ones that are
  genuinely stuck rather than mid-retry.
* Failed digest sends follow the same shape (issue #435): a send that still has
  retries left will very likely land on the next hourly tick, so only the ones
  that burned every attempt raise the flag. A run of those is the visible
  symptom of a Resend key that died after boot, when the boot-time credential
  check can no longer help.

``record_job_run`` is the one write: the monthly invoice generator stores its
totals under ``ops_job_runs`` so the digest can report them even though the
generator ran on a different tick (and possibly a different machine). Every
other scheduled job records a heartbeat-only run through the same helper (see
``_run_leased_job`` in ``main.py``).

Dead-man switch: ``JOB_STALE_AFTER`` is the one table of how long each job may
go without a heartbeat. A job past its window — or with no heartbeat at all —
is a stale job, listed in the digest and counted as an attention item, because
a scheduler job that silently stops firing produces no error for the Sentry
listener to catch. ``/api/v2/healthz`` reads the same table through
:func:`stale_jobs` but only reports it (rule 1 in ``health.py``).

``seed_job_heartbeats`` runs at boot and gives every registered job that has
no ``ops_job_runs`` document yet a heartbeat stamped with the boot time
(``$setOnInsert``, so a real heartbeat is never moved). Without it the first
digest after a deploy — or in any fresh environment — would list every job
whose first tick had not yet come round, including the digest job itself
(its own heartbeat is written after the body that reads the table), as
"never recorded" and flip the subject to "attention needed" for nothing. With
the seed, "stale" means "has not fired for a full window since boot", which is
the signal the switch exists for.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from html import escape
from typing import Any

from motor.motor_asyncio import AsyncIOMotorDatabase

log = logging.getLogger(__name__)

JOB_RUNS_COLLECTION = "ops_job_runs"

INVOICE_GENERATION_JOB = "generate_monthly_invoices"

#: Settings Phase 4: set to the same instant as ``last_tick_at`` by every
#: heartbeat the academy-clock scheduler writes. The pre-Phase-4 fixed-hour
#: crons wrote ``last_tick_at`` alone, so ``last_tick_at != local_clock_tick_at``
#: identifies a heartbeat from the OLD code (``local_clock.
#: seed_markers_from_legacy_heartbeats`` uses it across a rolling deploy).
LOCAL_CLOCK_TICK_FIELD = "local_clock_tick_at"

#: Scheduler-zone hour the ops digest is sent at (``main._lifespan``).
OPS_DIGEST_HOUR = 7


def ops_digest_cycle(scheduler_now: datetime, *, digest_hour: int = OPS_DIGEST_HOUR) -> str:
    """The date of the next ops digest, as of ``scheduler_now`` (scheduler zone).

    Everything recorded between two digests shares one cycle, so the digest
    reports the whole window since the last one, not only its last tick.
    """
    return (scheduler_now + timedelta(hours=24 - digest_hour)).date().isoformat()


LOOKBACK = timedelta(hours=24)
# A `failed` webhook event is mid-retry until its next_retry_at is well past
# due. The drain job ticks every 60s and the dedup backoff tops out well under
# an hour, so anything overdue by this much is stuck, not retrying.
FAILED_STALE_AFTER = timedelta(hours=1)

# Digest-send collections are read by collection name for the same reason the
# webhook counts are: this module deliberately imports no context repository.
DIGEST_SEND_COLLECTIONS = ("coach_digest_sends", "parent_digest_sends")
# Mirror of communications' MAX_DIGEST_SEND_ATTEMPTS. shared/ may not import a
# bounded context, so the value is duplicated here and pinned by
# ``test_ops_alerts.py::test_digest_attempt_ceiling_matches_the_domain``.
DIGEST_ATTEMPT_CEILING = 3

# Dead-man thresholds: the longest a job may go without a heartbeat before it
# is reported stale. Each is the job's own period (see the add_job calls in
# main.py) plus slack for a slow run, a missed tick, or a deploy restart —
# roughly 5x for the fast interval jobs, +2h for the daily crons. Keyed by
# APScheduler job id; ``test_scheduler_job_tables_cover_every_registered_job``
# pins it to the registered jobs.
JOB_STALE_AFTER: dict[str, timedelta] = {
    "process_stripe_webhook_events": timedelta(minutes=5),
    "reconcile_stripe_payment_intents": timedelta(minutes=30),
    "process_dunning_retries": timedelta(hours=3),
    # Issue #774: hourly tick, so three missed ticks is a real stall.
    "send_past_due_reminders": timedelta(hours=3),
    # Settings Phase 4: the per-academy daily jobs (main.LOCAL_DAILY_JOBS)
    # now tick hourly and run once per academy-local day, and every tick
    # writes the heartbeat, so they share the hourly jobs' 3h window.
    "generate_monthly_invoices": timedelta(hours=3),
    "send_coach_daily_digests": timedelta(hours=3),
    "send_parent_daily_digests": timedelta(hours=3),
    "process_scheduled_resume_actions": timedelta(hours=3),
    "process_scheduled_cancellation_actions": timedelta(hours=3),
    "expire_makeup_requests": timedelta(hours=3),
    # Issue #828: hourly waitlist-offer sweep. Three missed ticks is a real
    # stall, and a stalled sweep means held seats nobody can claim.
    "sweep_expired_waitlist_offers": timedelta(hours=3),
    "process_pending_seats": timedelta(minutes=30),
    # Mobile M5 (D3): hourly account-deletion executor.
    "execute_account_deletions": timedelta(hours=3),
    "send_ops_digest": timedelta(hours=26),
    # Issue #697: daily hold sweeps (departures design contract §3.9/§4.3),
    # hourly ticks since Settings Phase 4.
    "expire_due_holds": timedelta(hours=3),
    "send_hold_reminders": timedelta(hours=3),
    # Crash-recovery sweep (contract §3.7); runs every 15 minutes, so a
    # window comfortably above a few missed ticks catches a genuinely
    # stopped scheduler without paging on routine jitter.
    "process_stalled_hold_reclaims": timedelta(hours=1),
    # Issue #778: daily win-back sweep (30/60/90-day milestones).
    "send_win_back_notices": timedelta(hours=3),
    # Roadmap L3c: daily "Trial passed, no registration" follow-ups.
    "create_trial_follow_ups": timedelta(hours=3),
    # Trial nudges (AI strategy Phase 1 #3): hourly ticks, once per local day.
    "send_trial_reminders": timedelta(hours=3),
    "send_trial_no_show_follow_ups": timedelta(hours=3),
    "send_checkout_recovery_notices": timedelta(hours=3),
    # Lead nurture (AI strategy Phase 3 C1): hourly ticks, once per local day.
    "send_nurture_steps": timedelta(hours=3),
    # L9 A6-11: website-lead owner alerts re-sent (hourly ticks, once per local day).
    "resend_due_owner_alerts": timedelta(hours=3),
    # L11 item 7: the background campaign queue (every minute).
    "process_campaign_queue": timedelta(minutes=30),
    # L9 C2: the referral sweep (hourly ticks, once per local day).
    "process_referrals": timedelta(hours=3),
    # Tap-to-master: evening auto-approval of queued level-ups.
    "auto_approve_level_ups": timedelta(hours=3),
    # Issue #776: the owner's daily brief (hourly ticks, once per local day).
    "send_owner_daily_brief": timedelta(hours=3),
    # The parent evening win e-mail (hourly ticks, once per local day at 19:00).
    "send_parent_evening_wins": timedelta(hours=3),
    # The parent monthly report card (hourly ticks, once per local day at 09:00).
    "send_parent_report_cards": timedelta(hours=3),
}


@dataclass(frozen=True)
class StaleJob:
    """A scheduled job whose last heartbeat is older than its threshold."""

    job_id: str
    expected_within: timedelta
    last_tick_at: datetime | None
    #: ``now - last_tick_at``; None when the job never recorded a heartbeat.
    age: timedelta | None


def stale_jobs(last_ticks: Mapping[str, datetime | None], now: datetime) -> list[StaleJob]:
    """Every job in ``JOB_STALE_AFTER`` whose heartbeat is missing or too old.

    ``last_ticks`` maps job id → ``last_tick_at`` (as stored in
    ``ops_job_runs``); jobs absent from the mapping are stale. A job with no
    heartbeat at all is the exact case the switch exists for — a job that was
    registered but never fired — so it is not given the benefit of the doubt.
    Naive stamps are read as UTC, the way Mongo hands them back.

    Ordered as the table is, so the digest lists them in a stable order.
    """
    stale: list[StaleJob] = []
    for job_id, threshold in JOB_STALE_AFTER.items():
        tick = last_ticks.get(job_id)
        if not isinstance(tick, datetime):
            stale.append(StaleJob(job_id, threshold, None, None))
            continue
        if tick.tzinfo is None:
            tick = tick.replace(tzinfo=UTC)
        age = now - tick
        if age > threshold:
            stale.append(StaleJob(job_id, threshold, tick, age))
    return stale


@dataclass(frozen=True)
class OpsDigestSnapshot:
    """Counts behind the daily ops digest. All counts are cross-academy."""

    generated_at: datetime
    lookback_hours: int
    webhooks_quarantined: int = 0
    webhooks_quarantined_recent: int = 0
    webhooks_failed: int = 0
    webhooks_failed_stale: int = 0
    dead_letter_total: int = 0
    dead_letter_recent: int = 0
    dunning_terminals_recent: int = 0
    #: Autopay ladders parked on our side for more than PARKED_STALE_AFTER (A7-1).
    dunning_parked_stale: int = 0
    digest_sends_failed: int = 0
    digest_sends_failed_exhausted: int = 0
    #: Email campaigns still ``sending`` after CAMPAIGN_STUCK_AFTER (L11).
    campaigns_stuck_sending: int = 0
    #: Family bills that look wrong (Billing Health's ledger integrity card).
    ledger_integrity_gaps: int = 0
    last_invoice_run: dict[str, Any] | None = None
    last_invoice_tick_at: datetime | None = None
    #: Last heartbeat per scheduled job, straight from ``ops_job_runs``.
    job_ticks: dict[str, datetime | None] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)

    @property
    def stale_jobs(self) -> list[StaleJob]:
        return stale_jobs(self.job_ticks, self.generated_at)

    @property
    def has_attention_items(self) -> bool:
        """Only *actionable* signals raise the flag — see the module docstring."""
        return bool(
            self.webhooks_quarantined_recent
            or self.webhooks_failed_stale
            or self.dead_letter_recent
            or self.dunning_terminals_recent
            or self.dunning_parked_stale
            or self.digest_sends_failed_exhausted
            or self.campaigns_stuck_sending
            or self.stale_jobs
            or self.errors
        )


async def record_job_run(
    db: AsyncIOMotorDatabase[Any],
    name: str,
    totals: dict[str, Any],
    *,
    meaningful: bool = True,
    local_clock: bool = False,
) -> None:
    """Store the last run summary for ``name`` so the digest can report it.

    ``meaningful=False`` records only the heartbeat: a daily job that ticked but
    had nothing to do (e.g. the invoice generator on the ~29 days a month when
    no academy's billing_day matches) must NOT overwrite the last real run's
    totals with zeros — those totals are the exact signal the digest exists to
    surface.

    ``local_clock=True`` (the academy-clock daily jobs) also stamps
    ``LOCAL_CLOCK_TICK_FIELD`` with the same instant, marking the heartbeat as
    this code's rather than the old fixed-hour cron's.

    Best-effort: a failure here must never abort the job that produced the
    totals.
    """
    now = datetime.now(UTC)
    update: dict[str, Any] = {"last_tick_at": now}
    if local_clock:
        update[LOCAL_CLOCK_TICK_FIELD] = now
    if meaningful:
        update["totals"] = dict(totals)
        update["recorded_at"] = now
    try:
        await db[JOB_RUNS_COLLECTION].update_one({"_id": name}, {"$set": update}, upsert=True)
    except Exception:  # pragma: no cover - defensive
        log.warning("ops_job_run_record_failed job=%s", name, exc_info=True)


async def accumulate_job_run(
    db: AsyncIOMotorDatabase[Any],
    name: str,
    totals: Mapping[str, int],
    *,
    cycle: str,
    period: str | None = None,
) -> None:
    """Add ``totals`` to ``name``'s recorded run for this ops-digest ``cycle``.

    Settings Phase 4: a daily job now runs per academy on hourly ticks, so a
    single day's work is spread over several ticks (BLNO at 03:00 Chicago,
    an LA academy two hours later). Replacing the totals on every meaningful
    tick would leave the digest showing only the last academy's tick. Within
    one ``cycle`` (``ops_digest_cycle``) the counts are summed; the first
    meaningful tick of a new cycle starts them afresh. ``period`` keeps the
    latest billing period seen. Best-effort like ``record_job_run``.
    """
    now = datetime.now(UTC)
    increments = {f"totals.{key}": int(value) for key, value in totals.items()}
    try:
        update: dict[str, Any] = {"$inc": increments, "$set": {"recorded_at": now}}
        if period is not None:
            update["$max"] = {"totals.period": period}
        result = await db[JOB_RUNS_COLLECTION].update_one({"_id": name, "cycle": cycle}, update)
        if result.matched_count:
            return
        fresh: dict[str, Any] = {key: int(value) for key, value in totals.items()}
        if period is not None:
            fresh["period"] = period
        await db[JOB_RUNS_COLLECTION].update_one(
            {"_id": name},
            {"$set": {"totals": fresh, "cycle": cycle, "recorded_at": now}},
            upsert=True,
        )
    except Exception:  # pragma: no cover - defensive
        log.warning("ops_job_run_accumulate_failed job=%s", name, exc_info=True)


async def seed_job_heartbeats(
    db: AsyncIOMotorDatabase[Any],
    *,
    now: datetime | None = None,
) -> None:
    """Give every job in ``JOB_STALE_AFTER`` a boot-time heartbeat if it has none.

    ``$setOnInsert`` only: a job that already has a document keeps its real
    ``last_tick_at`` (a job that stopped ticking before the restart stays
    stale). Best-effort like ``record_job_run`` — a failure here must never
    stop the app from booting; the digest then falls back to listing the
    unseeded jobs, which is noisy but not wrong.
    """
    boot = now or datetime.now(UTC)
    for name in JOB_STALE_AFTER:
        try:
            await db[JOB_RUNS_COLLECTION].update_one(
                {"_id": name},
                # The boot stamp is not a run: mark it as ours so it never
                # reads as the old cron having run today.
                {"$setOnInsert": {"last_tick_at": boot, LOCAL_CLOCK_TICK_FIELD: boot}},
                upsert=True,
            )
        except Exception:  # pragma: no cover - defensive
            log.warning("ops_job_heartbeat_seed_failed job=%s", name, exc_info=True)


def webhook_status_pipeline(since: datetime, stale_before: datetime) -> list[dict[str, Any]]:
    """One pass over the open `stripe_webhook_events` for all four counts."""
    return [
        {"$match": {"status": {"$in": ["quarantined", "failed"]}}},
        {
            "$group": {
                "_id": "$status",
                "total": {"$sum": 1},
                "recent": {"$sum": {"$cond": [{"$gte": ["$last_attempt_at", since]}, 1, 0]}},
                "stale": {"$sum": {"$cond": [{"$lt": ["$next_retry_at", stale_before]}, 1, 0]}},
            }
        },
    ]


async def _webhook_counts(
    db: AsyncIOMotorDatabase[Any], since: datetime, stale_before: datetime
) -> dict[str, int]:
    counts = {
        "webhooks_quarantined": 0,
        "webhooks_quarantined_recent": 0,
        "webhooks_failed": 0,
        "webhooks_failed_stale": 0,
    }
    cursor = db["stripe_webhook_events"].aggregate(webhook_status_pipeline(since, stale_before))
    async for row in cursor:
        if row.get("_id") == "quarantined":
            counts["webhooks_quarantined"] = int(row.get("total") or 0)
            counts["webhooks_quarantined_recent"] = int(row.get("recent") or 0)
        elif row.get("_id") == "failed":
            counts["webhooks_failed"] = int(row.get("total") or 0)
            counts["webhooks_failed_stale"] = int(row.get("stale") or 0)
    return counts


async def _dead_letter_counts(db: AsyncIOMotorDatabase[Any], since: datetime) -> dict[str, int]:
    collection = db["dead_letter_events"]
    # Unfiltered total: the collection's own metadata, no scan.
    total = int(await collection.estimated_document_count())
    recent = int(await collection.count_documents({"created_at": {"$gte": since}}))
    return {"dead_letter_total": total, "dead_letter_recent": recent}


async def _dunning_terminal_count(db: AsyncIOMotorDatabase[Any], since: datetime) -> dict[str, int]:
    # Unindexed by design: every dunning_states index is academy_id-prefixed
    # (migration 0143) and this probe is deliberately cross-tenant. At current
    # volume (hundreds of rows) a daily collection scan is cheaper than
    # carrying an index that only this once-a-day query would use.
    count = await db["dunning_states"].count_documents(
        {"status": "dunned", "terminal_at": {"$gte": since}}
    )
    return {"dunning_terminals_recent": int(count)}


#: Mirrors billing ``domain.dunning.PARK_REASONS_NEEDING_ATTENTION``; shared may not
#: import a context. ACH debits settling and open checkouts are not faults.
_PARK_REASONS_NEEDING_ATTENTION = (
    "attempt_indeterminate",
    "charge_technical_failure",
    "connected_account_not_ready",
    "existing_charge_needs_review",
    "stripe_not_configured",
    "stripe_unavailable",
    "technical_failure_capped",
)
PARKED_STALE_AFTER = timedelta(hours=2)


async def _dunning_parked_count(db: AsyncIOMotorDatabase[Any], now: datetime) -> dict[str, int]:
    """Ladders that could not charge for a reason on our side and are still stuck.

    A parked rung retries every tick, so one still parked after two hours will not
    clear by itself. Rows parked before ``parked_since`` existed (null) count too.
    Cross-tenant and unindexed for the same reason as the terminal count.
    """
    count = await db["dunning_states"].count_documents(
        {
            "status": "active",
            "next_attempt_at": None,
            "suppression_reason": {"$in": list(_PARK_REASONS_NEEDING_ATTENTION)},
            "$or": [
                {"parked_since": None},
                {"parked_since": {"$lte": now - PARKED_STALE_AFTER}},
            ],
        }
    )
    return {"dunning_parked_stale": int(count)}


async def _digest_send_failure_counts(
    db: AsyncIOMotorDatabase[Any], since: datetime
) -> dict[str, int]:
    """Failed coach + parent digest sends in the window.

    ``digest_sends_failed`` includes rows that will retry on the next hourly
    tick; ``digest_sends_failed_exhausted`` counts only the ones that used every
    attempt, which is the number that means "someone lost their digest today".

    Rows flagged ``retryable: false`` are excluded from the actionable count:
    they are recipients with no e-mail address on file, a standing data problem
    that regenerates daily. Counting them would pin the digest's subject line to
    "attention needed" forever over something no send will ever fix. They still
    appear in the informational total and in the admin delivery log.
    """
    failed = 0
    exhausted = 0
    for name in DIGEST_SEND_COLLECTIONS:
        base = {"status": "failed", "created_at": {"$gte": since}}
        failed += int(await db[name].count_documents(base))
        exhausted += int(
            await db[name].count_documents(
                {
                    **base,
                    "attempt_count": {"$gte": DIGEST_ATTEMPT_CEILING},
                    # `$ne: False` so rows predating the field still count.
                    "retryable": {"$ne": False},
                }
            )
        )
    return {
        "digest_sends_failed": failed,
        "digest_sends_failed_exhausted": exhausted,
    }


CAMPAIGN_STUCK_AFTER = timedelta(minutes=30)


async def _campaigns_stuck_count(db: AsyncIOMotorDatabase[Any], now: datetime) -> dict[str, int]:
    """Campaigns still ``sending`` long after they started. Nothing resumes an
    inline campaign whose request died (mid-send, or before the hand-off to the
    background queue), and no admin page lists it, so this is where it shows.
    A very large background campaign still draining also lands here.
    Cross-tenant on purpose, like every count in the digest."""
    count = await db["message_campaigns"].count_documents(
        {"status": "sending", "created_at": {"$lte": now - CAMPAIGN_STUCK_AFTER}}
    )
    return {"campaigns_stuck_sending": int(count)}


async def collect_ops_digest(
    db: AsyncIOMotorDatabase[Any],
    *,
    now: datetime | None = None,
    lookback: timedelta = LOOKBACK,
    ledger_integrity: Callable[[], Awaitable[dict[str, int]]] | None = None,
) -> OpsDigestSnapshot:
    """Read the counts behind the digest.

    Probes run concurrently and each is isolated: one unreadable collection
    degrades to a note in ``errors`` rather than losing the whole digest — a
    partially readable database is exactly when the owner most needs the email.
    """
    generated_at = now or datetime.now(UTC)
    since = generated_at - lookback
    stale_before = generated_at - FAILED_STALE_AFTER

    probes: list[tuple[str, Any]] = [
        ("webhooks", _webhook_counts(db, since, stale_before)),
        ("dead_letter", _dead_letter_counts(db, since)),
        ("dunning_terminals", _dunning_terminal_count(db, since)),
        ("dunning_parked", _dunning_parked_count(db, generated_at)),
        ("digest_sends", _digest_send_failure_counts(db, since)),
        ("campaigns_stuck", _campaigns_stuck_count(db, generated_at)),
        ("last_invoice_run", _last_invoice_run(db)),
        ("job_ticks", _job_ticks(db)),
    ]
    if ledger_integrity is not None:
        # Billing's own check, injected: shared/ cannot import a context.
        probes.append(("ledger_integrity", ledger_integrity()))
    results = await asyncio.gather(*(coro for _, coro in probes), return_exceptions=True)

    values: dict[str, int] = {}
    errors: list[str] = []
    last_invoice_run: dict[str, Any] | None = None
    last_invoice_tick_at: datetime | None = None
    job_ticks: dict[str, datetime | None] = {}
    for (label, _), result in zip(probes, results, strict=True):
        if isinstance(result, BaseException):
            errors.append(f"{label}: {result}")
            continue
        if label == "last_invoice_run":
            last_invoice_run = result.get("run") if result else None
            last_invoice_tick_at = result.get("last_tick_at") if result else None
            continue
        if label == "job_ticks":
            job_ticks = result
            continue
        values.update(result)

    return OpsDigestSnapshot(
        generated_at=generated_at,
        lookback_hours=int(lookback.total_seconds() // 3600),
        last_invoice_run=last_invoice_run,
        last_invoice_tick_at=last_invoice_tick_at,
        job_ticks=job_ticks,
        errors=errors,
        **values,
    )


async def _last_invoice_run(db: AsyncIOMotorDatabase[Any]) -> dict[str, Any]:
    doc = await db[JOB_RUNS_COLLECTION].find_one({"_id": INVOICE_GENERATION_JOB})
    if not doc:
        return {}
    run = None
    if doc.get("totals") is not None or doc.get("recorded_at") is not None:
        run = {
            "recorded_at": doc.get("recorded_at"),
            "totals": dict(doc.get("totals") or {}),
        }
    return {"run": run, "last_tick_at": doc.get("last_tick_at")}


async def _job_ticks(db: AsyncIOMotorDatabase[Any]) -> dict[str, datetime | None]:
    """``last_tick_at`` per job id — the whole ``ops_job_runs`` collection."""
    cursor = db[JOB_RUNS_COLLECTION].find({}, {"last_tick_at": 1})
    ticks: dict[str, datetime | None] = {}
    async for doc in cursor:
        name = doc.get("_id")
        if isinstance(name, str):
            ticks[name] = doc.get("last_tick_at")
    return ticks


def render_ops_digest(snapshot: OpsDigestSnapshot) -> tuple[str, str]:
    """Return ``(subject, html_body)`` for the digest email.

    The date label is taken from ``generated_at`` verbatim, so the caller must
    pass a ``now`` in the scheduler timezone — a UTC stamp would put yesterday's
    date on a 07:00 email in any UTC+ deployment.
    """
    date_label = snapshot.generated_at.strftime("%Y-%m-%d")
    if snapshot.has_attention_items:
        subject = f"Ops digest {date_label} — attention needed"
    else:
        subject = f"Ops digest {date_label} — all clear"

    window = f"last {snapshot.lookback_hours}h"
    rows = [
        ("Stripe webhooks quarantined", snapshot.webhooks_quarantined_recent, window, True),
        ("Stripe webhooks quarantined", snapshot.webhooks_quarantined, "all time", False),
        ("Stripe webhooks failed (stuck)", snapshot.webhooks_failed_stale, "retry overdue", True),
        ("Stripe webhooks failed", snapshot.webhooks_failed, "incl. mid-retry", False),
        ("Dead-letter events", snapshot.dead_letter_recent, window, True),
        ("Dead-letter events", snapshot.dead_letter_total, "all time", False),
        ("Dunning terminals", snapshot.dunning_terminals_recent, window, True),
        ("Autopay charges parked (our side)", snapshot.dunning_parked_stale, "over 2h", True),
        (
            "Digest sends failed (no retries left)",
            snapshot.digest_sends_failed_exhausted,
            window,
            True,
        ),
        ("Digest sends failed", snapshot.digest_sends_failed, "incl. will-retry", False),
        ("Email campaigns stuck sending", snapshot.campaigns_stuck_sending, "over 30m", True),
        (
            "Family bills that look wrong (see Billing Health)",
            snapshot.ledger_integrity_gaps,
            "now",
            # A standing count: it would pin the subject (see the module docstring).
            False,
        ),
    ]
    row_html = "".join(
        f"<tr><td>{escape(label)}</td><td align='right'>"
        f"{f'<strong>{count}</strong>' if actionable else count}</td>"
        f"<td>{escape(note)}</td></tr>"
        for label, count, note, actionable in rows
    )

    parts = [
        f"<h2>Ops digest — {escape(date_label)}</h2>",
        "<table cellpadding='6' cellspacing='0' border='0'>",
        "<tr><th align='left'>Signal</th><th align='right'>Count</th>",
        "<th align='left'>Window</th></tr>",
        row_html,
        "</table>",
        _render_stale_jobs(snapshot),
        _render_invoice_run(snapshot),
    ]
    if snapshot.errors:
        error_items = "".join(f"<li>{escape(item)}</li>" for item in snapshot.errors)
        parts.append(f"<h3>Digest collection errors</h3><ul>{error_items}</ul>")
    if not snapshot.has_attention_items:
        parts.append("<p>Nothing new needs attention in the last 24 hours.</p>")
    return subject, "".join(parts)


def _render_stale_jobs(snapshot: OpsDigestSnapshot) -> str:
    """The dead-man section: jobs that stopped ticking, or never started.

    Listed by name with the window they were expected inside and the last
    heartbeat, so the reader can tell "never ran since the deploy" from
    "ran yesterday and then stopped".
    """
    stale = snapshot.stale_jobs
    if not stale:
        return (
            f"<h3>Scheduled jobs</h3><p>All {len(JOB_STALE_AFTER)} scheduled jobs "
            "reported a heartbeat within their expected window.</p>"
        )
    items = "".join(
        f"<li><strong>{escape(job.job_id)}</strong> — expected within "
        f"{escape(_window(job.expected_within))}; last heartbeat "
        f"{escape(_stamp(job.last_tick_at)) if job.last_tick_at else 'never recorded'}"
        f"{f' ({escape(_window(job.age))} ago)' if job.age is not None else ''}</li>"
        for job in stale
    )
    return f"<h3>Scheduled jobs NOT ticking ({len(stale)})</h3><ul>{items}</ul>"


def _window(delta: timedelta) -> str:
    minutes = int(delta.total_seconds() // 60)
    if minutes < 60:
        return f"{minutes}m"
    hours, rem = divmod(minutes, 60)
    return f"{hours}h" if not rem else f"{hours}h{rem:02d}m"


def _render_invoice_run(snapshot: OpsDigestSnapshot) -> str:
    """Job-level view of the invoice generator.

    Distinct from the per-(academy, period) rows in ``billing_generation_runs``,
    which drive the catch-up gate: this section answers "did the scheduled job
    run, and what did the last run that actually generated anything do". The
    heartbeat line is what makes a job that stopped ticking visible at all.
    """
    run = snapshot.last_invoice_run
    tick = snapshot.last_invoice_tick_at
    tick_line = f"<p>Last generation tick: {escape(_stamp(tick))}.</p>" if tick is not None else ""
    if not run:
        return f"<h3>Last invoice generation</h3><p>No recorded run.</p>{tick_line}"
    totals = run.get("totals") or {}
    when = _stamp(run.get("recorded_at"))
    if not totals:
        return f"<h3>Last invoice generation</h3><p>{escape(when)} — no counts recorded.</p>{tick_line}"
    items = "".join(
        f"<li>{escape(str(key))}: {escape(str(value))}</li>"
        for key, value in sorted(totals.items())
    )
    return f"<h3>Last invoice generation ({escape(when)})</h3><ul>{items}</ul>{tick_line}"


def _stamp(value: Any) -> str:
    return value.isoformat() if isinstance(value, datetime) else str(value)
