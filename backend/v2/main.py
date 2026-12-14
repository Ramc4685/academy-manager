"""Composition root for the v2 FastAPI app.

Wires shared infrastructure (config, logging, tracing, mongo, outbox,
dispatcher) and mounts persona route packages. No business logic here — only
glue.

Run standalone::

    uvicorn backend.v2.main:app --reload --port 8001
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import os
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

from apscheduler.events import EVENT_JOB_ERROR, EVENT_JOB_MISSED
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import FastAPI, Request, Response
from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorDatabase
from pymongo.errors import DuplicateKeyError
from starlette.middleware.cors import CORSMiddleware

from backend.v2.composition.academy_inbox import compose_academy_inbox
from backend.v2.composition.admin import AcademyPortalUrlAdapter, compose_admin
from backend.v2.composition.admin_platform_fee import compose_admin_platform_fee
from backend.v2.composition.audit_log import compose_admin_audit_log
from backend.v2.composition.billing_health import compose_admin_billing_health
from backend.v2.composition.billing_rules import compose_admin_billing_rules
from backend.v2.composition.coach import compose_coach
from backend.v2.composition.collections import compose_admin_collections
from backend.v2.composition.digests import (
    _REAL_EMAIL_ENVS as REAL_EMAIL_ENVS,
)
from backend.v2.composition.digests import (
    _build_email_sender,
    compose_delivery_problems,
    compose_email_credential_probe,
    compose_ingest_email_provider_event,
    compose_list_email_suppressions,
    compose_ops_digest_sender,
    compose_process_campaign_queue,
    compose_release_email_suppression,
    compose_send_coach_daily_digest,
    compose_send_parent_daily_digest,
    digest_due_date,
    missing_digest_claim_indexes,
    resolve_digest_schedule,
)
from backend.v2.composition.email_adapters import build_user_facing_invite_sender
from backend.v2.composition.enrollment_billing import compose_admin_enrollment_billing
from backend.v2.composition.families import compose_admin_families
from backend.v2.composition.families_crm import compose_admin_family_index
from backend.v2.composition.family_offers import compose_admin_family_offers
from backend.v2.composition.family_record import compose_admin_family_record
from backend.v2.composition.late_fees import compose_apply_late_fees
from backend.v2.composition.month_close import compose_admin_month_close
from backend.v2.composition.overdue_families import compose_overdue_families
from backend.v2.composition.owner import compose_owner
from backend.v2.composition.owner_brief import send_owner_daily_briefs
from backend.v2.composition.parent import compose_parent, compose_parent_webhook_handler
from backend.v2.composition.payment_methods import compose_admin_payment_methods
from backend.v2.composition.platform_application_fee import (
    compose_default_application_fee_assigner,
)
from backend.v2.composition.platform_billing_identity import compose_invoice_prefix_assigner
from backend.v2.composition.pricing import compose_admin_pricing
from backend.v2.composition.prospect_email import compose_unsubscribe_prospect
from backend.v2.composition.public_page_admin import compose_admin_public_page
from backend.v2.composition.public_page_read import compose_public_page_read
from backend.v2.composition.public_trial_requests import compose_public_trial_requests
from backend.v2.composition.push import _build_push_sender, compose_message_push
from backend.v2.composition.referrals import compose_referrals
from backend.v2.composition.report_exports import compose_report_exports
from backend.v2.composition.student import compose_student
from backend.v2.composition.unbilled_students import compose_unbilled_students
from backend.v2.composition.waitlist_offers import (
    compose_decline_waitlist_offer,
    compose_sweep_expired_waitlist_offers,
)
from backend.v2.composition.waiver_assignment import compose_admin_student_waivers
from backend.v2.contexts.billing.application.ports import StripeGateway
from backend.v2.contexts.billing.application.use_cases.admin_payment_ops import (
    GenerateMonthlyPayments,
    GenerateMonthlyPaymentsCommand,
)
from backend.v2.contexts.billing.application.use_cases.connect_onboarding import (
    StartConnectOnboarding,
)
from backend.v2.contexts.billing.application.use_cases.reconcile_stripe_payment_intents import (
    ReconcileStripePaymentIntents,
)
from backend.v2.contexts.billing.domain.billing_settings import BillingSettings
from backend.v2.contexts.billing.infrastructure.house_academy import configure_house_academy
from backend.v2.contexts.billing.infrastructure.mongo_academy_billing_region import (
    MongoAcademyBillingRegionReader,
)
from backend.v2.contexts.billing.infrastructure.mongo_billing_ledger_repo import (
    MongoBillingLedgerRepository,
)
from backend.v2.contexts.billing.infrastructure.mongo_billing_reconciliation_run_repo import (
    MongoBillingReconciliationRunRepository,
)
from backend.v2.contexts.billing.infrastructure.mongo_billing_settings_repo import (
    MongoBillingSettingsRepository,
)
from backend.v2.contexts.billing.infrastructure.mongo_connected_account_repo import (
    MongoConnectedAccountRepository,
)
from backend.v2.contexts.billing.infrastructure.mongo_dunning_state_repo import (
    MongoDunningStateRepository,
)
from backend.v2.contexts.billing.infrastructure.mongo_ledger_integrity import (
    count_ledger_integrity_gaps,
)
from backend.v2.contexts.billing.infrastructure.mongo_monthly_billing import (
    MONTHLY_GENERATION_RUNS_COLLECTION,
)
from backend.v2.contexts.communications.application.ports import ResolvedRecipient
from backend.v2.contexts.communications.application.use_cases.get_email_preferences import (
    GetEmailPreferences,
)
from backend.v2.contexts.communications.application.use_cases.register_push_device import (
    RegisterPushDevice,
)
from backend.v2.contexts.communications.application.use_cases.resolve_unsubscribe_token import (
    ResolveUnsubscribeToken,
)
from backend.v2.contexts.communications.application.use_cases.send_coach_daily_digest import (
    SendCoachDailyDigestCommand,
)
from backend.v2.contexts.communications.application.use_cases.send_parent_daily_digest import (
    SendParentDailyDigestCommand,
)
from backend.v2.contexts.communications.application.use_cases.send_parent_evening_wins import (
    SendParentEveningWinsCommand,
)
from backend.v2.contexts.communications.application.use_cases.send_parent_report_cards import (
    SendParentReportCardsCommand,
)
from backend.v2.contexts.communications.application.use_cases.send_push_to_user import (
    SendPushToUser,
)
from backend.v2.contexts.communications.application.use_cases.set_email_preferences import (
    SetEmailPreferences,
)
from backend.v2.contexts.communications.application.use_cases.unregister_push_device import (
    ForgetPushDevices,
    UnregisterPushDevice,
)
from backend.v2.contexts.communications.infrastructure.mongo_email_preference_repo import (
    MongoEmailPreferenceRepository,
)
from backend.v2.contexts.communications.infrastructure.mongo_push_device_repo import (
    MongoPushDeviceRepository,
)
from backend.v2.contexts.communications.infrastructure.mongo_push_token_audit import (
    MongoPushTokenAudit,
)
from backend.v2.contexts.identity.application.list_my_memberships_use_case import (
    ListMyMembershipsUseCase,
)
from backend.v2.contexts.identity.application.use_cases.bootstrap_academy import (
    BootstrapAcademy,
)
from backend.v2.contexts.identity.application.use_cases.cancel_account_deletion import (
    CancelAccountDeletion,
)
from backend.v2.contexts.identity.application.use_cases.list_account_deletions import (
    ListAccountDeletions,
)
from backend.v2.contexts.identity.application.use_cases.load_auth_claims import (
    LoadAuthClaims,
)
from backend.v2.contexts.identity.application.use_cases.register_public_parent import (
    RegisterPublicParent,
)
from backend.v2.contexts.identity.application.use_cases.request_account_deletion import (
    RequestAccountDeletion,
)
from backend.v2.contexts.identity.application.use_cases.send_password_reset_email import (
    SendPasswordResetEmail,
)
from backend.v2.contexts.identity.application.use_cases.send_registration_verification_email import (
    SendRegistrationVerificationEmail,
)
from backend.v2.contexts.identity.domain.models import (
    AcademyMembership,
    PlatformRole,
    User,
)
from backend.v2.contexts.identity.infrastructure.firebase_admin_adapter import (
    get_firebase_admin_adapter,
)
from backend.v2.contexts.identity.infrastructure.firebase_storage_media_store import (
    FirebaseStorageMediaStore,
    firebase_url_base,
)
from backend.v2.contexts.identity.infrastructure.firebase_token_verifier import (
    FirebaseTokenVerifier,
)
from backend.v2.contexts.identity.infrastructure.mongo_academy_repo import (
    MongoAcademyRepository,
)
from backend.v2.contexts.identity.infrastructure.mongo_account_deletion_store import (
    MongoAccountDeletionStore,
)
from backend.v2.contexts.identity.infrastructure.mongo_bootstrap_store import (
    MongoTenantBootstrapStore,
)
from backend.v2.contexts.identity.infrastructure.mongo_login_audit_recorder import (
    MongoLoginAuditRecorder,
)
from backend.v2.contexts.identity.infrastructure.mongo_membership_repo import (
    MongoMembershipRepository,
)
from backend.v2.contexts.identity.infrastructure.mongo_user_repo import (
    MongoUserRepository,
)
from backend.v2.contexts.identity.infrastructure.mongo_verification_email_cooldown import (
    MongoVerificationEmailCooldown,
)
from backend.v2.contexts.platform.application.use_cases.tenant_lifecycle import (
    TenantLifecycleService,
)
from backend.v2.contexts.platform.audit.application.use_cases import (
    PlatformAuditService,
    RecordPlatformAuditEventCommand,
)
from backend.v2.contexts.platform.audit.infrastructure.mongo_platform_audit_repo import (
    MongoPlatformAuditRepository,
)
from backend.v2.contexts.platform.billing.infrastructure.composition import (
    build_platform_billing_use_cases,
)
from backend.v2.contexts.platform.governance.application.use_cases import (
    TenantGovernanceService,
)
from backend.v2.contexts.platform.governance.infrastructure.mongo_governance_store import (
    MongoGovernanceStore,
)
from backend.v2.contexts.platform.infrastructure.mongo_tenant_lifecycle_repo import (
    MongoTenantLifecycleRepository,
)
from backend.v2.interfaces.admin.progress_routes import resolve_certificate_display
from backend.v2.interfaces.admin.router import router as admin_router
from backend.v2.interfaces.calendar_feed_routes import router as calendar_feed_router
from backend.v2.interfaces.coach.router import router as coach_router
from backend.v2.interfaces.email_webhook_routes import router as email_webhook_router
from backend.v2.interfaces.me_routes import router as me_router
from backend.v2.interfaces.owner.router import router as owner_router
from backend.v2.interfaces.parent.router import router as parent_router
from backend.v2.interfaces.password_reset_routes import router as password_reset_router
from backend.v2.interfaces.platform.router import router as platform_router
from backend.v2.interfaces.public.router import router as public_router
from backend.v2.interfaces.registration_routes import router as registration_router
from backend.v2.interfaces.student.router import router as student_router
from backend.v2.interfaces.unsubscribe_routes import router as unsubscribe_router
from backend.v2.migrations import run_pending_migrations
from backend.v2.shared.auth.middleware import LoadTenantOriginsCallable, TenancyMiddleware
from backend.v2.shared.caching import TTLCache
from backend.v2.shared.comms.email_brand import AcademyEmailBrands
from backend.v2.shared.config import Settings, get_settings
from backend.v2.shared.events import EventDispatcher, MongoOutbox
from backend.v2.shared.http import (
    InMemoryRateLimitMiddleware,
    StripeSessionRateLimitMiddleware,
    register_exception_handlers,
)
from backend.v2.shared.idempotency.mongo_store import MongoIdempotencyStore
from backend.v2.shared.observability import (
    RequestContextMiddleware,
    RequestLogMiddleware,
    configure_error_tracking,
    configure_logging,
    configure_tracing,
)
from backend.v2.shared.observability.health import build_health_report, watch_for_dead_workers
from backend.v2.shared.observability.ops_alerts import (
    capture_message,
    cron_checkin,
    handle_scheduler_job_event,
    warn_if_ops_alert_email_missing,
)
from backend.v2.shared.observability.ops_digest import (
    INVOICE_GENERATION_JOB,
    JOB_STALE_AFTER,
    OPS_DIGEST_HOUR,
    accumulate_job_run,
    collect_ops_digest,
    ops_digest_cycle,
    record_job_run,
    render_ops_digest,
    seed_job_heartbeats,
)
from backend.v2.shared.scheduling import job_lease
from backend.v2.shared.scheduling.local_clock import (
    MAX_ATTEMPTS as LOCAL_CLOCK_MAX_ATTEMPTS,
)
from backend.v2.shared.scheduling.local_clock import (
    LocalDailyRunSummary,
    LocalDailyTime,
    run_daily_at_local_time,
    seed_markers_from_legacy_heartbeats,
)
from backend.v2.shared.tenancy.context import current_tenant_origins, tenant_scope
from backend.v2.shared.tenancy.lookup_cache import CachingAcademyLookup
from backend.v2.shared.tenancy.origins import TenantOriginsResolver
from backend.v2.shared.tenancy.resolver import (
    PROXY_AUTH_HEADER,
    TenantResolutionError,
    TenantResolver,
)
from backend.v2.shared.time.academy_timezone import (
    academy_clock_timezone,
    academy_timezone_lookup,
    resolve_academy_clock_timezone,
)

log = logging.getLogger(__name__)

#: Sentry Crons ``monitor_config`` per scheduled job, minus the timezone (which
#: ``cron_checkin`` stamps from ``settings.scheduler_tz``). Must mirror the
#: ``scheduler.add_job`` calls in ``_lifespan``; ``checkin_margin`` and
#: ``max_runtime`` are minutes. Only the ids in ``settings.sentry_cron_jobs``
#: actually check in — the rest are covered by the ops digest's stale-job
#: section, whose thresholds live in ``ops_digest.JOB_STALE_AFTER``.
#: The ``LOCAL_DAILY_JOBS`` entries are hourly crontabs (Settings Phase 4):
#: they check in on every tick, including the ticks where no academy is due,
#: so a monitor never expects a once-a-day check-in and never reports a miss
#: for an hour that had nothing to do.
#: Academy-local hour the past-due reminder sweep runs (issue #774). Morning,
#: not midnight: a reminder that lands at 9am local is read the same day.
_PAST_DUE_REMINDER_LOCAL_HOUR = 9

#: Settings Phase 4 (HARDCODED #8): the daily jobs that run at a fixed
#: wall-clock time, now on EACH ACADEMY's clock (``academies.timezone``, else
#: ``LEGACY_FALLBACK_TIMEZONE``). Each ticks hourly at the minute below and
#: runs once per academy-local date once the local time reaches the target
#: (``shared/scheduling/local_clock.py``). The times are the old
#: scheduler-zone cron times, so an academy on the production scheduler zone
#: (BLNO) fires exactly when it did before. The hourly ``minute=`` in
#: ``_lifespan`` must equal each target's minute.
LOCAL_DAILY_JOBS: dict[str, LocalDailyTime] = {
    "process_scheduled_resume_actions": LocalDailyTime(2, 0),
    "expire_makeup_requests": LocalDailyTime(2, 30),
    "expire_due_holds": LocalDailyTime(2, 45),
    "generate_monthly_invoices": LocalDailyTime(3, 0),
    "send_hold_reminders": LocalDailyTime(4, 0),
    "send_win_back_notices": LocalDailyTime(4, 30),
    "create_trial_follow_ups": LocalDailyTime(4, 50),
    "send_owner_daily_brief": LocalDailyTime(7, 30),
    # Trial nudges (AI strategy Phase 1 #3): no-show follow-up and checkout
    # recovery mid-morning; the reminder the afternoon before the trial.
    "send_trial_no_show_follow_ups": LocalDailyTime(10, 0),
    "send_checkout_recovery_notices": LocalDailyTime(10, 10),
    # Lead nurture (AI strategy Phase 3 C1): the day 2/7/21 steps mid-morning.
    "send_nurture_steps": LocalDailyTime(10, 25),
    # L9 A6-11: website-lead owner alerts whose background send never landed.
    "resend_due_owner_alerts": LocalDailyTime(9, 40),
    # L9 C2: the referral sweep (records, qualifies and grants referrals).
    "process_referrals": LocalDailyTime(6, 15),
    "send_trial_reminders": LocalDailyTime(16, 0),
    # Monthly report card: the job runs daily but only sends on the 1st.
    "send_parent_report_cards": LocalDailyTime(9, 0),
    "send_past_due_reminders": LocalDailyTime(_PAST_DUE_REMINDER_LOCAL_HOUR, 20),
    # Evening, so a coach's mistaken tap can be undone the same day.
    "auto_approve_level_ups": LocalDailyTime(18, 30),
    # After the 18:30 evening level-up sweep, so a level finished today is
    # celebrated with its certificate in the same e-mail.
    "send_parent_evening_wins": LocalDailyTime(19, 0),
}

#: Per-local-day claim budget for the jobs whose body is NOT safe to repeat
#: (default ``local_clock.MAX_ATTEMPTS``). The owner brief records no
#: per-recipient send, so a re-run after a failure, a crash or a deploy that
#: cancels it mid-send would mail the owners already sent: it gets one claim
#: per academy-local day, and a failed day is reported, not retried.
LOCAL_DAILY_JOB_MAX_ATTEMPTS: dict[str, int] = {"send_owner_daily_brief": 1}

#: Local daily jobs whose OLD cron ticked every hour (doing its work at one
#: hour), so an old heartbeat proves "old code was alive", not "it ran":
#: the cutover seed only trusts one at or after the local target.
LEGACY_HOURLY_LOCAL_JOBS: frozenset[str] = frozenset({"send_past_due_reminders"})


async def run_local_daily_job(
    db: Any,
    job: str,
    *,
    academy_ids: Sequence[str],
    zone_for: Callable[[str], Awaitable[str]],
    run: Callable[[str, datetime], Awaitable[None]],
    now: datetime,
    worker_id: str,
) -> LocalDailyRunSummary:
    """One hourly tick of a ``LOCAL_DAILY_JOBS`` job across ``academy_ids``.

    First marks today done for any academy the OLD fixed-hour cron already
    covered today (a rolling deploy can leave an old machine running the job
    after this one booted), then runs the job per academy on its own clock.
    """
    await seed_markers_from_legacy_heartbeats(
        db,
        schedules={job: LOCAL_DAILY_JOBS[job]},
        academy_ids=academy_ids,
        zone_for=zone_for,
        now=now,
        legacy_hourly_jobs=LEGACY_HOURLY_LOCAL_JOBS,
    )
    return await run_daily_at_local_time(
        db=db,
        job=job,
        at=LOCAL_DAILY_JOBS[job],
        academy_ids=academy_ids,
        zone_for=zone_for,
        run=run,
        now=now,
        worker_id=worker_id,
        max_attempts=LOCAL_DAILY_JOB_MAX_ATTEMPTS.get(job, LOCAL_CLOCK_MAX_ATTEMPTS),
    )


SCHEDULED_JOB_MONITORS: dict[str, dict[str, Any]] = {
    "process_scheduled_resume_actions": {
        "schedule": {"type": "crontab", "value": "0 * * * *"},
        "checkin_margin": 30,
        "max_runtime": 30,
    },
    "process_scheduled_cancellation_actions": {
        "schedule": {"type": "crontab", "value": "15 * * * *"},
        "checkin_margin": 30,
        "max_runtime": 30,
    },
    "expire_makeup_requests": {
        "schedule": {"type": "crontab", "value": "30 * * * *"},
        "checkin_margin": 30,
        "max_runtime": 30,
    },
    # Issue #828: releases waitlist offers nobody confirmed inside the
    # three-day window and hands the seat to the next family. Hourly and
    # offset from the cancellation sweep at :15, so the seats that sweep
    # frees are already on the waitlist when this one runs.
    "sweep_expired_waitlist_offers": {
        "schedule": {"type": "crontab", "value": "35 * * * *"},
        "checkin_margin": 30,
        "max_runtime": 30,
    },
    # Pay-first (2026-12-08): activates paid seat holds, expires unpaid ones.
    "process_pending_seats": {
        "schedule": {"type": "interval", "value": 5, "unit": "minute"},
        "checkin_margin": 10,
        "max_runtime": 5,
    },
    # Mobile M5 (D3): erases self-service deleted accounts once their 14-day
    # grace window ends. Hourly; a failed account is retried on the next tick.
    "execute_account_deletions": {
        "schedule": {"type": "crontab", "value": "50 * * * *"},
        "checkin_margin": 30,
        "max_runtime": 30,
    },
    "process_stripe_webhook_events": {
        "schedule": {"type": "interval", "value": 1, "unit": "minute"},
        "checkin_margin": 5,
        "max_runtime": 5,
    },
    "reconcile_stripe_payment_intents": {
        "schedule": {"type": "crontab", "value": "*/10 * * * *"},
        "checkin_margin": 10,
        "max_runtime": 10,
    },
    "send_past_due_reminders": {
        "schedule": {"type": "crontab", "value": "20 * * * *"},
        "checkin_margin": 30,
        "max_runtime": 30,
    },
    "process_dunning_retries": {
        "schedule": {"type": "crontab", "value": "5 * * * *"},
        "checkin_margin": 30,
        "max_runtime": 30,
    },
    "generate_monthly_invoices": {
        "schedule": {"type": "crontab", "value": "0 * * * *"},
        "checkin_margin": 60,
        "max_runtime": 60,
    },
    "send_coach_daily_digests": {
        "schedule": {"type": "crontab", "value": "0 * * * *"},
        "checkin_margin": 30,
        "max_runtime": 30,
    },
    "send_parent_daily_digests": {
        "schedule": {"type": "crontab", "value": "0 * * * *"},
        "checkin_margin": 30,
        "max_runtime": 30,
    },
    "send_ops_digest": {
        "schedule": {"type": "crontab", "value": "0 7 * * *"},
        "checkin_margin": 60,
        "max_runtime": 30,
    },
    # Issue #776: the owner's daily brief. Registered here (and in
    # ``ops_digest.JOB_STALE_AFTER``) so a brief that silently stops firing is
    # reported; add the id to ``SENTRY_CRON_JOBS`` to also check in to Sentry.
    "send_owner_daily_brief": {
        "schedule": {"type": "crontab", "value": "30 * * * *"},
        "checkin_margin": 60,
        "max_runtime": 30,
    },
    # Issue #697 — departures design contract §3.9/§4.3: the hold reminder
    # MUST run daily (not monthly — a monthly cron that misses a tick skips
    # a whole month), and expiry alongside it. Timed after the makeup-request
    # sweep so a fresh day's admin actions (Return, Drop) have a chance to
    # settle before the sweep claims anything.
    "expire_due_holds": {
        "schedule": {"type": "crontab", "value": "45 * * * *"},
        "checkin_margin": 30,
        "max_runtime": 30,
    },
    "send_hold_reminders": {
        "schedule": {"type": "crontab", "value": "0 * * * *"},
        "checkin_margin": 30,
        "max_runtime": 30,
    },
    # Crash recovery (contract §3.7) for a reclaim claim stuck in
    # `reclaim_pending`. Every 15 minutes — comfortably above the digest
    # jobs' cadence but frequent enough that a stalled claim (and the seat it
    # is holding open) does not sit unresolved for a full day.
    "process_stalled_hold_reclaims": {
        "schedule": {"type": "crontab", "value": "*/15 * * * *"},
        "checkin_margin": 10,
        "max_runtime": 10,
    },
    # Issue #778: win-back outreach at 30/60/90 days after departure. Daily,
    # like the hold reminders above — a monthly cron would miss a family
    # whose milestone fell on a day it didn't run, and idempotency is per
    # (student, milestone) rather than per calendar tick, so an extra run
    # never double-sends.
    "send_win_back_notices": {
        "schedule": {"type": "crontab", "value": "30 * * * *"},
        "checkin_margin": 30,
        "max_runtime": 30,
    },
    # Roadmap L3c: one "Trial passed, no registration" follow-up per trial
    # marked Came whose class was 7+ days ago. Daily; idempotent per trial
    # (unique source_key, migration 0201), so an extra run creates nothing.
    "create_trial_follow_ups": {
        "schedule": {"type": "crontab", "value": "50 * * * *"},
        "checkin_margin": 30,
        "max_runtime": 30,
    },
    # Trial nudges (AI strategy Phase 1 #3): daily, idempotent per trial or
    # application (trial_nudge_sends claim), so an extra run sends nothing.
    "send_trial_reminders": {
        "schedule": {"type": "crontab", "value": "0 * * * *"},
        "checkin_margin": 30,
        "max_runtime": 30,
    },
    "send_trial_no_show_follow_ups": {
        "schedule": {"type": "crontab", "value": "0 * * * *"},
        "checkin_margin": 30,
        "max_runtime": 30,
    },
    "send_checkout_recovery_notices": {
        "schedule": {"type": "crontab", "value": "10 * * * *"},
        "checkin_margin": 30,
        "max_runtime": 30,
    },
    # Lead nurture (AI strategy Phase 3 C1): daily, idempotent per (contact,
    # step) (nurture_sends claim, migration 0225), so an extra run sends nothing.
    "send_nurture_steps": {
        "schedule": {"type": "crontab", "value": "25 * * * *"},
        "checkin_margin": 30,
        "max_runtime": 30,
    },
    # L9 A6-11: re-sends website-lead owner alerts still due; marked sent on
    # the contact row, so an extra run sends nothing.
    "resend_due_owner_alerts": {
        "schedule": {"type": "crontab", "value": "40 * * * *"},
        "checkin_margin": 30,
        "max_runtime": 30,
    },
    # L11 item 7: the background campaign queue, every minute. Each delivery is
    # claimed before it is sent, so an extra run never sends twice.
    "process_campaign_queue": {
        "schedule": {"type": "interval", "value": 1, "unit": "minute"},
        "checkin_margin": 5,
        "max_runtime": 10,
    },
    # L9 C2: the referral sweep; a no-op while the programme is off, and every
    # write is exactly-once, so an extra run grants nothing twice.
    "process_referrals": {
        "schedule": {"type": "crontab", "value": "15 * * * *"},
        "checkin_margin": 30,
        "max_runtime": 30,
    },
    # Tap-to-master: queued level-ups on levels without owner approval land
    # once a day. Idempotent: an approved recommendation is never pending again.
    "auto_approve_level_ups": {
        "schedule": {"type": "crontab", "value": "30 * * * *"},
        "checkin_margin": 30,
        "max_runtime": 30,
    },
    # The parent "evening win" e-mail: hourly ticks, once per academy-local
    # day at 19:00; idempotent per family per day (parent_win_sends claim).
    "send_parent_evening_wins": {
        "schedule": {"type": "crontab", "value": "0 * * * *"},
        "checkin_margin": 30,
        "max_runtime": 30,
    },
    # The parent monthly report card: hourly ticks, once per academy-local
    # day at 09:00, sending only on the 1st; idempotent per family per month
    # (parent_report_card_sends claim).
    "send_parent_report_cards": {
        "schedule": {"type": "crontab", "value": "0 * * * *"},
        "checkin_margin": 30,
        "max_runtime": 30,
    },
}
assert SCHEDULED_JOB_MONITORS.keys() == JOB_STALE_AFTER.keys()
assert set(LOCAL_DAILY_JOBS) <= SCHEDULED_JOB_MONITORS.keys()


async def _verify_email_credentials(sender: Any) -> bool | None:
    """Probe the outbound-email credential once at boot (issue #435).

    Returns the verdict: ``True`` valid, ``False`` definitely broken, ``None``
    undetermined or not applicable. Duck-typed on purpose, and ``None``-tolerant:
    a deployment with no Resend credential configured has nothing to validate
    and is skipped silently, so local and test boots pay nothing for this.

    Only ``False`` alerts. Treating a timeout as a dead key would make the
    alert channel untrustworthy the first time Resend had a slow minute.
    """
    validate = getattr(sender, "validate_credentials", None) if sender is not None else None
    if validate is None:
        return None
    try:
        check = await validate()
    except Exception:  # pragma: no cover - defensive; boot must not fail on this
        log.warning("email_credential_check_errored", exc_info=True)
        return None
    ok: bool | None = check.ok
    extra = {"ok": ok, "detail": check.detail}
    if ok is False:
        log.error("email_credential_invalid", extra=extra)
        capture_message(f"Outbound email credential rejected by provider: {check.detail}")
    elif ok:
        log.info("email_credential_ok", extra=extra)
    else:
        log.warning("email_credential_unverified", extra=extra)
    return ok


# Issue #752: how long shutdown lets an in-flight scheduled job finish before
# the scheduler cancels it. Must stay comfortably under backend/fly.toml's
# kill_timeout (30s), which also has to cover request draining.
SCHEDULER_DRAIN_TIMEOUT_SECONDS = 10.0


async def _drain_scheduler(scheduler: Any, *, drain_seconds: float) -> None:
    """Let in-flight scheduled jobs finish before the scheduler tears them down.

    Fly replaces the machine on every deploy, and a deploy that overlaps the
    10-minute Stripe reconcile used to cut the job off mid-flight. APScheduler's
    ``AsyncIOExecutor.shutdown`` ignores its ``wait`` argument (it cancels every
    pending future unconditionally), so ``shutdown(wait=True)`` would change
    nothing — the wait has to happen here, before shutdown.

    Bounded by ``drain_seconds`` so a stuck job cannot hold the machine past Fly's
    kill timeout, and never raises: this runs in the lifespan's ``finally``,
    where an exception would strand the Mongo client and the outbox dispatcher.
    """
    try:
        scheduler.pause()
        pending = {
            future
            for executor in getattr(scheduler, "_executors", {}).values()
            for future in set(getattr(executor, "_pending_futures", ()))
            if not future.done()
        }
        if not pending:
            return
        log.info("scheduler_drain_started", extra={"in_flight": len(pending)})
        _, still_running = await asyncio.wait(pending, timeout=drain_seconds)
        if still_running:
            # Left to shutdown's cancellation below; the resulting
            # CancelledError is no longer reported as a job failure.
            log.warning("scheduler_drain_timed_out", extra={"in_flight": len(still_running)})
    except Exception:
        log.warning("scheduler_drain_failed", exc_info=True)


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    configure_logging()
    log.info("Starting v2 app in env=%s", settings.env)
    warn_if_ops_alert_email_missing(settings)

    client = AsyncIOMotorClient(settings.mongo_url)
    db = client[settings.mongo_db]
    app.state.mongo = client
    app.state.db = db

    if settings.run_migrations_on_boot:
        applied = await run_pending_migrations(db)
        log.info("Applied %d migrations: %s", len(applied), applied)

    outbox = MongoOutbox(db)
    app.state.outbox = outbox
    dispatcher = EventDispatcher(db)
    await dispatcher.start()
    app.state.dispatcher = dispatcher

    idempotency_store = MongoIdempotencyStore(db)
    app.state.idempotency_store = idempotency_store

    runtime_academy_id = _runtime_academy_id(settings)
    # Scheduler loops walk the real academies; only single_academy mode adds
    # its primary as a fallback (row 24: no phantom "default-academy").
    scheduler_fallback_academy_id = _scheduler_fallback_academy_id(settings)

    # Identity wiring — needed by TenancyMiddleware for token verification
    # and membership validation (ADR-0007).
    users_repo = MongoUserRepository(db, default_academy_id=runtime_academy_id)
    verifier = FirebaseTokenVerifier()

    # In SaaS mode, both academy_memberships and platform_roles come from the
    # real MongoMembershipRepository (which owns both collections). The
    # PlatformRoleRepository port wants list_active_for_user(); the repo
    # exposes list_active_platform_roles(), so we go through the same
    # _MongoPlatformRoleAdapter that the non-SaaS branch uses.
    #
    # In non-SaaS mode, memberships still fall back to the in-process legacy
    # adapter (which synthesises a single-tenant membership from
    # users.academy_id / users.roles); platform_roles use the real Mongo
    # collection because they are tenant-independent.
    if settings.saas_mode:
        membership_repo = MongoMembershipRepository(db)
        platform_role_repo = _MongoPlatformRoleAdapter(membership_repo)
    else:
        membership_repo = _LegacyUserMembershipAdapter(users_repo, runtime_academy_id)
        platform_role_repo = _MongoPlatformRoleAdapter(MongoMembershipRepository(db))

    load_claims = LoadAuthClaims(
        verifier=verifier,
        users=users_repo,
        memberships=membership_repo,
        platform_roles=platform_role_repo,
        # Real sign-ins on the audit trail (#468); deduped per token so one
        # session is one row, not one row per request.
        login_audit=MongoLoginAuditRecorder(db),
    )
    app.state.load_auth_claims = load_claims
    app.state.list_my_memberships = ListMyMembershipsUseCase(
        memberships=membership_repo,
        academies=MongoAcademyRepository(db),
    )
    app.state.register_public_parent = RegisterPublicParent(
        verifier=verifier,
        users=users_repo,
        memberships=membership_repo if settings.saas_mode else None,
        outbox=outbox,
        default_academy_id=runtime_academy_id,
        saas_mode=settings.saas_mode,
    )

    _portal_urls = AcademyPortalUrlAdapter(
        MongoAcademyRepository(db), frontend_url=settings.frontend_url
    )
    # `build_user_facing_invite_sender`, not the plain adapter: a parent is
    # watching these sends (verification, forgot password, deletion
    # confirmation), so a stub port in a real environment must fail loudly
    # rather than report the stub's `ok=True`.
    _user_facing_sender = build_user_facing_invite_sender(
        sender=_build_email_sender(settings, db),
        env=str(getattr(settings, "env", "") or ""),
        real_email_envs=REAL_EMAIL_ENVS,
    )

    app.state.send_registration_verification_email = SendRegistrationVerificationEmail(
        verifier=verifier,
        links=get_firebase_admin_adapter(),
        sender=_user_facing_sender,
        academies=MongoAcademyRepository(db),
        cooldown=MongoVerificationEmailCooldown(db),
        users=users_repo,
        password_links=get_firebase_admin_adapter(),
        brands=AcademyEmailBrands(MongoAcademyRepository(db)),
        portals=_portal_urls,
    )

    # Branded "forgot password" mail (replaces Firebase's client-side sender).
    app.state.send_password_reset_email = SendPasswordResetEmail(
        users=users_repo,
        memberships=membership_repo,
        links=get_firebase_admin_adapter(),
        sender=_user_facing_sender,
        academies=MongoAcademyRepository(db),
        cooldown=MongoVerificationEmailCooldown(db, purpose="password_reset"),
        portals=_portal_urls,
        brands=AcademyEmailBrands(MongoAcademyRepository(db)),
    )
    app.state.bootstrap_academy = BootstrapAcademy(
        store=MongoTenantBootstrapStore(db),
        invoice_prefix_assigner=compose_invoice_prefix_assigner(db),
    )

    # Recipient email preferences (#555). Both the public token-authenticated
    # unsubscribe routes and the logged-in parent routes read these off
    # app.state, so the interfaces layer never imports a repository directly.
    _email_preference_repo = MongoEmailPreferenceRepository(db)
    app.state.get_email_preferences = GetEmailPreferences(preferences=_email_preference_repo)
    app.state.set_email_preferences = SetEmailPreferences(preferences=_email_preference_repo)
    # Push device tokens (mobile M2): POST/DELETE /api/v2/me/devices.
    _push_device_repo = MongoPushDeviceRepository(db)
    app.state.register_push_device = RegisterPushDevice(
        devices=_push_device_repo, audit=MongoPushTokenAudit(db)
    )
    app.state.unregister_push_device = UnregisterPushDevice(devices=_push_device_repo)
    app.state.forget_push_devices = ForgetPushDevices(devices=_push_device_repo)
    # D4: GET /api/v2/admin/account-deletions.
    app.state.list_account_deletions = ListAccountDeletions(store=MongoAccountDeletionStore(db))
    # Support-only restore: POST /api/v2/platform/account-deletions/{id}/cancel.
    app.state.cancel_account_deletion = CancelAccountDeletion(
        store=MongoAccountDeletionStore(db), firebase=get_firebase_admin_adapter()
    )
    # Push sending (mobile M3). Stub unless PUSH_DELIVERY_ENABLED. The parent
    # notifiers build their own via composition.push.compose_send_push_to_user.
    app.state.send_push_to_user = SendPushToUser(
        devices=_push_device_repo, sender=_build_push_sender(settings)
    )
    # Fail closed: with no secret configured nothing was ever signed, the
    # footer rendered a portal pointer instead of a link, and the unsubscribe
    # endpoints 404. There is deliberately no fallback onto another secret.
    app.state.resolve_unsubscribe_token = ResolveUnsubscribeToken(
        secret=settings.unsubscribe_token_secret
    )
    # Resend bounce/complaint ingestion (issue #556). ``None`` when no signing
    # secret is configured — the route then 404s rather than accepting
    # unverified bounce reports.
    app.state.ingest_email_provider_event = compose_ingest_email_provider_event(db)
    app.state.list_email_suppressions = compose_list_email_suppressions(db)
    app.state.release_email_suppression = compose_release_email_suppression(db)
    app.state.delivery_problems = compose_delivery_problems(db)
    app.state.message_push = compose_message_push(db, settings)
    app.state.academy_inbox = compose_academy_inbox(db, settings)

    # Tenant resolver — wired only in SaaS mode. In non-SaaS mode the
    # middleware falls back to ``settings.default_academy_id`` so existing
    # single-tenant flows keep working.
    app.state.tenant_resolver = (
        TenantResolver(
            # Issue #527: slug/domain routing is read on every request but
            # changes only on onboarding/domain edits — cache positive hits.
            lookup=CachingAcademyLookup(_AcademyLookupAdapter(MongoAcademyRepository(db))),
            allowed_internal_header=settings.allowed_internal_tenant_header,
            internal_header_secret=settings.proxy_shared_secret,
            platform_base_domain=settings.platform_base_domain,
        )
        if settings.saas_mode
        else None
    )
    # Per-tenant redirect origins. Rebuilt from the academy's stored slug +
    # verified domains (never the request Host) so a dynamically onboarded
    # academy can pass the Stripe redirect allowlist on its own host without
    # an env-var edit. SaaS mode only: single-tenant deployments already have
    # their one host in CORS_ORIGINS/FRONTEND_URL.
    app.state.tenant_origins_resolver = (
        TenantOriginsResolver(
            _AcademyOriginLookupAdapter(MongoAcademyRepository(db)),
            frontend_url=settings.frontend_url,
        )
        if settings.saas_mode
        else None
    )
    app.state.saas_mode = settings.saas_mode
    app.state.tenancy_mode = settings.tenancy_mode
    app.state.primary_academy_id = settings.primary_academy_id
    app.state.default_academy_id = settings.default_academy_id
    app.state.proxy_shared_secret = settings.proxy_shared_secret
    # Platform audit + governance services (issues #78, #79).
    # Constructed before TenantLifecycleService so the lifecycle service can
    # receive a recorder callable that emits one platform_audit_events row
    # per state transition (issue #80).
    app.state.platform_audit = PlatformAuditService(
        audit_events=MongoPlatformAuditRepository(db),
    )
    app.state.tenant_governance = TenantGovernanceService(
        store=MongoGovernanceStore(db),
    )

    async def _record_lifecycle_audit(command: RecordPlatformAuditEventCommand) -> None:
        # Wrapper so TenantLifecycleService doesn't depend on the audit
        # context directly. Logged-not-raised on failure: an audit gap
        # must not break a state transition.
        try:
            await app.state.platform_audit.record_event(command)
        except Exception as exc:
            log.warning("platform_audit_emit_failed: %s", exc)

    app.state.tenant_lifecycle = TenantLifecycleService(
        tenants=MongoTenantLifecycleRepository(db),
        audit_recorder=_record_lifecycle_audit,
        invoice_prefix_assigner=compose_invoice_prefix_assigner(db),
        default_application_fee_assigner=compose_default_application_fee_assigner(db),
    )
    # Stripe gateway shared across all BFFs that need it.
    stripe_gw = _build_stripe(settings)
    app.state.platform_billing = build_platform_billing_use_cases(db, stripe=stripe_gw)

    # Coach BFF wiring — exposed as app.state.coach for routes via deps.py.
    app.state.coach = compose_coach(db, outbox, idempotency_store, stripe_gw)

    # Parent BFF wiring (Wave 2). Cross-context event handlers are registered
    # by compose_parent via install_handlers().
    app.state.parent = compose_parent(
        db,
        outbox,
        idempotency_store,
        stripe_gw,
        academy_id=runtime_academy_id,
        auth_users=users_repo,
        auth_memberships=membership_repo,
    )
    stripe_webhook_processors = {runtime_academy_id: app.state.parent.handle_webhook_event}

    # Student BFF wiring (UIM12) — entirely behind enable_student_login.
    # With the flag off the router is not mounted at all (see the
    # include_router call below), so /student/* 404s at routing. This
    # composition is skipped for the same reason; the belt-and-braces 404 in
    # interfaces/student/deps.get_student_use_cases covers the case where a
    # test (or a future caller) mounts the router without composing state.
    if settings.enable_student_login:
        app.state.student = compose_student(db, parent=app.state.parent)

    # Platform Stripe Connect onboarding (Slice I). Composition root wires the
    # real repo + gateway into the use case; the platform BFF route only sees
    # app.state.platform_connect_onboarding.
    app.state.platform_connect_onboarding = StartConnectOnboarding(
        stripe=stripe_gw,
        connected_accounts=MongoConnectedAccountRepository(db),
        academy_regions=MongoAcademyBillingRegionReader(db),
        # Callable, not a frozen list: an admin onboarding Stripe from their own
        # tenant host needs that host allowlisted too (same defect as parent
        # checkout). Tenant origins come from stored records, never the Host.
        allowed_redirect_origins=lambda: (
            *settings.cors_allowed_origins(),
            *current_tenant_origins(),
        ),
        house_academy_id=settings.house_academy_id,
    )

    # Per-academy platform application fee (roadmap L9b) — platform BFF only.
    from backend.v2.composition.platform_application_fee import (
        compose_platform_application_fee,
    )

    app.state.platform_application_fee = compose_platform_application_fee(db)

    # Per-academy invoice prefix (Settings overhaul P1 PR 2) — platform BFF only.
    from backend.v2.composition.platform_billing_identity import (
        compose_platform_billing_identity,
    )

    app.state.platform_billing_identity = compose_platform_billing_identity(db)

    # Growth tier self-serve checkout (AI strategy Phase 2, A2) — admin BFF.
    from backend.v2.composition.platform_plan_checkout import compose_admin_plan

    app.state.admin_plan = compose_admin_plan(db, stripe_gw, settings)

    # Tenant data export + purge dry-run (roadmap L9d) — platform BFF only.
    from backend.v2.composition.tenant_data_offboarding import (
        compose_tenant_data_offboarding,
    )

    app.state.tenant_data_offboarding = compose_tenant_data_offboarding(
        db, app.state.platform_audit
    )

    # Admin BFF wiring (Wave 3).
    app.state.admin = compose_admin(db, outbox, idempotency_store, stripe_gw)
    # Coach-digest test send defaults to the academy-local date (Phase 4).
    app.state.admin.get_academy_timezone = academy_timezone_lookup(db)
    # Departures / holds (issue #697; composition/admin.py is at its line
    # budget, so this attaches onto the already-built object rather than
    # being wired inside compose_admin).
    from backend.v2.composition.enrollment_holds import compose_enrollment_holds

    _holds = compose_enrollment_holds(db, settings, stripe=stripe_gw)
    app.state.admin.departure_policy = _holds.departure_policy
    app.state.admin.update_departure_policy = _holds.update_departure_policy
    app.state.admin.hold_enrollment = _holds.hold_enrollment
    app.state.admin.return_from_hold = _holds.return_from_hold
    app.state.enrollment_holds = _holds
    # Issue #778: win-back outreach. Composed the same way — attached onto
    # app.state rather than folded into compose_admin/compose_enrollment_holds,
    # both of which are at their own wiring line budget.
    from backend.v2.composition.win_back import compose_win_back

    app.state.win_back = compose_win_back(db, settings)
    # AI foundation (plan 2026-11-04 Phase 1): the gated LlmPort and the
    # ai_calls cap. Plumbing only; no feature reads it yet.
    from backend.v2.composition.ai import compose_ai

    app.state.ai = compose_ai(db, settings, has_feature=app.state.platform_billing.has_feature)
    # Phase 2 slice A3: the usage meter over ai_calls and the plan's cap.
    from backend.v2.composition.ai_usage import compose_ai_usage

    app.state.ai_usage = compose_ai_usage(db, app.state.platform_billing.has_feature)
    # Phase 2 slice B2: the roster-import copilot over app.state.ai.
    from backend.v2.composition.ai_import import compose_ai_import

    app.state.ai_import = compose_ai_import(db, app.state.ai)
    from backend.v2.composition.ai_schedule import compose_ai_schedule

    app.state.ai_schedule = compose_ai_schedule(app.state.ai)
    from backend.v2.composition.evening_wins import compose_send_parent_evening_wins

    app.state.parent_evening_wins = compose_send_parent_evening_wins(db)
    from backend.v2.composition.report_cards import compose_send_parent_report_cards

    app.state.parent_report_cards = compose_send_parent_report_cards(db)
    # Roadmap L3c: the trial follow-up job's use case (composition/trial_follow_ups.py).
    from backend.v2.composition.trial_follow_ups import compose_trial_follow_ups

    app.state.trial_follow_ups = compose_trial_follow_ups(db)
    # Trial nudges (AI strategy Phase 1 #3): reminder, no-show, checkout recovery.
    from backend.v2.composition.trial_nudges import compose_trial_nudges

    app.state.trial_nudges = compose_trial_nudges(db, settings)
    # L9: self-booked trial and trial decision emails (dark until self_book_trials).
    from backend.v2.composition.trial_emails import compose_trial_emails

    app.state.trial_emails = compose_trial_emails(db, settings)
    # A website guest booked on a cancelled date hears it is off; attached
    # here because composition/admin.py is at its line cap (#743 pattern).
    app.state.admin.cancel_session_occurrence._guest_notifier = app.state.trial_emails
    # S44: in-app notice to a coach whose classes an admin changed (outbox +
    # handler); kept out of composition/admin.py, which is at its line cap.
    from backend.v2.composition.coach_schedule_notices import compose_coach_schedule_notices

    app.state.coach_schedule_notices = compose_coach_schedule_notices(
        db, outbox, message_push=app.state.message_push, settings=settings
    )
    # Lead nurture (AI strategy Phase 3 C1): the daily job and the admin editor.
    from backend.v2.composition.nurture import compose_nurture

    app.state.nurture = compose_nurture(db, settings)
    # AI strategy Phase 2 B1: skill-ladder drafting over app.state.ai.
    from backend.v2.composition.ai_curriculum import compose_ai_curriculum

    app.state.ai_curriculum = compose_ai_curriculum(db, app.state.ai)
    # Issue #743: WithdrawEnrollment is composed in composition/admin.py,
    # which cannot see `_holds.hold_notifier` (built here, after
    # compose_admin runs) and is at its own wiring line-budget cap. Attach
    # the same family-facing notifier `HoldEnrollment`/`ReturnFromHold`
    # already use, exactly the way `set_seat_broker` below attaches onto an
    # already-built use case.
    app.state.admin.withdraw_enrollment._notifier = _holds.hold_notifier
    # Departures design contract §3.1: every caller that needs a seat routes
    # through SeatBroker.acquire, so a full class with a held seat reclaims
    # the longest-held hold instead of just refusing. SeatBroker cannot be a
    # constructor argument in composition/admin.py (that module is at its
    # wiring line-budget cap, and SeatBroker is composed AFTER compose_admin
    # runs, above) — each use case exposes a `set_seat_broker` setter instead.
    app.state.admin.edit_roster_add.set_seat_broker(_holds.seat_broker)
    app.state.admin.resume_enrollment.set_seat_broker(_holds.seat_broker)
    app.state.admin.transfer_enrollment.set_seat_broker(_holds.seat_broker)
    app.state.admin.promote_from_waitlist.set_seat_broker(_holds.seat_broker)
    # Issue follow-up: registration approval is a fifth seat-reserving call
    # site that the original four-class wiring test never counted — see
    # tests/structural/test_seat_broker_wiring.py.
    app.state.admin.admin_registration_review.set_seat_broker(_holds.seat_broker)
    # AI strategy Phase 1 #1: registration approval marks the matching crm
    # inquiry `enrolled` (composition/crm_pipeline.py), attached the same way.
    from backend.v2.composition.crm_pipeline import compose_mark_lead_enrolled

    app.state.admin.admin_registration_review.set_lead_conversion(compose_mark_lead_enrolled(db))
    # D-10: approval, quick add and roster add (admin or coach) place the
    # child on a level, attached the same way.
    from backend.v2.composition.pathway import compose_place_on_enrollment

    _placement = compose_place_on_enrollment(db, outbox)
    from backend.v2.composition.parent_coach_notes import compose_parent_coach_notes

    app.state.parent_coach_notes = compose_parent_coach_notes(db)
    app.state.admin.admin_registration_review.set_level_placement(_placement)
    app.state.admin.edit_roster_add.set_level_placement(_placement)
    app.state.coach.add_student_to_roster.set_level_placement(_placement)
    # First-month billing: a family who joins after billing_day used to get
    # no invoice until the next month's run. A registration approved in a
    # later month than it started is invoiced at once (prorated, through
    # billing's own scoped generator); staff roster adds and confirmed
    # waitlist offers wait for the daily sweep in
    # _run_monthly_invoice_generation, so a comp seat can be marked Not billed
    # first. The adapter does not email:
    # the next send pass does, so a request never races the job's send pass.
    from backend.v2.composition.first_month_billing import GeneratorFirstMonthBilling

    _first_month_billing = GeneratorFirstMonthBilling(
        db,
        GenerateMonthlyPayments(
            payments=app.state.admin.generate_monthly_payments._payments,
            audit=app.state.admin.generate_monthly_payments._audit,
        ),
    )
    app.state.admin.admin_registration_review.set_first_month_billing(_first_month_billing)
    # A first month paid at registration checkout goes into the ledger the
    # moment approval creates the enrollment, so the family page shows it paid.
    from backend.v2.composition.registration_checkout_ledger import (
        LedgerRegistrationCheckout,
        compose_record_registration_checkout,
    )

    app.state.admin.admin_registration_review.set_checkout_ledger(
        LedgerRegistrationCheckout(compose_record_registration_checkout(db))
    )
    # The event-driven promotion path (Enrollment.EnrollmentCancelled ->
    # PromoteFromWaitlist, wired via install_handlers in compose_parent) is a
    # SECOND PromoteFromWaitlist instance, distinct from the one above that
    # only the admin "promote next in line" route calls. It runs on every
    # ordinary cancel/drop and must reclaim a hold exactly like the route
    # does, so it needs the same broker.
    app.state.parent.promote_from_waitlist.set_seat_broker(_holds.seat_broker)
    # Issue #782: and the ResumeEnrollment that promotion routes a paused
    # head-of-queue student through — it reserves a seat of its own, so
    # without this a class full only of holds refuses the resume instead of
    # reclaiming one.
    app.state.parent.promote_resume_enrollment.set_seat_broker(_holds.seat_broker)
    # ConfirmEnrollment (Billing.PaymentSucceeded -> new checkout enrollment)
    # is the same shape of seat demand as the routes above: a class full only
    # because of holds must reclaim, not force an auto-refund.
    app.state.parent.confirm_enrollment.set_seat_broker(_holds.seat_broker)
    # X2 (owner decision 2026-09-25): a waitlist OFFER never reclaims a hold;
    # a seatless offer takes its seat when the family confirms, through the
    # broker, so the held family is only dropped for a family that said yes.
    app.state.parent.confirm_waitlist_offer.set_seat_broker(_holds.seat_broker)
    # Issue #704 (second-review correction): the coach roster-add path
    # delegates to its own EditRosterAdd instance (composition/coach.py) —
    # a sixth try_reserve_seat call site the original structural wiring test
    # could not see because it only scanned composition/*.py, and this
    # construction used to happen per-request outside composition/ entirely.
    # Wire it exactly like the admin roster-add path above.
    app.state.coach.add_student_to_roster.set_seat_broker(_holds.seat_broker)
    # Pay-first activation (2026-12-08): a staff roster add or a confirmed
    # waitlist offer holds the seat behind the first month's invoice and goes
    # active when it is paid (process_pending_seats below), instead of
    # seating the child free and billing later. Built here, after the admin
    # container exists, for the same line-budget reason as set_seat_broker.
    from backend.v2.composition.pending_seat_billing import compose_pending_seats

    _roster_add = app.state.admin.edit_roster_add
    app.state.pending_seats = compose_pending_seats(
        db,
        send_invoice=app.state.admin.send_billing_invoice,
        void_invoice=app.state.admin.void_billing_invoice,
        promote=app.state.admin.promote_from_waitlist,
        stripe=stripe_gw,
        welcome_notifier=_roster_add._welcome_notifier,
        roster_notifier=_roster_add._roster_notifier,
        enrollment_events=_roster_add._enrollment_events,
    )
    _roster_add.set_pay_first(
        hold=app.state.pending_seats.hold, holds=app.state.pending_seats.holds
    )
    app.state.parent.confirm_waitlist_offer.set_pay_first(
        hold=app.state.pending_seats.hold, holds=app.state.pending_seats.holds
    )
    # Stop-all-classes + leaving report (issue #698; also outside
    # composition/admin.py's line budget).
    from backend.v2.composition.departures import compose_departures

    _departures = compose_departures(db, withdraw_enrollment=app.state.admin.withdraw_enrollment)
    app.state.admin.stop_all_classes = _departures.stop_all_classes
    app.state.admin.leaving_report = _departures.leaving_report
    # Coach payroll settings card (L7), same reason.
    from backend.v2.composition.payroll_settings import compose_payroll_settings

    (
        app.state.admin.get_payroll_settings,
        app.state.admin.update_payroll_settings,
    ) = compose_payroll_settings(db)
    from backend.v2.composition.account_deletion import (
        compose_deletion_request_follow_up,
        compose_execute_account_deletions,
    )

    app.state.execute_account_deletions = compose_execute_account_deletions(
        db, stop_all_classes=_departures.stop_all_classes, stripe=stripe_gw
    )
    # Self-service account deletion (mobile M5, D1): POST /api/v2/me/account-deletion.
    # The follow-up stops classes and autopay and sends the confirmation at
    # request time, through the same stop-all-classes use case the executor uses.
    app.state.request_account_deletion = RequestAccountDeletion(
        store=MongoAccountDeletionStore(db),
        firebase=get_firebase_admin_adapter(),
        follow_up=compose_deletion_request_follow_up(
            db, stop_all_classes=_departures.stop_all_classes, sender=_user_facing_sender
        ),
    )
    # X2: Skip/Remove on an OFFERED waitlist row must hand its held seat back
    # (and re-offer it); a bare status write leaked the seat. Same promote
    # instance as the admin route and the sweep, so the SeatBroker applies.
    app.state.admin.withdraw_waitlist_offer = compose_decline_waitlist_offer(
        db, promote=app.state.admin.promote_from_waitlist
    )
    # Payments bucket view (composition/admin.py is at its line budget).
    app.state.admin_collections = compose_admin_collections(db)
    app.state.admin_overdue_families = compose_overdue_families(db)
    app.state.admin_unbilled_students = compose_unbilled_students(db)
    app.state.admin_billing_rules = compose_admin_billing_rules(db, app.state.admin)
    app.state.admin_family_offers = compose_admin_family_offers(db)
    app.state.admin_enrollment_billing = compose_admin_enrollment_billing(db, app.state.admin)
    app.state.referrals = compose_referrals(db, frontend_url=settings.frontend_url)
    app.state.admin_payment_methods = compose_admin_payment_methods(db)
    # Pricing page under Money (Settings overhaul PR 11b).
    app.state.admin_pricing = compose_admin_pricing(db)
    app.state.admin_families = compose_admin_families(db)
    # People CRM family index (spec §7 Phase 2; outside admin.py's budget).
    app.state.admin_family_index = compose_admin_family_index(db)
    app.state.admin_family_record = compose_admin_family_record(db)
    # Public tenant page programs + publish switches (Lane B1).
    app.state.admin_public_page = compose_admin_public_page(
        db,
        media_url_base=(
            firebase_url_base(settings.media_storage_bucket)
            if settings.media_storage_bucket
            else None
        ),
        media_store=(
            FirebaseStorageMediaStore(settings.media_storage_bucket)
            if settings.media_storage_bucket
            else None
        ),
    )
    # Per-waiver status on the admin student page (Settings Phase 6).
    app.state.admin_student_waivers = compose_admin_student_waivers(db)
    # Anonymous public tenant page read (Lane B2), GET /api/v2/public/academy.
    app.state.public_page = compose_public_page_read(
        db, platform_base_domain=settings.platform_base_domain
    )
    # Anonymous public trial request (Lane B4), POST /api/v2/public/trial-requests.
    app.state.public_trial_requests = compose_public_trial_requests(
        db, settings, trial_emails=app.state.trial_emails
    )
    app.state.unsubscribe_prospect = compose_unsubscribe_prospect(db)
    # Billing Health plumbing, owner-only (spec 2026-09-07 §5.1).
    app.state.admin_billing_health = compose_admin_billing_health(db, stripe_gw)
    # Owner's merged Audit log over every audit trail (S39).
    app.state.admin_audit_log = compose_admin_audit_log(db)
    app.state.admin_month_close = compose_admin_month_close(db)
    app.state.report_exports = compose_report_exports(db)
    # Academy admin's read-only view of the processing markup (Phase 2 A1).
    app.state.admin_platform_fee = compose_admin_platform_fee(db)
    # Automated late fees, driven from the dunning tick below (#552).
    app.state.apply_late_fees = compose_apply_late_fees(db)
    # Phase 2 B6 (paid AI): the owner's standing approval for AI win-back
    # wording, hung on the win-back notifier, and the coach's technique draft.
    from backend.v2.composition.ai_technique import compose_ai_technique
    from backend.v2.composition.ai_win_back import compose_ai_win_back

    app.state.ai_win_back = compose_ai_win_back(db, app.state.ai, app.state.win_back)
    app.state.ai_technique = compose_ai_technique(db, app.state.ai)
    # Class recap: shared taught-skills record per occurrence, with the coach's
    # report read by AI when a model is wired (manual entry otherwise).
    from backend.v2.composition.class_recap import compose_class_recap

    app.state.class_recap = compose_class_recap(db, app.state.ai, outbox, idempotency_store)
    # Parent drop-off check-in: parent reports arrival, staff confirm, and the
    # confirmation writes the attendance mark through MarkAttendance.
    from backend.v2.composition.dropoff_checkins import compose_dropoff_checkins

    app.state.dropoff_checkins = compose_dropoff_checkins(db, outbox, idempotency_store)
    # S49 (D-14): children's health notes for assigned coaches, never cached.
    from backend.v2.composition.coach_roster_health import compose_coach_roster_health

    app.state.coach_roster_health = compose_coach_roster_health(db)
    # S66/S67: the "Coach is sick" cover flow and coach cover requests, sharing that reader's roster.
    from backend.v2.composition.coach_cover import compose_coach_cover

    app.state.coach_cover = compose_coach_cover(db, health=app.state.coach_roster_health)
    # S63 (D-20): the admin dashboard's Today block, sharing both readers.
    from backend.v2.composition.admin_today import compose_admin_today

    app.state.admin_today = compose_admin_today(
        db, health=app.state.coach_roster_health, cover=app.state.coach_cover
    )
    # B5 month-close narrator (paid AI): the gated LlmPort over the month-close reader.
    from backend.v2.composition.ai_reports import compose_ai_reports

    app.state.ai_reports = compose_ai_reports(app.state.ai, app.state.admin_month_close)
    # B3: AI-drafted reply on the pipeline card, and its human-approved send.
    from backend.v2.composition.ai_pipeline import compose_ai_pipeline

    app.state.ai_pipeline = compose_ai_pipeline(db, settings, ai=app.state.ai)

    # Owner (franchise) BFF wiring — UIM11. Left unset when the flag is off so
    # the routes 404 even if something mounts them.
    if settings.enable_owner_role:
        app.state.owner = compose_owner(db)
    # AI Phase 2 B4: the coach-reviewed parent progress narrative.
    from backend.v2.composition.ai_narratives import compose_ai_narratives

    app.state.ai_narratives = compose_ai_narratives(db, app.state.ai)

    scheduler: AsyncIOScheduler | None = None

    # Distributed job lease: identifies this machine so exactly one machine runs
    # each scheduled job per tick (max_instances=1 only guards within a process).
    scheduler_worker_id = os.environ.get("FLY_MACHINE_ID") or f"scheduler:{uuid.uuid4()}"

    async def _run_leased_job(
        name: str, ttl: timedelta, body: Callable[[], Awaitable[None]]
    ) -> None:
        """The per-tick plumbing shared by every scheduled job, in one place.

        Inside the distributed lease (so only the machine that actually runs
        the body reports on it): the Sentry Crons check-in for allowlisted
        jobs, then the body, then the ``ops_job_runs`` heartbeat the ops
        digest's stale-job section and ``/healthz`` read. The heartbeat is
        written only after the body returns — a job that keeps crashing is
        already reported by the error listener, and the dead-man switch
        should see it as stopped rather than alive.
        """
        async with job_lease(db, name, ttl, scheduler_worker_id) as acquired:
            if not acquired:
                return
            async with cron_checkin(name, schedule=SCHEDULED_JOB_MONITORS[name], settings=settings):
                await body()
            await record_job_run(
                db, name, {}, meaningful=False, local_clock=name in LOCAL_DAILY_JOBS
            )

    # Settings Phase 4: the academy clock every per-academy daily job and
    # digest runs on — ``academies.timezone``, else LEGACY_FALLBACK_TIMEZONE.
    academy_zone_reader = academy_timezone_lookup(db)

    async def _academy_clock(academy_id: str) -> str:
        return await resolve_academy_clock_timezone(academy_zone_reader, academy_id)

    async def _run_local_daily(
        job: str, run: Callable[[str, datetime], Awaitable[None]]
    ) -> LocalDailyRunSummary:
        """One hourly tick of a ``LOCAL_DAILY_JOBS`` job across every academy.

        ``run(academy_id, local_now)`` is called inside the academy's
        ``tenant_scope``, at most once per academy-local date; one academy
        raising is logged and reported and never stops the rest.
        """
        return await run_local_daily_job(
            db,
            job,
            academy_ids=await _scheduler_academy_ids(
                MongoAcademyRepository(db), scheduler_fallback_academy_id
            ),
            zone_for=_academy_clock,
            run=run,
            now=datetime.now(UTC),
            worker_id=scheduler_worker_id,
        )

    async def _process_scheduled_resumes() -> None:
        await _run_leased_job(
            "process_scheduled_resume_actions",
            timedelta(minutes=5),
            _process_scheduled_resumes_body,
        )

    async def _process_scheduled_resumes_body() -> None:
        totals = {
            "processed": 0,
            "succeeded": 0,
            "blocked_capacity": 0,
            "failed": 0,
            "academy_count": 0,
        }

        async def _for_academy(_academy_id: str, _local_now: datetime) -> None:
            result = await app.state.admin.process_scheduled_resume_actions.execute(limit=100)
            totals["academy_count"] += 1
            totals["processed"] += result.processed
            totals["succeeded"] += result.succeeded
            totals["blocked_capacity"] += result.blocked_capacity
            totals["failed"] += result.failed

        await _run_local_daily("process_scheduled_resume_actions", _for_academy)
        if totals["processed"]:
            log.info("scheduled_resume_actions_processed", extra=totals)

    async def _process_pending_seats() -> None:
        await _run_leased_job(
            "process_pending_seats", timedelta(minutes=4), _process_pending_seats_body
        )

    async def _process_pending_seats_body() -> None:
        # Pay-first (2026-12-08): paid holds become active rows; holds unpaid
        # after 48h give the seat back, void the invoice and re-offer it.
        totals = {"activated": 0, "expired": 0, "waiting": 0, "failed": 0}
        process = app.state.pending_seats.process
        for academy_id in await _scheduler_academy_ids(
            MongoAcademyRepository(db), scheduler_fallback_academy_id
        ):
            try:
                with tenant_scope(academy_id):
                    result = await process.execute()
            except Exception:
                log.exception("pending_seats_failed", extra={"academy_id": academy_id})
                continue
            for key in totals:
                totals[key] += result[key]
        if totals["activated"] or totals["expired"] or totals["failed"]:
            log.info("pending_seats_processed", extra=totals)

    async def _sweep_expired_waitlist_offers() -> None:
        await _run_leased_job(
            "sweep_expired_waitlist_offers",
            timedelta(minutes=5),
            _sweep_expired_waitlist_offers_body,
        )

    async def _sweep_expired_waitlist_offers_body() -> None:
        # Issue #828. A held seat that nobody claims is a seat the class runs
        # short, so this is hourly rather than daily: the longest an expired
        # offer can sit on a seat is one tick.
        totals = {"expired": 0, "released": 0, "reoffered": 0, "academy_count": 0}
        sweep = compose_sweep_expired_waitlist_offers(
            db, settings, promote=app.state.admin.promote_from_waitlist
        )
        for academy_id in await _scheduler_academy_ids(
            MongoAcademyRepository(db),
            scheduler_fallback_academy_id,
        ):
            with tenant_scope(academy_id):
                result = await sweep.execute()
            totals["academy_count"] += 1
            for key in ("expired", "released", "reoffered"):
                totals[key] += result[key]
        if totals["expired"]:
            log.info("waitlist_offers_swept", extra=totals)

    async def _process_campaign_queue() -> None:
        await _run_leased_job(
            "process_campaign_queue", timedelta(minutes=5), _process_campaign_queue_body
        )

    async def _process_campaign_queue_body() -> None:
        # L11 item 7: background campaigns. Each delivery is claimed before it
        # is sent, so a crash here resumes on the next tick without a resend.
        worker = compose_process_campaign_queue(db, settings)
        attempted = 0
        for academy_id in await _scheduler_academy_ids(
            MongoAcademyRepository(db), scheduler_fallback_academy_id
        ):
            try:
                with tenant_scope(academy_id):
                    attempted += await worker.execute()
            except Exception:
                log.exception("campaign_queue_failed", extra={"academy_id": academy_id})
        if attempted:
            log.info("campaign_queue_processed", extra={"attempted": attempted})

    async def _execute_account_deletions() -> None:
        await _run_leased_job(
            "execute_account_deletions",
            timedelta(minutes=20),
            _execute_account_deletions_body,
        )

    async def _execute_account_deletions_body() -> None:
        # Global, not per academy: one deletion spans every academy the
        # person belonged to, and each step opens its own tenant scope.
        result = await app.state.execute_account_deletions.execute()
        if result.completed or result.failed:
            log.info(
                "account_deletions_executed",
                extra={"completed": result.completed, "failed": result.failed},
            )

    async def _process_scheduled_cancellations() -> None:
        await _run_leased_job(
            "process_scheduled_cancellation_actions",
            timedelta(minutes=5),
            _process_scheduled_cancellations_body,
        )

    async def _process_scheduled_cancellations_body() -> None:
        # Issue #675: month-end parent self-cancels, and #820's admin drops.
        # Hourly, so the flip lands within the hour after the academy-local
        # month ends.
        totals = {
            "processed": 0,
            "succeeded": 0,
            "skipped_already_ended": 0,
            "failed": 0,
            "academy_count": 0,
        }
        for academy_id in await _scheduler_academy_ids(
            MongoAcademyRepository(db),
            scheduler_fallback_academy_id,
        ):
            with tenant_scope(academy_id):
                result = await app.state.admin.process_scheduled_cancellation_actions.execute(
                    limit=100
                )
                # Issue #820: the admin "drop at end of period" queue rides
                # the SAME hourly tick and lease — it is the same month-end
                # boundary, and a second cron job would be a second stale-job
                # alert to wire for identical work. The two workers each filter
                # strictly on their own `action_type`, so neither can retire
                # the other's rows (the #675 worker contract).
                admin_drops = app.state.admin.process_scheduled_admin_drop_actions
                drops = await admin_drops.execute(limit=100) if admin_drops else None
            totals["academy_count"] += 1
            totals["processed"] += result.processed + (drops.processed if drops else 0)
            totals["succeeded"] += result.succeeded + (drops.succeeded if drops else 0)
            totals["skipped_already_ended"] += result.skipped_already_ended + (
                drops.skipped_already_ended if drops else 0
            )
            totals["failed"] += result.failed + (drops.failed if drops else 0)
        if totals["processed"]:
            log.info("scheduled_cancellation_actions_processed", extra=totals)

    async def _expire_makeup_requests() -> None:
        await _run_leased_job(
            "expire_makeup_requests", timedelta(minutes=5), _expire_makeup_requests_body
        )

    async def _expire_makeup_requests_body() -> None:
        totals = {"academy_count": 0, "expired": 0}

        async def _for_academy(_academy_id: str, _local_now: datetime) -> None:
            worker = getattr(app.state.admin, "expire_makeup_requests", None)
            if worker is None:
                return
            expired = await worker.execute()
            totals["academy_count"] += 1
            totals["expired"] += expired

        await _run_local_daily("expire_makeup_requests", _for_academy)
        if totals["expired"]:
            log.info("makeup_requests_expired", extra=totals)

    # -- Issue #697: departure-policy hold sweeps ---------------------------
    # Defect #4 fix: these three use cases were composed onto
    # `app.state.enrollment_holds` (see `compose_enrollment_holds` above) but
    # were never registered with APScheduler, so no hold ever expired, no
    # stalled reclaim was ever recovered, and no reminder was ever sent.

    async def _expire_due_holds() -> None:
        await _run_leased_job("expire_due_holds", timedelta(minutes=5), _expire_due_holds_body)

    async def _expire_due_holds_body() -> None:
        totals = {"academy_count": 0, "processed": 0, "expired": 0, "failed": 0}

        async def _for_academy(_academy_id: str, _local_now: datetime) -> None:
            result = await app.state.enrollment_holds.expire_due_holds.execute()
            totals["academy_count"] += 1
            totals["processed"] += result.processed
            totals["expired"] += result.expired
            totals["failed"] += result.failed

        await _run_local_daily("expire_due_holds", _for_academy)
        if totals["processed"]:
            log.info("enrollment_holds_expired", extra=totals)

    async def _process_stalled_hold_reclaims() -> None:
        await _run_leased_job(
            "process_stalled_hold_reclaims",
            timedelta(minutes=10),
            _process_stalled_hold_reclaims_body,
        )

    async def _process_stalled_hold_reclaims_body() -> None:
        totals = {"academy_count": 0, "finalized": 0}
        for academy_id in await _scheduler_academy_ids(
            MongoAcademyRepository(db),
            scheduler_fallback_academy_id,
        ):
            with tenant_scope(academy_id):
                finalized = await app.state.enrollment_holds.process_stalled_reclaims.execute()
            totals["academy_count"] += 1
            totals["finalized"] += finalized
        if totals["finalized"]:
            log.info("hold_reclaims_recovered", extra=totals)

    async def _send_hold_reminders() -> None:
        await _run_leased_job(
            "send_hold_reminders", timedelta(minutes=5), _send_hold_reminders_body
        )

    async def _send_hold_reminders_body() -> None:
        # Contract §4.3 [DERIVED]: DAILY, 30-day steps — not a monthly cron,
        # which would send every family's reminder on the same calendar day
        # and skip a whole month for any hold whose anniversary fell on a
        # day the job did not run.
        totals = {"academy_count": 0, "sent": 0}

        async def _for_academy(_academy_id: str, _local_now: datetime) -> None:
            sent = await app.state.enrollment_holds.send_hold_reminders.execute()
            totals["academy_count"] += 1
            totals["sent"] += sent

        await _run_local_daily("send_hold_reminders", _for_academy)
        if totals["sent"]:
            log.info("hold_reminders_sent", extra=totals)

    async def _send_win_back_notices() -> None:
        await _run_leased_job(
            "send_win_back_notices", timedelta(minutes=5), _send_win_back_notices_body
        )

    async def _send_win_back_notices_body() -> None:
        # Issue #778: daily, 30/60/90-day milestones — a monthly cron would
        # send every family's outreach on the same calendar day and skip a
        # whole month for any departure whose milestone anniversary fell on
        # a day the job did not run (same reasoning as `send_hold_reminders`).
        totals = {"academy_count": 0, "sent": 0}

        async def _for_academy(academy_id: str, _local_now: datetime) -> None:
            sent = await app.state.win_back.send_win_back_notices.execute(academy_id=academy_id)
            totals["academy_count"] += 1
            totals["sent"] += sent

        await _run_local_daily("send_win_back_notices", _for_academy)
        if totals["sent"]:
            log.info("win_back_notices_sent", extra=totals)

    async def _create_trial_follow_ups() -> None:
        await _run_leased_job(
            "create_trial_follow_ups", timedelta(minutes=5), _create_trial_follow_ups_body
        )

    async def _create_trial_follow_ups_body() -> None:
        # Roadmap L3c. One academy failing never stops the others (the
        # local-clock runner isolates, logs and reports each academy).
        totals = {"academy_count": 0, "created": 0, "failed": 0}

        async def _for_academy(academy_id: str, _local_now: datetime) -> None:
            run = await app.state.trial_follow_ups.execute(academy_id=academy_id)
            totals["academy_count"] += 1
            totals["created"] += run.created

        summary = await _run_local_daily("create_trial_follow_ups", _for_academy)
        totals["failed"] = len(summary.failed)
        if totals["created"] or totals["failed"]:
            log.info("trial_follow_ups_created", extra=totals)

    async def _send_trial_nudges(job: str, execute: Callable[..., Awaitable[int]]) -> None:
        # One body for the three nudge jobs: each use case returns how many
        # it sent for one academy, and a failing academy never stops the rest.
        totals = {"academy_count": 0, "sent": 0}

        async def _for_academy(academy_id: str, local_now: datetime) -> None:
            totals["sent"] += await execute(academy_id=academy_id, local_now=local_now)
            totals["academy_count"] += 1

        await _run_local_daily(job, _for_academy)
        if totals["sent"]:
            log.info("trial_nudges_sent", extra={"job": job, **totals})

    async def _send_trial_reminders() -> None:
        await _run_leased_job(
            "send_trial_reminders", timedelta(minutes=5), _send_trial_reminders_body
        )

    async def _send_trial_reminders_body() -> None:
        await _send_trial_nudges(
            "send_trial_reminders", app.state.trial_nudges.send_trial_reminders.execute
        )

    async def _send_trial_no_show_follow_ups() -> None:
        await _run_leased_job(
            "send_trial_no_show_follow_ups",
            timedelta(minutes=5),
            _send_trial_no_show_follow_ups_body,
        )

    async def _send_trial_no_show_follow_ups_body() -> None:
        await _send_trial_nudges(
            "send_trial_no_show_follow_ups",
            app.state.trial_nudges.send_trial_no_show_follow_ups.execute,
        )

    async def _send_checkout_recovery_notices() -> None:
        await _run_leased_job(
            "send_checkout_recovery_notices",
            timedelta(minutes=5),
            _send_checkout_recovery_notices_body,
        )

    async def _send_checkout_recovery_notices_body() -> None:
        await _send_trial_nudges(
            "send_checkout_recovery_notices",
            app.state.trial_nudges.send_checkout_recovery_notices.execute,
        )

    async def _send_nurture_steps() -> None:
        await _run_leased_job("send_nurture_steps", timedelta(minutes=5), _send_nurture_steps_body)

    async def _send_nurture_steps_body() -> None:
        await _send_trial_nudges("send_nurture_steps", app.state.nurture.send_steps.execute)

    async def _resend_due_owner_alerts() -> None:
        await _run_leased_job(
            "resend_due_owner_alerts", timedelta(minutes=5), _resend_due_owner_alerts_body
        )

    async def _resend_due_owner_alerts_body() -> None:
        notifier = app.state.public_trial_requests.notifier
        await _send_trial_nudges(
            "resend_due_owner_alerts",
            lambda *, academy_id, local_now: notifier.send_due_alerts(academy_id=academy_id),
        )

    async def _process_referrals() -> None:
        await _run_leased_job("process_referrals", timedelta(minutes=5), _process_referrals_body)

    async def _process_referrals_body() -> None:
        totals = {"academy_count": 0, "recorded": 0, "qualified": 0, "granted": 0}

        async def _for_academy(_academy_id: str, _local_now: datetime) -> None:
            run = await app.state.referrals.process.execute()
            totals["academy_count"] += 1
            totals["recorded"] += run.recorded
            totals["qualified"] += run.qualified
            totals["granted"] += run.granted

        await _run_local_daily("process_referrals", _for_academy)
        if totals["recorded"] or totals["qualified"] or totals["granted"]:
            log.info("referrals_processed", extra=totals)

    async def _auto_approve_level_ups() -> None:
        await _run_leased_job(
            "auto_approve_level_ups", timedelta(minutes=5), _auto_approve_level_ups_body
        )

    async def _auto_approve_level_ups_body() -> None:
        totals = {"academy_count": 0, "approved": 0, "needs_owner": 0, "skipped": 0, "failed": 0}
        admin = app.state.admin
        if admin.student_progress is None:
            return

        async def _display_for(rec_id: str) -> dict[str, object]:
            return await resolve_certificate_display(rec_id, admin)

        async def _for_academy(_academy_id: str, _local_now: datetime) -> None:
            run = await admin.student_progress.auto_approve_level_ups.execute(_display_for)
            totals["academy_count"] += 1
            totals["approved"] += run.approved
            totals["needs_owner"] += run.needs_owner
            totals["skipped"] += run.skipped

        summary = await _run_local_daily("auto_approve_level_ups", _for_academy)
        totals["failed"] = len(summary.failed)
        if totals["approved"] or totals["failed"]:
            log.info("auto_level_ups_approved", extra=totals)

    async def _send_parent_evening_wins() -> None:
        await _run_leased_job(
            "send_parent_evening_wins", timedelta(minutes=10), _send_parent_evening_wins_body
        )

    async def _send_parent_evening_wins_body() -> None:
        totals = {"academy_count": 0, "families": 0, "sent": 0, "failed": 0}

        async def _for_academy(academy_id: str, local_now: datetime) -> None:
            run = await app.state.parent_evening_wins.execute(
                SendParentEveningWinsCommand(academy_id=academy_id, local_now=local_now)
            )
            totals["academy_count"] += 1
            totals["families"] += run.families
            totals["sent"] += run.sent
            totals["failed"] += run.failed
            if run.retryable_failed:
                # Raising marks the academy's day failed, so a later hourly
                # tick retries; families already sent keep their claims.
                raise RuntimeError(
                    f"{run.retryable_failed} evening win e-mail(s) failed; retrying next tick"
                )

        await _run_local_daily("send_parent_evening_wins", _for_academy)
        if totals["families"]:
            log.info("parent_evening_wins_processed", extra=totals)

    async def _send_parent_report_cards() -> None:
        await _run_leased_job(
            "send_parent_report_cards", timedelta(minutes=10), _send_parent_report_cards_body
        )

    async def _send_parent_report_cards_body() -> None:
        totals = {"academy_count": 0, "families": 0, "sent": 0, "failed": 0}

        async def _for_academy(academy_id: str, local_now: datetime) -> None:
            run = await app.state.parent_report_cards.execute(
                SendParentReportCardsCommand(academy_id=academy_id, local_now=local_now)
            )
            totals["academy_count"] += 1
            totals["families"] += run.families
            totals["sent"] += run.sent
            totals["failed"] += run.failed
            if run.retryable_failed:
                # Fail the local run so a later tick today re-claims the
                # retryable sends; a suppression stays done.
                raise RuntimeError(f"{run.retryable_failed} retryable send failures")

        await _run_local_daily("send_parent_report_cards", _for_academy)
        if totals["families"]:
            log.info("parent_report_cards_processed", extra=totals)

    async def _process_stripe_webhook_events() -> None:
        # 60s interval: keep TTL just under the interval so a clean run's early
        # release lets the next tick reclaim, and a crash frees the lease fast.
        await _run_leased_job(
            "process_stripe_webhook_events",
            timedelta(seconds=55),
            _process_stripe_webhook_events_body,
        )

    async def _process_stripe_webhook_events_body() -> None:
        # `quarantined` is tracked apart from `failed` (issue #437): a failure
        # is mid-retry, a quarantine has given up. Folding them together would
        # make the one number that reaches the logs mean two opposite things.
        totals = {"processed": 0, "failed": 0, "quarantined": 0}

        async def _drain(academy_id: str) -> None:
            processor = stripe_webhook_processors.get(academy_id)
            if processor is None:
                processor = compose_parent_webhook_handler(
                    db,
                    outbox,
                    stripe_gw,
                    academy_id=academy_id,
                )
                stripe_webhook_processors[academy_id] = processor
            for _ in range(25):
                result = await processor.process_next(
                    processor_id=f"scheduler-stripe-webhook-worker:{academy_id}"
                )
                if result.get("empty"):
                    break
                if result.get("processed"):
                    totals["processed"] += 1
                elif result.get("status") == "quarantined":
                    totals["quarantined"] += 1
                else:
                    totals["failed"] += 1

        await _run_isolated_per_academy(
            "process_stripe_webhook_events",
            await _scheduler_academy_ids(
                MongoAcademyRepository(db), scheduler_fallback_academy_id, include_suspended=True
            ),
            _drain,
        )
        if totals["processed"] or totals["failed"] or totals["quarantined"]:
            log.info("stripe_webhook_events_processed", extra=totals)

    async def _reconcile_stripe_payment_intents() -> None:
        await _run_leased_job(
            "reconcile_stripe_payment_intents",
            timedelta(minutes=5),
            _reconcile_stripe_payment_intents_body,
        )

    async def _reconcile_stripe_payment_intents_body() -> None:
        totals = {
            "academy_count": 0,
            "scanned": 0,
            "repaired": 0,
            "skipped": 0,
            "quarantined": 0,
            "failed": 0,
        }

        async def _reconcile(academy_id: str) -> None:
            with tenant_scope(academy_id):
                result = await ReconcileStripePaymentIntents(
                    stripe=stripe_gw,
                    ledger=MongoBillingLedgerRepository(db),
                    run_recorder=MongoBillingReconciliationRunRepository(db),
                    academy_id=academy_id,
                    connected_accounts=MongoConnectedAccountRepository(db),
                    settling_debits=MongoDunningStateRepository(db),
                ).execute(limit=100)
            totals["academy_count"] += 1
            totals["scanned"] += int(result.get("scanned") or 0)
            totals["repaired"] += int(result.get("repaired") or 0)
            totals["skipped"] += int(result.get("skipped") or 0)
            totals["quarantined"] += int(result.get("quarantined") or 0)
            totals["failed"] += int(result.get("failed") or 0)

        await _run_isolated_per_academy(
            "reconcile_stripe_payment_intents",
            await _scheduler_academy_ids(
                MongoAcademyRepository(db), scheduler_fallback_academy_id, include_suspended=True
            ),
            _reconcile,
        )
        if totals["repaired"] or totals["quarantined"] or totals["failed"]:
            log.info("stripe_payment_intent_reconciliation_processed", extra=totals)

    async def _process_dunning_retries() -> None:
        await _run_leased_job(
            "process_dunning_retries", timedelta(minutes=10), _process_dunning_retries_body
        )

    async def _process_dunning_retries_body() -> None:
        worker = getattr(app.state.admin, "process_dunning_retries", None)
        if worker is None:
            log.warning(
                "dunning_retries_worker_missing: process_dunning_retries is not "
                "wired on app.state.admin; dunning is NOT running",
            )
        totals = await _run_dunning_for_academies(
            academy_ids=await _scheduler_academy_ids(
                MongoAcademyRepository(db),
                scheduler_fallback_academy_id,
            ),
            late_fees=getattr(app.state, "apply_late_fees", None),
            worker=worker,
        )
        if (
            totals["processed"]
            or totals["dunned"]
            or totals["autopay_disabled"]
            or totals["late_fees_applied"]
            or totals["parked"]
            or totals["academy_failures"]
        ):
            log.info("dunning_retries_processed", extra=totals)

    async def _send_past_due_reminders() -> None:
        await _run_leased_job(
            "send_past_due_reminders", timedelta(minutes=10), _send_past_due_reminders_body
        )

    async def _send_past_due_reminders_body() -> None:
        """Issue #774: the due+N reminder sweep, one academy-local day at a time.

        Hourly tick rather than a single fixed-hour cron, and the calendar date
        comes from EACH ACADEMY's timezone: the acceptance criteria say
        "academy timezone", and a scheduler-timezone cron would mail an academy
        on the other side of the date line on the wrong local day. The sweep
        runs once per academy-local day, from the first tick at or after
        ``_PAST_DUE_REMINDER_LOCAL_HOUR``:20 local (Settings Phase 4: a missed
        09:20 tick now catches up later that day instead of losing it, and one
        academy failing no longer stops the rest). The offsets themselves come
        from Settings -> Billing rules, and an empty list sends nothing.
        """
        totals = {"academy_count": 0, "considered": 0, "sent": 0, "already_sent": 0, "failed": 0}

        async def _for_academy(_academy_id: str, local_now: datetime) -> None:
            billing_settings = await MongoBillingSettingsRepository(db).get()
            result = await app.state.admin.send_past_due_reminders.execute(
                today=local_now.date(),
                reminder_days=billing_settings.reminder_days,
            )
            totals["academy_count"] += 1
            totals["considered"] += result.considered
            totals["sent"] += result.sent
            totals["already_sent"] += result.already_sent
            totals["failed"] += result.failed

        await _run_local_daily("send_past_due_reminders", _for_academy)
        if totals["sent"] or totals["failed"]:
            log.info("past_due_reminders_processed", extra=totals)

    async def _generate_monthly_invoices() -> None:
        # 30-minute TTL: a full generation run walks every active enrollment in
        # every academy, so the lease must outlive a slow run rather than let a
        # second machine start a duplicate pass mid-flight.
        await _run_leased_job(
            "generate_monthly_invoices", timedelta(minutes=30), _generate_monthly_invoices_body
        )

    async def _generate_monthly_invoices_body() -> None:
        # Hourly tick; each academy generates once per academy-local day from
        # 03:00 local (LOCAL_DAILY_JOBS). The per-academy gate and catch-up
        # rules live in _run_monthly_invoice_generation (module level,
        # directly testable). Settings Phase 4: it is handed the ACADEMY-LOCAL
        # now, so billing_day and the period are read on the academy's own
        # calendar, not the scheduler zone's.

        async def _get_billing_settings() -> Any:
            return await MongoBillingSettingsRepository(db).get()

        async def _generate(period: str) -> Any:
            return await app.state.admin.generate_monthly_payments.execute(
                GenerateMonthlyPaymentsCommand(period=period)
            )

        async def _generate_new_enrollments(period: str) -> Any:
            return await app.state.admin.generate_monthly_payments.execute(
                GenerateMonthlyPaymentsCommand(period=period, new_enrollments_only=True)
            )

        # Issue #430: generation creates invoices, this sends them. Absent on
        # an older composition bundle, in which case generation behaves as it
        # did before and nothing is emailed.
        send_invoices = getattr(app.state.admin, "send_generated_invoices", None)

        totals: dict[str, int] = {}
        periods: list[str] = []

        async def _for_academy(academy_id: str, local_now: datetime) -> None:
            # Settings overhaul PR 26: once a scheduled plan price change's
            # month has started, move the linked class fees and the plan price
            # together (links stay current, the class editor shows the fee
            # charged). Charges do not depend on it (every charge path already
            # reads the month's price), so a failure is logged and never
            # blocks generation.
            try:
                await app.state.admin_pricing.apply_due_price_changes.execute(
                    academy_id=academy_id, period=local_now.strftime("%Y-%m")
                )
            except Exception:
                log.exception("plan_price_changes_apply_failed academy=%s", academy_id)
            academy_totals = await _run_monthly_invoice_generation(
                db=db,
                academy_ids=[academy_id],
                get_billing_settings=_get_billing_settings,
                generate=_generate,
                now=local_now,
                send_invoices=send_invoices,
                generate_new_enrollments=_generate_new_enrollments,
            )
            for key, value in academy_totals.items():
                totals[key] = totals.get(key, 0) + value
            periods.append(local_now.strftime("%Y-%m"))
            # Fail this academy's local run so the marker goes to failed and the
            # next hourly ticks today retry it (local_clock.MAX_ATTEMPTS).
            # Generation is idempotent and the send pass only selects
            # undelivered invoices, so a retry never duplicates either.
            reason = _monthly_generation_retry_reason(academy_totals)
            if reason:
                raise RuntimeError(f"monthly invoice run incomplete: {reason}")

        await _run_local_daily("generate_monthly_invoices", _for_academy)
        if not periods:
            # No academy reached its local 03:00 on this tick: the leased
            # wrapper's heartbeat is the whole record.
            return
        # Job-level record for the daily ops digest (issue #428), kept here in
        # the job wrapper rather than inside _run_monthly_invoice_generation so
        # that helper stays a pure, injectable unit. It is complementary to the
        # per-(academy, period) rows _record_monthly_generation writes to
        # `billing_generation_runs`: those drive the catch-up gate, this answers
        # "did the scheduled job run, and what did the last real run do".
        #
        # `academy_count` counts only academies that actually attempted
        # generation this tick, which is exactly the "meaningful" bar: on the
        # ~29 days a month when nothing is due, record nothing here (the leased
        # wrapper writes the heartbeat) instead of overwriting the last real
        # run's counts with zeros — those counts are the signal the digest
        # exists to surface. A tick that only emailed (issue #430's retry path:
        # generation was already recorded, but invoices were still undelivered)
        # is meaningful too — otherwise a month-long email outage would be
        # invisible in the digest on all 29 days that did not generate.
        if not (
            totals["academy_count"]
            or totals["invoices_emailed"]
            or totals["invoice_autopay_notices_sent"]
            or totals["invoice_emails_failed"]
            # #1033: a failed pass is a signal, not an idle tick, even on a
            # retry-only tick that generated nothing and emailed nothing.
            or totals["invoice_email_pass_failed"]
            or totals["invoice_mint_send_failed"]
            or totals["generation_failed"]
            or totals.get("new_enrollment_sweep_created", 0)
            or totals.get("new_enrollment_sweep_failed", 0)
        ):
            return
        counts = {key: value for key, value in totals.items() if key != "created"}
        # Match the log line's `created_count` naming (#440) so the email and
        # the structured log read the same.
        counts["created_count"] = totals["created"]
        # Settings Phase 4: academies generate on separate hourly ticks, so
        # the counts are summed over the ops-digest cycle rather than replaced
        # per tick (a later academy's tick must not hide BLNO's generation).
        await accumulate_job_run(
            db,
            INVOICE_GENERATION_JOB,
            counts,
            cycle=ops_digest_cycle(datetime.now(scheduler.timezone)),  # type: ignore[union-attr]
            period=max(periods),
        )

    async def _send_ops_digest() -> None:
        await _run_leased_job("send_ops_digest", timedelta(minutes=30), _send_ops_digest_body)

    async def _ledger_integrity_gaps(now: datetime) -> dict[str, int]:
        academy_ids = await _scheduler_academy_ids(
            MongoAcademyRepository(db), scheduler_fallback_academy_id
        )
        return await count_ledger_integrity_gaps(db, academy_ids=academy_ids, now=now)

    async def _send_ops_digest_body() -> None:
        # Owner-facing, cross-academy summary of the things that fail silently:
        # quarantined/failed Stripe webhooks, dead-letter events, dunning
        # terminals, and the last invoice-generation run. Unset OPS_ALERT_EMAIL
        # ⇒ log and skip (no recipient to fail over to).
        recipient_email = (settings.ops_alert_email or "").strip()
        if not recipient_email:
            log.info("ops_digest_skipped: OPS_ALERT_EMAIL is not configured")
            return
        # Stamp the snapshot in the scheduler timezone: the cron fires at 07:00
        # local, so a UTC stamp would put yesterday's date on the subject line
        # in any UTC+ deployment.
        digest_now = datetime.now(scheduler.timezone)  # type: ignore[union-attr]
        snapshot = await collect_ops_digest(
            db,
            now=digest_now,
            ledger_integrity=lambda: _ledger_integrity_gaps(digest_now),
        )
        subject, body = render_ops_digest(snapshot)
        outcome = await app.state.ops_digest_sender.send(
            recipient=ResolvedRecipient(
                user_id="ops-alert",
                email=recipient_email,
                display_name="Ops",
            ),
            subject=subject,
            body=body,
        )
        extra = {
            "ok": bool(getattr(outcome, "ok", False)),
            "failed_reason": getattr(outcome, "failed_reason", None),
            "webhooks_quarantined": snapshot.webhooks_quarantined,
            "webhooks_quarantined_recent": snapshot.webhooks_quarantined_recent,
            "webhooks_failed": snapshot.webhooks_failed,
            "webhooks_failed_stale": snapshot.webhooks_failed_stale,
            "dead_letter_total": snapshot.dead_letter_total,
            "dead_letter_recent": snapshot.dead_letter_recent,
            "dunning_terminals_recent": snapshot.dunning_terminals_recent,
            "digest_sends_failed": snapshot.digest_sends_failed,
            "digest_sends_failed_exhausted": snapshot.digest_sends_failed_exhausted,
            "ledger_integrity_gaps": snapshot.ledger_integrity_gaps,
        }
        if extra["ok"]:
            log.info("ops_digest_processed", extra=extra)
        else:
            # The alerting channel failing is itself an alert. Resend never
            # raises — a rejected send comes back as SendOutcome(ok=False) — so
            # without this the digest would go missing in silence.
            log.error("ops_digest_send_failed", extra=extra)
            capture_message(f"Ops digest send failed: {extra['failed_reason']}")

    async def _send_owner_daily_brief() -> None:
        await _run_leased_job(
            "send_owner_daily_brief", timedelta(minutes=30), _send_owner_daily_brief_body
        )

    async def _send_owner_daily_brief_body() -> None:
        # Issue #776: the academy-owner counterpart to the engineering ops
        # digest above. Deliberately a second job rather than extra sections on
        # the ops digest — different audience, different content, and the
        # channel that reports "email is broken" keeps its own recipient.
        #
        # One brief per academy, scoped to that academy's rows and sent to its
        # active owners (composition/owner_brief.py). The house academy (BLNO)
        # keeps OWNER_BRIEF_EMAIL / OPS_ALERT_EMAIL as its recipient when set;
        # no other academy's brief ever goes to those addresses.
        #
        # The 30-minute lease plus the once-per-local-day run marker are what
        # stop the 2026-09-02 hourly-resend class of bug: two app instances,
        # or two hourly ticks, send one brief per academy per day, not two.
        # Settings Phase 4: each academy's brief goes out at 07:30 on ITS
        # clock, stamped with its local now (the subject's date label). It
        # gets ONE claim per academy-local day (LOCAL_DAILY_JOB_MAX_ATTEMPTS):
        # a brief that failed, crashed or was cancelled by a deploy mid-send
        # is reported and not retried, since a retry could re-send to owners
        # already sent.
        totals = dict.fromkeys(
            ("academies", "sent", "send_failed", "skipped_no_recipient", "failed"), 0
        )

        async def _for_academy(academy_id: str, local_now: datetime) -> None:
            summary = await send_owner_daily_briefs(
                db,
                sender=app.state.ops_digest_sender,
                family_index=app.state.admin_family_index.index,
                academy_ids=[academy_id],
                house_academy_id=settings.house_academy_id or runtime_academy_id,
                override_email=settings.owner_brief_email or settings.ops_alert_email,
                now=local_now,
                frontend_url=settings.frontend_url,
            )
            for key in totals:
                totals[key] += int(getattr(summary, key, 0) or 0)

        await _run_local_daily("send_owner_daily_brief", _for_academy)
        if totals["academies"]:
            log.info("owner_briefs_run", extra=totals)

    async def _send_coach_daily_digests() -> None:
        await _run_leased_job(
            "send_coach_daily_digests", timedelta(minutes=10), _send_coach_daily_digests_body
        )

    async def _send_coach_daily_digests_body() -> None:
        # Hourly tick. The job runs every hour and only sends for academies whose
        # *effective* digest hour has been reached on the academy's own clock.
        # The env vars (settings.coach_digest_enabled/hour) are deprecated
        # defaults: they only apply until an admin saves per-academy values, so
        # existing deployments keep their original single daily send with no
        # behaviour change. Idempotency is preserved by the existing
        # per-(academy, coach, date) try_claim — re-running the same hour sends
        # nothing.
        #
        # Settings Phase 4: ``coach_digest_hour`` and ``digest_date`` are read
        # on EACH ACADEMY's clock (``academies.timezone``, else
        # LEGACY_FALLBACK_TIMEZONE), see ``digest_due_date``; one academy
        # failing is reported and never stops the rest.
        now = datetime.now(UTC)
        academy_repo = MongoAcademyRepository(db)
        totals = {
            "academy_count": 0,
            "coaches": 0,
            "sent": 0,
            "skipped_empty": 0,
            "failed": 0,
            "already_claimed": 0,
            "failed_academies": 0,
        }
        for academy_id in await _scheduler_academy_ids(
            academy_repo,
            scheduler_fallback_academy_id,
        ):
            try:
                # Read the raw notifications subdoc so an *unset* override falls
                # back to the env default (key present but False is a deliberate
                # opt-out).
                doc = await academy_repo.find_by_id(academy_id)
                notifs = (doc or {}).get("notifications") or {}
                schedule = resolve_digest_schedule(
                    academy_enabled=notifs.get("coach_digest_enabled"),
                    academy_hour=notifs.get("coach_digest_hour"),
                    env_enabled=settings.coach_digest_enabled,
                    env_hour=settings.coach_digest_hour,
                )
                # `>=`, not `==` (``digest_window_open``): the digest hour OPENS
                # the window rather than being the only chance, so a Resend
                # outage or a deploy spanning that hour does not lose the day
                # (issue #542). A `sent` claim is never re-claimed, even with
                # the unique index missing (the 2026-09-02 hourly resend). The
                # window closes at local midnight, when `digest_date` rolls.
                on_date = digest_due_date(
                    schedule, now, academy_clock_timezone((doc or {}).get("timezone"))
                )
                if on_date is None:
                    continue
                with tenant_scope(academy_id):
                    result = await app.state.coach_digest.execute(
                        SendCoachDailyDigestCommand(
                            academy_id=academy_id,
                            digest_date=on_date,
                            admin_cc_enabled=bool(notifs.get("daily_digest_to_admin", False)),
                        )
                    )
            except Exception:
                totals["failed_academies"] += 1
                # Reaches Sentry once, through its logging integration (ERROR).
                log.exception("coach_daily_digest_academy_failed academy=%s", academy_id)
                continue
            totals["academy_count"] += 1
            totals["coaches"] += result.total_coaches
            totals["sent"] += result.sent
            totals["skipped_empty"] += result.skipped_empty
            totals["failed"] += result.failed
            totals["already_claimed"] += result.already_claimed
        if totals["coaches"] or totals["failed_academies"]:
            log.info("coach_daily_digests_processed", extra=totals)

    async def _send_parent_daily_digests() -> None:
        await _run_leased_job(
            "send_parent_daily_digests", timedelta(minutes=10), _send_parent_daily_digests_body
        )

    async def _send_parent_daily_digests_body() -> None:
        # Hourly tick, mirroring _send_coach_daily_digests: only sends for
        # academies whose *effective* parent-digest hour has been reached on
        # the academy's own clock (Settings Phase 4, ``digest_due_date``). The
        # env vars (settings.parent_digest_enabled/hour) are deprecated defaults
        # that apply only until an admin saves per-academy values. Idempotency
        # is the per-(academy, parent, date) try_claim, so a re-run within the
        # same day sends nothing. ``digest_date`` is the academy-local date the
        # CRM Messages thread reads (parent_digest_sends.digest_date).
        now = datetime.now(UTC)
        academy_repo = MongoAcademyRepository(db)
        totals = {
            "academy_count": 0,
            "parents": 0,
            "sent": 0,
            "skipped_empty": 0,
            "failed": 0,
            "already_claimed": 0,
            "failed_academies": 0,
        }
        for academy_id in await _scheduler_academy_ids(
            academy_repo,
            scheduler_fallback_academy_id,
        ):
            try:
                doc = await academy_repo.find_by_id(academy_id)
                notifs = (doc or {}).get("notifications") or {}
                schedule = resolve_digest_schedule(
                    academy_enabled=notifs.get("parent_digest_enabled"),
                    academy_hour=notifs.get("parent_digest_hour"),
                    env_enabled=settings.parent_digest_enabled,
                    env_hour=settings.parent_digest_hour,
                )
                # Same `>=` window as the coach digest above (issue #542).
                on_date = digest_due_date(
                    schedule, now, academy_clock_timezone((doc or {}).get("timezone"))
                )
                if on_date is None:
                    continue
                # A fresh use case (and its provider) per academy per tick — NOT
                # ``app.state.parent_digest`` — because ``_ParentDigestProvider``
                # memoizes academy/program lookups and "today's" occurrences on
                # itself (#531) for the lifetime of the instance it is called
                # on. A process-lifetime singleton reused across every academy
                # in this loop would leak academy A's cached occurrences/academy
                # doc into academy B's run on the same tick (cross-tenant data
                # in a parent's email) and would never notice an admin's later
                # edit to the academy doc or default program. Composing here
                # scopes the provider to one run, for one academy.
                with tenant_scope(academy_id):
                    result = await compose_send_parent_daily_digest(db).execute(
                        SendParentDailyDigestCommand(
                            academy_id=academy_id,
                            digest_date=on_date,
                        )
                    )
            except Exception:
                totals["failed_academies"] += 1
                # Reaches Sentry once, through its logging integration (ERROR).
                log.exception("parent_daily_digest_academy_failed academy=%s", academy_id)
                continue
            totals["academy_count"] += 1
            totals["parents"] += result.total_parents
            totals["sent"] += result.sent
            totals["skipped_empty"] += result.skipped_empty
            totals["failed"] += result.failed
            totals["already_claimed"] += result.already_claimed
        if totals["parents"] or totals["failed_academies"]:
            log.info("parent_daily_digests_processed", extra=totals)

    # settings.scheduler_tz is now only the trigger zone for the jobs that are
    # genuinely platform-wide: the engineering ops digest (one cross-academy
    # email to the operator at 07:00). Every per-academy daily job in
    # LOCAL_DAILY_JOBS ticks hourly in UTC and decides per academy on the
    # academy's own clock; the interval jobs have no wall-clock time at all.
    scheduler = AsyncIOScheduler(
        timezone=settings.scheduler_tz,
        # APScheduler's default misfire_grace_time is 1 second, so any event-loop
        # stall longer than that counts as a miss. With the EVENT_JOB_MISSED
        # listener registered below, that default would turn routine stalls on
        # the 60s webhook-drain job into a steady stream of alerts. 30s is well
        # inside every job's own interval and still catches a real stall.
        job_defaults={"misfire_grace_time": 30},
    )
    scheduler.add_job(
        _process_scheduled_resumes,
        "cron",
        minute=LOCAL_DAILY_JOBS["process_scheduled_resume_actions"].minute,
        timezone=UTC,
        id="process_scheduled_resume_actions",
        replace_existing=True,
        # Parity with the other jobs: prevent a slow run from overlapping the
        # next tick within this process. (Cross-machine exclusivity still
        # depends on a single Fly machine — see deferred leader-election note.)
        max_instances=1,
    )
    scheduler.add_job(
        _process_scheduled_cancellations,
        "cron",
        minute=15,
        id="process_scheduled_cancellation_actions",
        replace_existing=True,
        max_instances=1,
    )
    # Always registered: with the setting off nothing is queued, so a tick is
    # one empty read per academy, and a campaign queued before a switch-off
    # still drains instead of sitting in "sending".
    scheduler.add_job(
        _process_campaign_queue,
        "interval",
        minutes=1,
        id="process_campaign_queue",
        replace_existing=True,
        max_instances=1,
    )
    scheduler.add_job(
        _process_pending_seats,
        "interval",
        minutes=5,
        id="process_pending_seats",
        replace_existing=True,
        max_instances=1,
    )
    scheduler.add_job(
        _sweep_expired_waitlist_offers,
        "cron",
        minute=35,
        id="sweep_expired_waitlist_offers",
        replace_existing=True,
        max_instances=1,
    )
    scheduler.add_job(
        _execute_account_deletions,
        "cron",
        minute=50,
        id="execute_account_deletions",
        replace_existing=True,
        max_instances=1,
    )
    scheduler.add_job(
        _expire_makeup_requests,
        "cron",
        minute=LOCAL_DAILY_JOBS["expire_makeup_requests"].minute,
        timezone=UTC,
        id="expire_makeup_requests",
        replace_existing=True,
        max_instances=1,
    )
    # Issue #697 (defect #4 fix): these three use cases were composed onto
    # app.state.enrollment_holds but never registered with the scheduler, so
    # no hold ever expired, no crashed reclaim was ever recovered, and no
    # reminder was ever sent. The reminder sweep is DAILY, not monthly — a
    # monthly cron that misses a single tick would skip a whole month
    # (contract §4.3 [DERIVED]).
    scheduler.add_job(
        _expire_due_holds,
        "cron",
        minute=LOCAL_DAILY_JOBS["expire_due_holds"].minute,
        timezone=UTC,
        id="expire_due_holds",
        replace_existing=True,
        max_instances=1,
    )
    scheduler.add_job(
        _send_hold_reminders,
        "cron",
        minute=LOCAL_DAILY_JOBS["send_hold_reminders"].minute,
        timezone=UTC,
        id="send_hold_reminders",
        replace_existing=True,
        max_instances=1,
    )
    # Wall-clock crons, not intervals: an interval restarts its timer on every
    # boot, so each deploy pushed these runs out (G:jobs_data_infra:3).
    scheduler.add_job(
        _process_stalled_hold_reclaims,
        "cron",
        minute="*/15",
        id="process_stalled_hold_reclaims",
        replace_existing=True,
        max_instances=1,
    )
    scheduler.add_job(
        _send_win_back_notices,
        "cron",
        minute=LOCAL_DAILY_JOBS["send_win_back_notices"].minute,
        timezone=UTC,
        id="send_win_back_notices",
        replace_existing=True,
        max_instances=1,
    )
    scheduler.add_job(
        _create_trial_follow_ups,
        "cron",
        minute=LOCAL_DAILY_JOBS["create_trial_follow_ups"].minute,
        timezone=UTC,
        id="create_trial_follow_ups",
        replace_existing=True,
        max_instances=1,
    )
    scheduler.add_job(
        _send_trial_reminders,
        "cron",
        minute=LOCAL_DAILY_JOBS["send_trial_reminders"].minute,
        timezone=UTC,
        id="send_trial_reminders",
        replace_existing=True,
        max_instances=1,
    )
    scheduler.add_job(
        _send_trial_no_show_follow_ups,
        "cron",
        minute=LOCAL_DAILY_JOBS["send_trial_no_show_follow_ups"].minute,
        timezone=UTC,
        id="send_trial_no_show_follow_ups",
        replace_existing=True,
        max_instances=1,
    )
    scheduler.add_job(
        _send_checkout_recovery_notices,
        "cron",
        minute=LOCAL_DAILY_JOBS["send_checkout_recovery_notices"].minute,
        timezone=UTC,
        id="send_checkout_recovery_notices",
        replace_existing=True,
        max_instances=1,
    )
    scheduler.add_job(
        _send_nurture_steps,
        "cron",
        minute=LOCAL_DAILY_JOBS["send_nurture_steps"].minute,
        timezone=UTC,
        id="send_nurture_steps",
        replace_existing=True,
        max_instances=1,
    )
    scheduler.add_job(
        _resend_due_owner_alerts,
        "cron",
        minute=LOCAL_DAILY_JOBS["resend_due_owner_alerts"].minute,
        timezone=UTC,
        id="resend_due_owner_alerts",
        replace_existing=True,
        max_instances=1,
    )
    scheduler.add_job(
        _process_referrals,
        "cron",
        minute=LOCAL_DAILY_JOBS["process_referrals"].minute,
        timezone=UTC,
        id="process_referrals",
        replace_existing=True,
        max_instances=1,
    )
    scheduler.add_job(
        _auto_approve_level_ups,
        "cron",
        minute=LOCAL_DAILY_JOBS["auto_approve_level_ups"].minute,
        timezone=UTC,
        id="auto_approve_level_ups",
        replace_existing=True,
        max_instances=1,
    )
    scheduler.add_job(
        _send_parent_evening_wins,
        "cron",
        minute=LOCAL_DAILY_JOBS["send_parent_evening_wins"].minute,
        timezone=UTC,
        id="send_parent_evening_wins",
        replace_existing=True,
        max_instances=1,
    )
    scheduler.add_job(
        _send_parent_report_cards,
        "cron",
        minute=LOCAL_DAILY_JOBS["send_parent_report_cards"].minute,
        timezone=UTC,
        id="send_parent_report_cards",
        replace_existing=True,
        max_instances=1,
    )
    # Issue #774: hourly tick; each academy's sweep runs once per local day
    # from 09:20 local (LOCAL_DAILY_JOBS), so one cron serves every timezone.
    scheduler.add_job(
        _send_past_due_reminders,
        "cron",
        minute=LOCAL_DAILY_JOBS["send_past_due_reminders"].minute,
        timezone=UTC,
        id="send_past_due_reminders",
        replace_existing=True,
        max_instances=1,
    )
    scheduler.add_job(
        _process_stripe_webhook_events,
        "interval",
        seconds=60,
        id="process_stripe_webhook_events",
        replace_existing=True,
        max_instances=1,
    )
    scheduler.add_job(
        _reconcile_stripe_payment_intents,
        "cron",
        minute="*/10",
        id="reconcile_stripe_payment_intents",
        replace_existing=True,
        max_instances=1,
    )
    scheduler.add_job(
        _process_dunning_retries,
        "cron",
        minute=5,
        id="process_dunning_retries",
        replace_existing=True,
        max_instances=1,
    )
    # Automated monthly invoice generation (issue #288). Ticks hourly and runs
    # once per academy-local day from 03:00 local (Settings Phase 4); each run
    # generates for an academy with an unfinished period — its billing_day has
    # passed and no successful run is recorded yet (issue #431). A failed,
    # partial or email-failing run fails its local-day marker, so the next
    # hourly ticks retry it (up to local_clock.MAX_ATTEMPTS a day), and the
    # next day's run picks up anything still unfinished. The first autopay
    # charge is NOT scheduled here — it is already the attempt-0 rung of the
    # existing dunning ladder, which picks up any invoice once its due_date
    # passes (see prepare_due_states / DUNNING_SCHEDULE_DAYS). Adding a second
    # charge trigger here would risk double-charging the same invoice.
    scheduler.add_job(
        _generate_monthly_invoices,
        "cron",
        minute=LOCAL_DAILY_JOBS["generate_monthly_invoices"].minute,
        timezone=UTC,
        id="generate_monthly_invoices",
        replace_existing=True,
        max_instances=1,
    )
    # Coach teaching-plan digest. The sender is composed unconditionally so the
    # per-academy override (and the test-send use case) work regardless of the
    # env flag; the composed sender is still the stub unless email delivery is
    # explicitly on. The cron is now ALWAYS hourly: each tick the job resolves
    # the effective per-academy schedule and only sends for academies whose
    # effective hour has been reached on the academy's own clock (env flag =
    # deprecated default — ZERO behaviour change until an admin saves
    # per-academy values).
    app.state.coach_digest = compose_send_coach_daily_digest(db)
    scheduler.add_job(
        _send_coach_daily_digests,
        "cron",
        hour="*",
        minute=0,
        id="send_coach_daily_digests",
        replace_existing=True,
        max_instances=1,
    )
    # Parent daily digest — same hourly-tick + per-academy-effective-hour model as
    # the coach digest above; composed fresh per academy per tick inside
    # ``_send_parent_daily_digests_body`` (not stashed on ``app.state`` like the
    # coach digest) because ``_ParentDigestProvider`` memoizes per-run state on
    # itself and must not be shared across academies or across ticks (#531).
    scheduler.add_job(
        _send_parent_daily_digests,
        "cron",
        hour="*",
        minute=0,
        id="send_parent_daily_digests",
        replace_existing=True,
        max_instances=1,
    )
    # The digest claim no longer depends on the unique indexes (see
    # digest_claim.claim_digest_send: it verifies after inserting), but with
    # them a claim is one indexed round trip and a concurrent collision is a
    # duplicate-key error rather than a withdraw-and-wait — and their absence
    # went unnoticed until the 2026-09-02 hourly-resend incident. Surface the
    # drift; never block boot on it.
    try:
        missing_claim_indexes = await missing_digest_claim_indexes(db)
    except Exception:
        log.warning("digest_claim_index_check_failed", exc_info=True)
    else:
        if missing_claim_indexes:
            log.error("digest_claim_indexes_missing", extra={"missing": missing_claim_indexes})
            capture_message(
                "Digest claim unique indexes missing: " + ", ".join(missing_claim_indexes)
            )
    # Daily owner ops digest (issue #428) — the counterpart to the scheduler
    # error listener below: the listener reports failures as they happen, this
    # reports the state that accumulates silently. Fixed daily cron in
    # settings.scheduler_tz; skipped entirely when OPS_ALERT_EMAIL is unset.
    app.state.ops_digest_sender = compose_ops_digest_sender()
    # Issue #435: an expired Resend key used to be invisible — every send became
    # SendOutcome(ok=False) and mail stopped for weeks. Probe it once at boot so
    # a dead credential is reported on the deploy that broke it. Only a real
    # authentication verdict alerts; a timeout or provider 5xx is undetermined
    # and must not page anyone. Never fatal: a mail outage must not stop the app
    # from serving requests.
    await _verify_email_credentials(compose_email_credential_probe())
    # L11 item 9: production must not boot silently without bounce ingestion
    # or unsubscribe links. A warning, never a crash.
    for warning in settings.email_config_warnings().values():
        log.warning("email_config_incomplete: %s", warning)
        capture_message(f"Email configuration incomplete: {warning}")
    scheduler.add_job(
        _send_ops_digest,
        "cron",
        hour=OPS_DIGEST_HOUR,
        minute=0,
        id="send_ops_digest",
        replace_existing=True,
        max_instances=1,
    )
    # Issue #776: the owners' briefs, half an hour behind the ops digest so the
    # two never contend for the same send window. Same gated send port; one
    # brief per academy to its owners (the house academy keeps
    # OWNER_BRIEF_EMAIL / OPS_ALERT_EMAIL when set).
    scheduler.add_job(
        _send_owner_daily_brief,
        "cron",
        minute=LOCAL_DAILY_JOBS["send_owner_daily_brief"].minute,
        timezone=UTC,
        id="send_owner_daily_brief",
        replace_existing=True,
        max_instances=1,
    )
    # Job crashes and misfires previously died in APScheduler's own logger and
    # never reached Sentry (only the request path was instrumented).
    scheduler.add_listener(handle_scheduler_job_event, EVENT_JOB_ERROR | EVENT_JOB_MISSED)
    # Cutover to the academy-clock scheduler (Settings Phase 4): where the
    # old fixed-hour cron already ran today, mark today done so a deploy after
    # 07:30 does not send a second owner brief (and so on). Every tick repeats
    # this check (run_local_daily_job) for an old machine still running during
    # a rolling deploy; seed_job_heartbeats' boot stamp is marked as ours and
    # never reads as "the old cron ran today".
    try:
        await seed_markers_from_legacy_heartbeats(
            db,
            schedules=LOCAL_DAILY_JOBS,
            academy_ids=await _scheduler_academy_ids(
                MongoAcademyRepository(db), scheduler_fallback_academy_id
            ),
            zone_for=_academy_clock,
            now=datetime.now(UTC),
            legacy_hourly_jobs=LEGACY_HOURLY_LOCAL_JOBS,
        )
    except Exception:
        log.warning("scheduler_run_marker_seed_failed", exc_info=True)
    # Boot-time heartbeat for every job without one, so the first ops digest
    # after a deploy (or in a fresh database) does not list every job whose
    # first tick is still ahead — itself included — as "never recorded".
    await seed_job_heartbeats(db)
    scheduler.start()
    app.state.scheduler = scheduler
    # Fly does not restart a machine whose health check fails, so a dead
    # scheduler or dispatcher exits the process instead (G:jobs_data_infra:6).
    worker_watchdog = asyncio.create_task(watch_for_dead_workers(scheduler, dispatcher))

    app.state.bootstrap_academy = BootstrapAcademy(
        store=MongoTenantBootstrapStore(db),
        invoice_prefix_assigner=compose_invoice_prefix_assigner(db),
    )

    try:
        yield
    finally:
        worker_watchdog.cancel()
        if scheduler is not None:
            await _drain_scheduler(scheduler, drain_seconds=SCHEDULER_DRAIN_TIMEOUT_SECONDS)
            scheduler.shutdown(wait=False)
        await dispatcher.stop()
        client.close()


def _previous_period(period: str) -> str:
    """``"2026-01"`` -> ``"2025-12"``."""
    year, month = (int(part) for part in period.split("-", 1))
    return f"{year - 1}-12" if month == 1 else f"{year}-{month - 1:02d}"


async def _monthly_generation_recorded(
    db: AsyncIOMotorDatabase[Any],
    academy_id: str,
    period: str,
) -> bool:
    """True iff a monthly generation run for ``(academy_id, period)`` succeeded.

    Issue #431: the scheduler retries an academy every day until one run
    completes, so it needs a record of success. This is a scheduling
    stop-condition, not an invoice-level guard — duplicate invoices are
    prevented by the deterministic invoice ids and the ``billing_invoice_keys``
    unique index inside generate_monthly_payments.
    """
    doc = await db[MONTHLY_GENERATION_RUNS_COLLECTION].find_one(
        {"academy_id": academy_id, "period": period},
        {"_id": 1},
    )
    return doc is not None


async def _has_monthly_generation_history(
    db: AsyncIOMotorDatabase[Any],
    academy_id: str,
) -> bool:
    """True iff this academy has *any* recorded generation run.

    Gates the prior-period catch-up. An academy with no history at all is
    either newly onboarded or predates this feature; attempting the prior
    period for it would invoice enrollments for a month they may not have been
    enrolled in (``generate_monthly_payments`` charges every currently active
    enrollment for the requested period regardless of when it was created).
    Once an academy has generated at least once, a *missing* prior period
    genuinely means "we were running and lost that month" — which is exactly
    the case this catch-up exists to repair.
    """
    doc = await db[MONTHLY_GENERATION_RUNS_COLLECTION].find_one(
        {"academy_id": academy_id},
        {"_id": 1},
    )
    return doc is not None


async def _record_monthly_generation(
    db: AsyncIOMotorDatabase[Any],
    academy_id: str,
    period: str,
    now: datetime,
    log: logging.Logger,
) -> bool:
    """Record a completed generation run so later ticks skip this period.

    Never raises. The write lives outside the generation ``try`` on purpose: a
    ``DuplicateKeyError`` from two machines racing the 0151 unique index (or
    any transient write blip) must not be logged as a *generation* failure for
    a run that actually created invoices, nor drop that academy from the run
    summary. A lost record only costs a redundant idempotent pass next tick.
    """
    try:
        await db[MONTHLY_GENERATION_RUNS_COLLECTION].update_one(
            {"academy_id": academy_id, "period": period},
            {
                "$set": {"completed_at": now},
                "$setOnInsert": {"academy_id": academy_id, "period": period},
            },
            upsert=True,
        )
    except DuplicateKeyError:
        # Another machine recorded the same (academy, period) first. Benign:
        # the stop-condition this write exists to create already holds.
        return True
    except Exception:
        log.warning(
            "monthly_generation_run_record_failed academy=%s period=%s; "
            "generation succeeded, next tick will re-attempt idempotently",
            academy_id,
            period,
            exc_info=True,
        )
        return False
    return True


async def _resolve_billing_day(
    get_billing_settings: Callable[[], Awaitable[Any]],
    academy_id: str,
    log: logging.Logger,
) -> int:
    """This academy's billing_day, degrading to the model default on failure.

    Settings are advisory for generation: the billing context's own rule is
    that a missing or unreadable billing_settings doc "must never block the
    monthly run" (see MongoMonthlyBillingGenerator._load_schedule). Skipping the
    academy on a read failure would make an unreadable settings doc a permanent
    silent skip — the exact failure mode issue #431 set out to remove.
    """
    try:
        settings = await get_billing_settings()
        return int(settings.billing_day)
    except Exception:
        log.warning(
            "monthly_generation_billing_settings_unreadable academy=%s; using default billing_day",
            academy_id,
            exc_info=True,
        )
        return int(BillingSettings.default("").billing_day)


_DUNNING_TOTAL_KEYS = (
    "prepared",
    "processed",
    "succeeded",
    "failed",
    "dunned",
    "transient",
    "parked",
    "technical_failures",
    "notifications_sent",
    "notifications_failed",
    "autopay_disabled",
)


async def _run_isolated_per_academy(
    job: str, academy_ids: Sequence[str], run: Callable[[str], Awaitable[None]]
) -> None:
    """Run ``run(academy_id)`` for each academy, then raise if any of them raised.

    One academy raising is logged (Sentry gets it through the logging
    integration) and skipped, so a broken Stripe connection or bad row in one
    academy never stops the money loops for the academies after it (A7-5;
    mirrors ``run_local_daily_job``).
    """
    failures = 0
    for academy_id in academy_ids:
        try:
            await run(academy_id)
        except Exception:
            failures += 1
            log.exception(
                "scheduled_job_academy_failed job=%s academy=%s",
                job,
                academy_id,
                extra={"job_id": job, "academy_id": academy_id},
            )
    if failures:
        # Every academy ran, but the job must still read as failed in Crons,
        # the heartbeat and healthz.
        raise RuntimeError(f"{job}: {failures} academy run(s) failed")


async def _run_dunning_for_academies(
    *, academy_ids: list[str], late_fees: Any | None, worker: Any | None
) -> dict[str, int]:
    """One dunning tick across academies; one academy's failure never skips the rest,
    but the tick raises at the end if any academy's retries failed.

    Late fees run BEFORE the retries: the fee raises balance_due_cents, so the
    dunning notice this same tick may send quotes the new total (#552).
    """
    totals = dict.fromkeys(
        ("academy_count", "academy_failures", "late_fees_applied", *_DUNNING_TOTAL_KEYS), 0
    )
    for academy_id in academy_ids:
        with tenant_scope(academy_id):
            if late_fees is not None:
                try:
                    fee_result = await late_fees.execute(academy_id=academy_id)
                except Exception:
                    log.exception("late_fee_pass_failed", extra={"academy_id": academy_id})
                else:
                    totals["late_fees_applied"] += int(fee_result.applied)
            if worker is None:
                continue
            try:
                result = await worker.execute(
                    limit=100,
                    worker_id=f"scheduler-dunning-worker:{academy_id}",
                )
            except Exception:
                # A CAS race in park/finish (or any other error) for one academy must
                # not cost every later academy its autopay collection this tick.
                log.exception("dunning_academy_failed", extra={"academy_id": academy_id})
                totals["academy_failures"] += 1
                continue
        totals["academy_count"] += 1
        for key in _DUNNING_TOTAL_KEYS:
            totals[key] += int(getattr(result, key, 0) or 0)
    if totals["academy_failures"]:
        # Every academy ran; the tick must still read as failed (heartbeat, Crons).
        raise RuntimeError(
            f"process_dunning_retries: {totals['academy_failures']} academy run(s) failed,"
            f" totals={totals}"
        )
    return totals


#: Days into a month the new-enrollment sweep still looks at the prior month.
_PRIOR_PERIOD_SWEEP_DAYS = 2


async def _run_monthly_invoice_generation(
    *,
    db: AsyncIOMotorDatabase[Any],
    academy_ids: list[str],
    get_billing_settings: Callable[[], Awaitable[Any]],
    generate: Callable[[str], Awaitable[Any]],
    now: datetime,
    send_invoices: Callable[[str], Awaitable[Any]] | None = None,
    generate_new_enrollments: Callable[[str], Awaitable[Any]] | None = None,
) -> dict[str, int]:
    """Generate monthly invoices for every academy with an unfinished period.

    Each academy generates on its own configured billing_day
    (``billing_settings.billing_day``, default 1, capped at 28 so no academy is
    skipped in February).

    Issue #431: the gate is "billing_day has passed AND no successful
    generation is recorded for the period", not ``billing_day == now.day``. An
    exact-day match meant a single failed 03:00 run (Mongo blip, lease
    handover, crash) silently skipped the whole month, recoverable only by an
    admin. Now a later run retries until one completes: the next hourly tick
    the same day (the job wrapper fails the academy's local-day marker when
    generation failed, was partial or the email pass raised, see
    ``_monthly_generation_retry_reason``), else the next day. A single failed
    email is left at delivery_failed for the next day's send pass.

    Two periods are considered each tick: the current one, and the immediately
    prior one when it is unrecorded *and* the academy has generation history
    (see _has_monthly_generation_history). Without the prior period the
    catch-up window would end at month end, so a February billing_day=28
    academy would still get exactly one attempt and a failure spanning the
    month boundary would lose that month forever.

    The per-(academy, period) record in ``billing_generation_runs`` is what
    stops the retry. Without it every academy would re-walk every active
    enrollment every day for the rest of the month, and — more importantly —
    enrollments created *after* billing_day would start getting a full
    current-period invoice, a behaviour change this fix does not intend.
    Correctness does not depend on the record: ``generate_monthly_payments``
    is idempotent via deterministic invoice ids plus the
    ``billing_invoice_keys`` guard, so a lost or unwritten record only costs a
    redundant pass that re-reports ``skipped_existing``.

    ``get_billing_settings``, ``generate`` and ``send_invoices`` are called
    inside the academy's ``tenant_scope``. All three are injected so the
    scheduling rules above can be tested without a running app.

    ``generate_new_enrollments`` (first-month billing) is the daily catch-up
    for that gap: once the current period is recorded, each run bills the
    enrollments CREATED this period that hold no invoice yet (staff roster
    adds, waitlist offers, registrations approved after billing_day), prorated
    from the day they joined, and rows RESUMED this period (pause resume, hold
    return) whose month went unbilled, prorated from the resume (G5). It never re-walks older rows, so the "no full
    invoice for a late joiner" rule above still holds for rows that predate
    it. Failures are counted (``new_enrollment_sweep_failed``) and do not
    force a same-day retry; the next day's run tries again.

    ``send_invoices`` (issue #430) emails the period's undelivered invoices.
    It runs on every run, not only the ones that generate — it is its own
    retry mechanism, since the generation gate above deliberately stops
    yielding a period once it has been generated. Its failures are contained
    to the academy (counted, never raised here), and a retry re-runs
    generation only for a period that is still unrecorded.
    """
    period = now.strftime("%Y-%m")
    prior_period = _previous_period(period)
    totals = {
        "academy_count": 0,
        "period_run_count": 0,
        "catch_up_run_count": 0,
        "partial_run_count": 0,
        "created": 0,
        "skipped_existing": 0,
        "skipped_no_charge": 0,
        "skipped_autopay": 0,
        "skipped_paused": 0,
        "repaired_orphan_keys": 0,
        "repaired_partial_invoices": 0,
        "failed_repair": 0,
        "failed_rows": 0,
        "skipped_reviewed": 0,
        "invoices_emailed": 0,
        "invoice_emails_failed": 0,
        "invoice_emails_skipped_autopay": 0,
        "invoice_autopay_notices_sent": 0,
        # Gate or generate() raised; the period stays unrecorded.
        "generation_failed": 0,
        # send_invoices itself raised (per-invoice failures are
        # invoice_emails_failed).
        "invoice_email_pass_failed": 0,
        # #1033: the notify-on-mint pass inside generation raised. Not a retry
        # reason: the sweep right after it re-selects every undelivered invoice.
        "invoice_mint_send_failed": 0,
        # First-month catch-up sweep (see docstring).
        "new_enrollment_sweep_created": 0,
        "new_enrollment_sweep_failed": 0,
    }
    log = logging.getLogger("backend.v2.scheduler")
    for academy_id in academy_ids:
        with tenant_scope(academy_id):
            try:
                due = await _due_periods(
                    db=db,
                    academy_id=academy_id,
                    period=period,
                    prior_period=prior_period,
                    get_billing_settings=get_billing_settings,
                    now=now,
                    log=log,
                )
            except Exception:
                # One academy's gate failure must not abort the run for the
                # rest. Nothing is recorded, so the next tick retries it.
                totals["generation_failed"] += 1
                log.exception(
                    "monthly_invoice_generation_gate_failed academy=%s period=%s",
                    academy_id,
                    period,
                )
                continue
            ran_any = False
            generated_periods: list[str] = []
            for run_period, is_catch_up in due:
                try:
                    result = await generate(run_period)
                except Exception:
                    # A failing academy/period leaves no record, so the next
                    # tick retries exactly this (academy, period).
                    totals["generation_failed"] += 1
                    log.exception(
                        "monthly_invoice_generation_failed academy=%s period=%s",
                        academy_id,
                        run_period,
                    )
                    continue
                ran_any = True
                generated_periods.append(run_period)
                totals["period_run_count"] += 1
                # #1033: the notify-on-mint pass already sent these; the sweep
                # below only finds what it left undelivered, so each invoice's
                # email outcome is counted exactly once across the two.
                mint_send = getattr(result, "mint_send", None)
                if mint_send is not None:
                    _fold_send_counts(totals, mint_send)
                if getattr(result, "mint_send_failed", False):
                    totals["invoice_mint_send_failed"] += 1
                created = int(getattr(result, "created", 0) or 0)
                failed_repair = int(getattr(result, "failed_repair", 0) or 0)
                failed_rows = int(getattr(result, "failed_rows", 0) or 0)
                if failed_repair or (failed_rows and run_period != prior_period):
                    # The run returned normally but swallowed per-enrollment
                    # failures (a repair, or G4 a row whose billing raised).
                    # Recording success here would switch off the daily retry
                    # for exactly the enrollments that still need it, so leave
                    # the period unrecorded and let the next tick re-attempt
                    # (idempotent for everything that worked). A prior-period
                    # catch-up records the month despite failed rows: retrying
                    # it all next month is how a stuck row became a back-bill.
                    totals["partial_run_count"] += 1
                    log.warning(
                        "monthly_invoice_generation_partial",
                        extra={
                            "academy_id": academy_id,
                            "period": run_period,
                            "failed_repair": failed_repair,
                            "failed_rows": failed_rows,
                            "created_count": created,
                        },
                    )
                else:
                    await _record_monthly_generation(db, academy_id, run_period, now, log)
                if is_catch_up:
                    totals["catch_up_run_count"] += 1
                    if created:
                        # Distinct signal: this academy's billing-day run did
                        # not complete, and this late run is what actually
                        # invoiced the month.
                        log.warning(
                            "monthly_invoices_generated_by_catch_up",
                            extra={
                                "academy_id": academy_id,
                                "period": run_period,
                                "current_period": period,
                                "run_day": now.day,
                                "created_count": created,
                            },
                        )
                for key in (
                    "created",
                    "skipped_existing",
                    "skipped_no_charge",
                    "skipped_autopay",
                    "skipped_paused",
                    "repaired_orphan_keys",
                    "repaired_partial_invoices",
                    "failed_repair",
                    "failed_rows",
                    "skipped_reviewed",
                ):
                    totals[key] += int(getattr(result, key, 0) or 0)
            if ran_any:
                totals["academy_count"] += 1
            if generate_new_enrollments is not None:
                # The prior period too, but only in the first days of the
                # month: a row created on the last evening of the month whose
                # creation-time call failed is otherwise never swept. Sweeping
                # it all month would bill old adds staff settled by hand.
                sweep_periods = (
                    (prior_period, period) if now.day <= _PRIOR_PERIOD_SWEEP_DAYS else (period,)
                )
                for sweep_period in sweep_periods:
                    if sweep_period in generated_periods:
                        continue
                    if await _sweep_new_enrollments(
                        db=db,
                        academy_id=academy_id,
                        period=sweep_period,
                        generate_new_enrollments=generate_new_enrollments,
                        totals=totals,
                        log=log,
                    ):
                        generated_periods.append(sweep_period)
            if send_invoices is not None:
                # Deliberately outside the `due` loop, and so run on every
                # run rather than only on generation runs. `_due_periods`
                # stops yielding a period the moment generation is recorded,
                # so a send pass gated on it would get exactly one attempt per
                # month: a single email-provider blip on billing day would
                # mean nobody was ever told they owe money. Re-running is safe
                # because the query only selects invoices that were never
                # delivered.
                #
                # The current period is always swept; a catch-up period is
                # swept on the tick that generates it. A catch-up period whose
                # emails fail is therefore not retried — that gap is left
                # rather than sweeping every historical period daily.
                for email_period in sorted({period, *generated_periods}):
                    await _email_generated_invoices(
                        send_invoices=send_invoices,
                        academy_id=academy_id,
                        run_period=email_period,
                        totals=totals,
                        log=log,
                    )
    if totals["academy_count"]:
        # ``created`` is a reserved LogRecord attribute (the record's own
        # timestamp) and logging raises KeyError rather than letting an
        # ``extra`` key shadow it — which made this very summary line throw
        # out of the job on every run that generated anything.
        summary = {key: value for key, value in totals.items() if key != "created"}
        summary["created_count"] = totals["created"]
        log.info("monthly_invoices_generated", extra={**summary, "period": period})
    return totals


async def _sweep_new_enrollments(
    *,
    db: AsyncIOMotorDatabase[Any],
    academy_id: str,
    period: str,
    generate_new_enrollments: Callable[[str], Awaitable[Any]],
    totals: dict[str, int],
    log: logging.Logger,
) -> bool:
    """Bill ``period``'s not-yet-invoiced new enrollments; True iff it created
    any (so the caller's send pass covers that period). Never raises.

    Only once the period's billing_day run is recorded: before that, the run
    itself bills every enrollment, new ones included.
    """
    try:
        if not await _monthly_generation_recorded(db, academy_id, period):
            return False
        result = await generate_new_enrollments(period)
    except Exception:
        totals["new_enrollment_sweep_failed"] += 1
        log.exception(
            "new_enrollment_invoice_sweep_failed academy=%s period=%s", academy_id, period
        )
        return False
    mint_send = getattr(result, "mint_send", None)
    if mint_send is not None:
        _fold_send_counts(totals, mint_send)
    if getattr(result, "mint_send_failed", False):
        totals["invoice_mint_send_failed"] += 1
    if int(getattr(result, "failed_rows", 0) or 0):
        # G4: logged per enrollment by the generator; the sweep re-runs daily.
        totals["new_enrollment_sweep_failed"] += 1
    created = int(getattr(result, "created", 0) or 0)
    totals["new_enrollment_sweep_created"] += created
    if created:
        log.info(
            "new_enrollment_invoices_generated",
            extra={"academy_id": academy_id, "period": period, "created_count": created},
        )
    return created > 0


def _fold_send_counts(totals: dict[str, int], outcome: Any) -> None:
    """Add one send pass's outcome (mint-time or sweep) to the run totals."""
    for total_key, outcome_key in (
        ("invoices_emailed", "emailed"),
        ("invoice_emails_failed", "email_failed"),
        ("invoice_emails_skipped_autopay", "skipped_autopay"),
        # Autopay parents get a pre-charge notice, not an invoice email; without
        # this the digest showed "0 emailed" for a fully notified run.
        ("invoice_autopay_notices_sent", "autopay_notified"),
    ):
        totals[total_key] += int(_outcome_count(outcome, outcome_key))


async def _email_generated_invoices(
    *,
    send_invoices: Callable[[str], Awaitable[Any]],
    academy_id: str,
    run_period: str,
    totals: dict[str, int],
    log: logging.Logger,
) -> None:
    """Email this academy's undelivered invoices and fold the counts in.

    Called inside the academy's ``tenant_scope``. Counts every failure instead
    of raising: a raised email error would abort the remaining academies in
    the run. The job wrapper turns the count into a retry.
    """
    try:
        outcome = await send_invoices(run_period)
    except Exception:
        totals["invoice_email_pass_failed"] += 1
        log.exception(
            "generated_invoice_emails_failed academy=%s period=%s",
            academy_id,
            run_period,
        )
        return
    _fold_send_counts(totals, outcome)


def _monthly_generation_retry_reason(totals: dict[str, int]) -> str | None:
    """Why an academy's monthly invoice run must be retried, else ``None``."""
    failed = {
        key: totals.get(key, 0)
        for key in (
            "generation_failed",
            "partial_run_count",
            # Not invoice_emails_failed: SendInvoice records those as delivery_failed
            # and the next run's send pass re-sends them; an hourly retry could
            # re-send an autopay notice whose save hit a version conflict.
            "invoice_email_pass_failed",
        )
        if totals.get(key, 0)
    }
    return ", ".join(f"{key}={value}" for key, value in failed.items()) or None


def _outcome_count(outcome: Any, key: str) -> int:
    """Read a count off either a mapping or an attribute-bearing result."""
    if isinstance(outcome, dict):
        value = outcome.get(key, 0)
    else:
        value = getattr(outcome, key, 0)
    return int(value or 0)


async def _due_periods(
    *,
    db: AsyncIOMotorDatabase[Any],
    academy_id: str,
    period: str,
    prior_period: str,
    get_billing_settings: Callable[[], Awaitable[Any]],
    now: datetime,
    log: logging.Logger,
) -> list[tuple[str, bool]]:
    """Periods this academy still owes, oldest first, as ``(period, is_catch_up)``.

    The run records are checked *before* the settings read so the steady-state
    tick (everything already generated) costs two cheap indexed lookups and no
    settings read at all.
    """
    due: list[tuple[str, bool]] = []
    if not await _monthly_generation_recorded(db, academy_id, prior_period):
        if await _has_monthly_generation_history(db, academy_id):
            # A prior period is always past its billing_day by definition.
            due.append((prior_period, True))
    if not await _monthly_generation_recorded(db, academy_id, period):
        billing_day = await _resolve_billing_day(get_billing_settings, academy_id, log)
        if now.day >= billing_day:
            due.append((period, now.day > billing_day))
    return due


#: Tenant lifecycle states whose scheduled work stops. A DENYLIST on purpose:
#: a missing or unknown status keeps running, so a legacy academy row never
#: silently loses its billing loops.
SCHEDULER_SKIPPED_TENANT_STATUSES = frozenset({"suspended", "cancelled"})


async def _scheduler_academy_ids(
    academies: MongoAcademyRepository,
    default_academy_id: str,
    *,
    include_suspended: bool = False,
) -> list[str]:
    """Academies a scheduled job runs for.

    Suspended and cancelled tenants are skipped unless ``include_suspended``:
    only the inbound-truth jobs (webhook drain, PaymentIntent reconcile) keep
    them, so money Stripe already moved still lands in the ledger. The
    fallback academy is added only when it has no ``academies`` row at all,
    so a suspended one is not re-added through the back door.
    """
    academy_ids: list[str] = []
    seen: set[str] = set()
    skipped: list[str] = []
    for academy_id, status in await academies.list_ids_with_status():
        if not academy_id or academy_id in seen:
            continue
        seen.add(academy_id)
        if not include_suspended and status in SCHEDULER_SKIPPED_TENANT_STATUSES:
            skipped.append(academy_id)
            continue
        academy_ids.append(academy_id)
    if skipped:
        log.info("scheduler_skipped_inactive_tenants", extra={"academy_ids": skipped})
    if default_academy_id and default_academy_id not in seen:
        academy_ids.append(default_academy_id)
    return academy_ids


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="CourtMastr API",
        version="2.0.0",
        lifespan=_lifespan,
    )
    configure_error_tracking(settings)
    configure_house_academy(settings.house_academy_id)
    configure_tracing(app)
    register_exception_handlers(app)

    # The middleware needs access to the LoadAuthClaims use case wired in the
    # lifespan. We expose it via app.state and the middleware reads it
    # lazily on the first request.
    # Added FIRST ⇒ innermost: runs after _LazyTenancyMiddleware has attached
    # request.state.auth_claims, which this per-user limiter keys on (#546).
    app.add_middleware(StripeSessionRateLimitMiddleware)
    app.add_middleware(_LazyTenancyMiddleware)
    app.add_middleware(
        InMemoryRateLimitMiddleware,
        proxy_shared_secret=settings.proxy_shared_secret,
    )
    _add_cors_middleware(app, settings)
    # One JSON line per request (method/route/status/latency). Sits just
    # inside RequestContextMiddleware so the request id is already in context.
    app.add_middleware(RequestLogMiddleware)
    # Added last ⇒ runs first (outermost): the request id exists before
    # tenancy/rate-limit run and is stamped on their 401/429 responses too.
    app.add_middleware(RequestContextMiddleware)

    @app.get("/api/v2/healthz")
    async def healthz(response: Response) -> dict[str, Any]:
        """Liveness for Fly's 30s check and any external uptime monitor.

        503 on a fault a machine restart can actually fix (issue #429) — a
        lost Mongo connection, a stopped scheduler, a dead dispatcher task.
        Job heartbeats are reported but never fail the check: restarting the
        process does not make an overdue job run, and flapping the machine
        would make it worse.
        """
        report, healthy = await build_health_report(
            db=getattr(app.state, "db", None),
            scheduler=getattr(app.state, "scheduler", None),
            dispatcher=getattr(app.state, "dispatcher", None),
            config_warnings=list(settings.email_config_warnings()),
        )
        if not healthy:
            response.status_code = 503
            log.warning("healthz_degraded", extra={"checks": report["checks"]})
        return report

    # Persona route packages.
    app.include_router(me_router, prefix="/api/v2")
    app.include_router(registration_router, prefix="/api/v2")
    app.include_router(password_reset_router, prefix="/api/v2")
    app.include_router(unsubscribe_router, prefix="/api/v2")
    app.include_router(calendar_feed_router, prefix="/api/v2")
    app.include_router(email_webhook_router, prefix="/api/v2")
    # Anonymous, host-resolved, rate limited (interfaces/public/__init__.py).
    app.include_router(public_router, prefix="/api/v2")
    if settings.enable_platform_routes:
        app.include_router(platform_router, prefix="/api/v2")
    app.include_router(coach_router, prefix="/api/v2")
    app.include_router(parent_router, prefix="/api/v2")
    app.include_router(admin_router, prefix="/api/v2")
    if settings.enable_student_login:
        # Not registered at all when the flag is off — true 404 (no route
        # match), matching the enable_platform_routes pattern above, rather
        # than a route that exists but always errors.
        app.include_router(student_router, prefix="/api/v2")
    if settings.enable_owner_role:
        app.include_router(owner_router, prefix="/api/v2")

    return app


def _scheduler_fallback_academy_id(settings: Settings) -> str:
    """The academy a scheduler loop runs even when ``academies`` lists none.

    single_academy: the configured primary, so BLNO's jobs run exactly as
    before. multi_academy: none; ``default_academy_id`` is a placeholder, not
    a tenant, and looping it ran every job for a phantom academy (row 24).
    """
    if settings.tenancy_mode == "single_academy":
        return _runtime_academy_id(settings)
    return ""


def _runtime_academy_id(settings: Settings) -> str:
    """Return the explicit single-tenant academy used for non-SaaS launch paths."""
    if settings.tenancy_mode == "single_academy":
        if not settings.primary_academy_id:
            raise RuntimeError("PRIMARY_ACADEMY_ID is required in single_academy mode")
        return settings.primary_academy_id
    return settings.default_academy_id


def _build_stripe(settings: Settings) -> StripeGateway:
    if not settings.stripe_api_key or not settings.stripe_webhook_secret:
        if settings.env != "prod":
            from backend.v2.contexts.billing.infrastructure.fake_stripe_gateway import (
                FakeStripeGateway,
            )

            return FakeStripeGateway()
        raise RuntimeError(
            "STRIPE_API_KEY and STRIPE_WEBHOOK_SECRET must be set. "
            "Use Stripe test-mode keys (sk_test_...) for local/staging and live keys for prod."
        )
    from backend.v2.contexts.billing.infrastructure.stripe_gateway import RealStripeGateway

    return RealStripeGateway(
        api_key=settings.stripe_api_key,
        webhook_secret=settings.stripe_webhook_secret,
        connect_webhook_secret=settings.stripe_connect_webhook_secret,
        connect_client_id=settings.stripe_connect_client_id,
    )


def _add_cors_middleware(app: FastAPI, settings: Settings) -> None:
    origins = settings.cors_allowed_origins()
    if not origins:
        return
    if "*" in origins:
        raise RuntimeError("Wildcard CORS origins are not allowed")
    # SECURITY (issue #519): the internal tenant header is deliberately NOT
    # CORS-whitelisted — it is for internal jobs and platform tooling only,
    # never for browsers.
    allow_headers = ["Authorization", "Content-Type", "Idempotency-Key", "Stripe-Signature"]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=allow_headers,
    )


class _LazyTenancyMiddleware(TenancyMiddleware):
    """Resolves load_auth_claims + tenant resolver from app.state lazily.

    Necessary because middleware is constructed during ``create_app`` (before
    the lifespan sets ``app.state.load_auth_claims`` and friends). On the
    first request we capture references off ``request.app.state`` and bind
    the resolver callable in either SaaS mode (TenantResolver), launch
    single-academy mode (PRIMARY_ACADEMY_ID), or legacy compatibility mode.
    """

    async def dispatch(self, request, call_next):
        if self._load_claims is None:
            use_case = getattr(request.app.state, "load_auth_claims", None)
            if use_case is not None:
                # Re-bind to the use case's `.execute` method so the
                # middleware can call it as load_claims(token,
                # resolved_academy_id=...).
                self._load_claims = use_case.execute
        if self._resolve_tenant is None:
            self._resolve_tenant = _build_request_tenant_resolver(request.app)
        if self._check_tenant_servable is None:
            self._check_tenant_servable = _build_tenant_servability_checker(request.app)
        if self._load_tenant_origins is None:
            self._load_tenant_origins = _build_tenant_origins_loader(request.app)
        return await super().dispatch(request, call_next)


def _build_request_tenant_resolver(app: FastAPI):
    """Build the per-request tenant resolution callable for the middleware.

    In SaaS mode (``saas_mode=True``) we delegate to ``TenantResolver``
    which inspects subdomain, custom domain, or internal header — and never
    falls back to a default tenant.

    In non-SaaS single-academy launch mode, resolve to PRIMARY_ACADEMY_ID. In
    legacy non-SaaS compatibility mode, resolve to the configured default
    academy so existing local/single-tenant flows keep working.
    """

    saas_mode = getattr(app.state, "saas_mode", False)
    tenancy_mode = getattr(app.state, "tenancy_mode", "multi_academy")
    primary_academy_id = getattr(app.state, "primary_academy_id", None)
    default_academy_id = getattr(app.state, "default_academy_id", None)
    resolver = getattr(app.state, "tenant_resolver", None)
    proxy_secret = getattr(app.state, "proxy_shared_secret", None)

    def _request_host(request: Request) -> str:
        # The BFF proxy forwards the tenant's host in x-forwarded-host. With a
        # proxy secret configured (required for production SaaS mode), only a
        # request that presents it may choose the host that way; anyone
        # calling the API directly is resolved by its real Host header, so a
        # forged x-forwarded-host cannot pick another academy.
        forwarded = request.headers.get("x-forwarded-host")
        if forwarded and proxy_secret:
            presented = request.headers.get(PROXY_AUTH_HEADER)
            if presented is None or not hmac.compare_digest(presented, proxy_secret):
                forwarded = None
        return str(forwarded or request.headers.get("host", ""))

    async def _resolve(request):
        if saas_mode and resolver is not None:
            host = _request_host(request)
            headers = dict(request.headers)
            try:
                result = await resolver.resolve(host=host, headers=headers)
                return result.academy_id
            except TenantResolutionError:
                return None
        if tenancy_mode == "single_academy":
            return primary_academy_id
        return default_academy_id

    return _resolve


def _build_tenant_origins_loader(app: FastAPI) -> LoadTenantOriginsCallable:
    """Build the per-request tenant-origins loader used by the middleware.

    Returns ``()`` outside SaaS mode (or before the lifespan has run), which
    leaves the redirect allowlist exactly as it was: static origins only.
    """

    resolver: TenantOriginsResolver | None = getattr(app.state, "tenant_origins_resolver", None)

    async def _load(academy_id: str) -> tuple[str, ...]:
        if resolver is None:
            return ()
        return await resolver.for_academy(academy_id)

    return _load


def _build_tenant_servability_checker(app: FastAPI):
    """Build the tenant status gate used before tenant-scoped route handlers."""

    saas_mode = getattr(app.state, "saas_mode", False)
    lifecycle = getattr(app.state, "tenant_lifecycle", None)
    # Issue #527: tenant health was a Mongo read per request. Cache it briefly;
    # a suspension takes effect within the TTL, which is acceptable because
    # per-request auth (user active + membership status) still gates access.
    health_cache: TTLCache[tuple[bool, str | None]] = TTLCache(ttl_seconds=30.0)

    async def _check(academy_id: str) -> tuple[bool, str | None]:
        if not saas_mode or lifecycle is None:
            return True, None
        cached = health_cache.get(academy_id)
        if cached is not None:
            return cached
        health = await lifecycle.get_tenant_health(academy_id)
        result = (health.servable, health.reason)
        health_cache.set(academy_id, result)
        return result

    return _check


# ---------------------------------------------------------------------------
# Legacy single-tenant adapters (temporary)
#
# These exist so the v2 app keeps working in non-SaaS deployments and in
# Wave 2 SaaS deployments where Agent A's Mongo membership repo has not
# merged yet. They MUST NOT be used in production SaaS once the real
# repositories are wired — main.py should swap them out then.
# ---------------------------------------------------------------------------


class _LegacyUserMembershipAdapter:
    """Synthesize an ``AcademyMembership`` from the legacy User record.

    Reads ``user.academy_id`` and ``user.roles`` from the User repository
    and returns an active membership for that single academy. This keeps
    the pre-SaaS auth flow working until the real Mongo membership repo
    (Agent A, Wave 2) lands.
    """

    def __init__(self, users, default_academy_id: str) -> None:
        self._users = users
        self._default_academy_id = default_academy_id

    async def get_for_user_in_academy(
        self, *, user_id: str, academy_id: str, aliases: Sequence[str] | None = None
    ) -> AcademyMembership | None:
        # `aliases` is accepted for port compatibility. This adapter resolves
        # the User by id (which already matches user_id/auth_uid/_id) and
        # synthesizes the membership from that row, so there is no separate
        # membership key to alias-match.
        user: User | None = await self._users.get_by_id(user_id)
        if user is None:
            return None
        # Legacy single-tenant: the user's recorded academy must match the
        # resolved tenant. We never fabricate cross-academy access here.
        user_academy = user.academy_id or self._default_academy_id
        if user_academy != academy_id:
            return None
        if not user.is_active:
            return None
        return AcademyMembership(
            membership_id=f"legacy-{user.user_id}-{academy_id}",
            academy_id=academy_id,
            user_id=user.user_id,
            roles=user.roles,
            status="active",
        )

    async def list_memberships_for_user(self, user_id: str) -> list[AcademyMembership]:
        """Synthesize a single-item membership list from the legacy User record."""
        membership = await self.get_for_user_in_academy(
            user_id=user_id, academy_id=self._default_academy_id
        )
        return [membership] if membership is not None else []


class _NullPlatformRoleRepository:
    """Placeholder until the Mongo platform_roles repository lands."""

    async def list_active_for_user(self, user_id: str) -> list[PlatformRole]:
        return []


class _MongoPlatformRoleAdapter:
    """Adapts MongoMembershipRepository to the PlatformRoleRepository port.

    The port uses list_active_for_user(); the repo uses list_active_platform_roles().
    """

    def __init__(self, repo: MongoMembershipRepository) -> None:
        self._repo = repo

    async def list_active_for_user(self, user_id: str) -> list[PlatformRole]:
        return await self._repo.list_active_platform_roles(user_id)


class _AcademyLookupAdapter:
    """Adapt ``MongoAcademyRepository`` to ``AcademyLookupPort``.

    Tenant routing can be stored directly on the academy row or in the
    ``academy_domains`` mapping written by platform bootstrap.
    """

    def __init__(self, academies: MongoAcademyRepository) -> None:
        self._collection = academies.collection
        self._domains = academies.collection.database["academy_domains"]

    async def find_by_slug(self, slug: str) -> str | None:
        doc = await self._collection.find_one({"slug": slug})
        return doc.get("academy_id") if doc else None

    async def find_by_domain(self, domain: str) -> str | None:
        doc = await self._collection.find_one(
            {"$or": [{"custom_domain": domain}, {"primary_domain": domain}]}
        )
        if doc:
            return doc.get("academy_id")
        doc = await self._domains.find_one({"domain": domain, "status": "verified"})
        return doc.get("academy_id") if doc else None

    async def exists(self, academy_id: str) -> bool:
        doc = await self._collection.find_one({"academy_id": academy_id})
        return doc is not None


class _AcademyOriginLookupAdapter:
    """Adapt ``MongoAcademyRepository`` to ``AcademyOriginLookupPort``.

    Deliberately STRICTER than ``_AcademyLookupAdapter.find_by_domain``, which
    also matches an unverified ``custom_domain`` field on the academy row. Only
    ``academy_domains`` rows with ``status == "verified"`` are returned here: a
    domain nobody has proven ownership of must never be allowlisted as a Stripe
    redirect target. ``primary_domain`` is included only when it *also* appears
    as a verified row (tenant creation writes it there).
    """

    def __init__(self, academies: MongoAcademyRepository) -> None:
        self._collection = academies.collection
        self._domains = academies.collection.database["academy_domains"]

    async def routing_identity(self, academy_id: str) -> tuple[str | None, tuple[str, ...]]:
        doc = await self._collection.find_one({"academy_id": academy_id}, {"slug": 1, "_id": 0})
        slug = (doc or {}).get("slug")
        cursor = self._domains.find(
            {"academy_id": academy_id, "status": "verified"}, {"domain": 1, "_id": 0}
        )
        domains = [row["domain"] async for row in cursor if row.get("domain")]
        return slug, tuple(domains)


app = create_app()
