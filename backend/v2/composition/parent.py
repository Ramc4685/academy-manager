"""Compose the Parent BFF use cases."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Protocol, TypeVar
from zoneinfo import ZoneInfo

from motor.motor_asyncio import AsyncIOMotorDatabase
from pymongo.errors import OperationFailure

from backend.v2.composition.absence_notifications import compose_absence_notifier
from backend.v2.composition.academy_inbox import compose_send_academy_message
from backend.v2.composition.ai_video_consent import compose_parent_ai_video_consent
from backend.v2.composition.calendar_feed import compose_calendar_feed
from backend.v2.composition.families import compose_system_family_autopay_pause
from backend.v2.composition.level_up_lifecycle import compose_expire_level_up_recommendations
from backend.v2.composition.lifecycle_billing import (
    build_autopay_status_gateway,
    compose_enrollment_billing_sync,
)
from backend.v2.composition.occurrence_cancellation import StudentPresenceAdapter
from backend.v2.composition.parent_money_summary import ParentMoney, compose_parent_money
from backend.v2.composition.parent_registrations import (
    compose_list_parent_registrations,
)
from backend.v2.composition.pathway import (
    CurriculumComposition,
    StudentProgressComposition,
    compose_curriculum,
    compose_student_progress,
)
from backend.v2.composition.platform_plan_checkout import compose_platform_plan_sync
from backend.v2.composition.registration_decision_email import (
    compose_registration_decision_notifier,
)
from backend.v2.composition.roster_notifications import compose_roster_notifier
from backend.v2.composition.waitlist_offers import (
    compose_confirm_waitlist_offer,
    compose_decline_waitlist_offer,
    compose_list_parent_waitlist,
)
from backend.v2.composition.waiver_receipt_email import compose_waiver_receipt_notifier
from backend.v2.contexts.billing.application.charge_route import resolve_charge_route
from backend.v2.contexts.billing.application.parent_money import invoice_is_due
from backend.v2.contexts.billing.application.ports import (
    ConnectedAccountDirectory,
    StripeCheckoutSessionNotExpirable,
    StripeGateway,
)
from backend.v2.contexts.billing.application.use_cases.add_invoice_line import (
    AddInvoiceLine,
    AddInvoiceLineCommand,
)
from backend.v2.contexts.billing.application.use_cases.application_fee import (
    application_fee_kwargs,
    idempotency_key_with_fee,
)
from backend.v2.contexts.billing.application.use_cases.enroll_child_in_session_type import (
    CancelBillingEnrollment,
    EnrollChildInSessionType,
)
from backend.v2.contexts.billing.application.use_cases.handle_webhook_event import (
    HandleWebhookEvent,
)
from backend.v2.contexts.billing.application.use_cases.issue_refund import IssueRefund
from backend.v2.contexts.billing.application.use_cases.parent_billing import (
    AutopayConsentCaptureContext,
    CreateCustomerPortalSession,
    CreateCustomerPortalSessionCommand,
    GetCheckoutStatus,
    StartSubscriptionCheckout,
    StartSubscriptionCheckoutCommand,
    _success_url_with_checkout_session_placeholder,
)
from backend.v2.contexts.billing.application.use_cases.parent_invoices import (
    GetParentInvoice,
    ListParentInvoices,
    parent_owns_invoice,
)
from backend.v2.contexts.billing.application.use_cases.quote_enrollment import (
    QuoteEnrollment,
    QuoteEnrollmentCommand,
)
from backend.v2.contexts.billing.application.use_cases.record_checkout_mint_failure import (
    CHECKOUT_FAILURE_ACCOUNT_NOT_READY,
    CHECKOUT_FAILURE_STRIPE_ERROR,
    record_checkout_mint_failure,
)
from backend.v2.contexts.billing.application.use_cases.send_invoice import SendInvoice
from backend.v2.contexts.billing.application.use_cases.start_checkout import (
    StartCheckout,
    StartCheckoutCommand,
    StartCheckoutResult,
)
from backend.v2.contexts.billing.domain.checkout_hold import place_checkout_hold
from backend.v2.contexts.billing.domain.connected_account import ConnectedAccount
from backend.v2.contexts.billing.domain.errors import (
    AutopayClassUnpriced,
    InvoicePayLinkUnavailable,
    QuoteExpired,
)
from backend.v2.contexts.billing.domain.plan_price_change import next_period
from backend.v2.contexts.billing.infrastructure.mongo_autopay_consent_repo import (
    MongoAutopayConsentRepository,
)
from backend.v2.contexts.billing.infrastructure.mongo_billing_audit_log import (
    MongoBillingAuditLogRepository,
)
from backend.v2.contexts.billing.infrastructure.mongo_billing_counter_repo import (
    MongoBillingCounterRepository,
)
from backend.v2.contexts.billing.infrastructure.mongo_billing_ledger_repo import (
    MongoBillingLedgerRepository,
)
from backend.v2.contexts.billing.infrastructure.mongo_billing_settings_repo import (
    MongoBillingSettingsRepository,
)
from backend.v2.contexts.billing.infrastructure.mongo_connected_account_directory import (
    MongoConnectedAccountDirectory,
)
from backend.v2.contexts.billing.infrastructure.mongo_connected_account_repo import (
    MongoConnectedAccountRepository,
)
from backend.v2.contexts.billing.infrastructure.mongo_credit_ledger_repo import (
    MongoCreditLedgerRepository,
)
from backend.v2.contexts.billing.infrastructure.mongo_parent_billing_customer_repo import (
    MongoParentBillingCustomerRepository,
    academy_card_route,
    stored_stripe_account,
)
from backend.v2.contexts.billing.infrastructure.mongo_payment_dispute_repo import (
    MongoPaymentDisputeRepository,
)
from backend.v2.contexts.billing.infrastructure.mongo_payment_intent_directory import (
    MongoPaymentIntentDirectory,
)
from backend.v2.contexts.billing.infrastructure.mongo_payment_repo import (
    MongoPaymentRepository,
)
from backend.v2.contexts.billing.infrastructure.mongo_plan_price_changes import (
    MongoClassFeeResolver,
    class_fee_cents_for_period,
)
from backend.v2.contexts.billing.infrastructure.mongo_session_type_repo import (
    MongoSessionTypeRepository,
)
from backend.v2.contexts.billing.infrastructure.mongo_stripe_dedup import (
    MongoStripeEventDedup,
)
from backend.v2.contexts.billing.infrastructure.mongo_stripe_invoice_processing_repo import (
    MongoStripeInvoiceProcessingRepository,
)
from backend.v2.contexts.billing.infrastructure.mongo_student_billing_enrollment_repo import (
    MongoStudentBillingEnrollmentRepository,
)
from backend.v2.contexts.billing.infrastructure.mongo_subscription_repo import (
    MongoSubscriptionRepository,
)
from backend.v2.contexts.billing.infrastructure.mongo_unretired_checkout_repo import (
    MongoUnretiredCheckoutSessionRepository,
)
from backend.v2.contexts.coaching.infrastructure.mongo_attendance_repo import (
    MongoAttendanceRepository,
)
from backend.v2.contexts.enrollment.application.use_cases.absence_notices import (
    ListParentAbsences,
    SubmitAbsenceNotice,
    WithdrawAbsenceNotice,
)
from backend.v2.contexts.enrollment.application.use_cases.admin_directory import (
    UpdateAdminStudentCommand,
)
from backend.v2.contexts.enrollment.application.use_cases.admin_writes import (
    ResumeEnrollment,
)
from backend.v2.contexts.enrollment.application.use_cases.assigned_occurrences import (
    ResolveAssignedOccurrences,
)
from backend.v2.contexts.enrollment.application.use_cases.confirm_enrollment import (
    ConfirmEnrollment,
)
from backend.v2.contexts.enrollment.application.use_cases.get_child_schedule import (
    GetChildSchedule,
)
from backend.v2.contexts.enrollment.application.use_cases.list_parent_available_sessions import (
    ListParentAvailableSessions,
)
from backend.v2.contexts.enrollment.application.use_cases.makeup_requests import (
    DescribeAbsenceMakeups,
    ListEligibleMakeupTargets,
    ListMakeupCandidates,
    ListParentMakeups,
    SubmitMakeupRequest,
)
from backend.v2.contexts.enrollment.application.use_cases.pause_requests import (
    ListParentPauseRequests,
    RequestEnrollmentPause,
)
from backend.v2.contexts.enrollment.application.use_cases.promote_from_waitlist import (
    PromoteFromWaitlist,
)
from backend.v2.contexts.enrollment.application.use_cases.self_cancel import (
    PreviewSelfCancel,
    SelfCancelBillingPort,
    SelfCancelEnrollment,
)
from backend.v2.contexts.enrollment.application.use_cases.trial_requests import (
    ListParentTrialRequests,
    SubmitTrialRequest,
)
from backend.v2.contexts.enrollment.application.use_cases.waitlist_offers import (
    ConfirmWaitlistOffer,
    DeclineWaitlistOffer,
)
from backend.v2.contexts.enrollment.domain.errors import SessionNotFound
from backend.v2.contexts.enrollment.domain.lifecycle import (
    LifecycleEnrollment,
    PersonLifecycleState,
    derive_lifecycle,
)
from backend.v2.contexts.enrollment.domain.models import (
    DROPPED_SPELLINGS,
    TERMINAL,
    canonical_status,
)
from backend.v2.contexts.enrollment.infrastructure.mongo_absence_notice_repo import (
    MongoAbsenceNoticeRepository,
)
from backend.v2.contexts.enrollment.infrastructure.mongo_billing_deferral_repo import (
    MongoBillingDeferralRepository,
)
from backend.v2.contexts.enrollment.infrastructure.mongo_enrollment_event_repo import (
    MongoEnrollmentEventRepository,
)
from backend.v2.contexts.enrollment.infrastructure.mongo_enrollment_repo import (
    MongoEnrollmentRepository,
)
from backend.v2.contexts.enrollment.infrastructure.mongo_enrollment_writer import (
    MongoEnrollmentWriter,
)
from backend.v2.contexts.enrollment.infrastructure.mongo_makeup_request_repo import (
    MongoMakeupRequestRepository,
)
from backend.v2.contexts.enrollment.infrastructure.mongo_occurrence_repo import (
    MongoSessionOccurrenceRepository,
)
from backend.v2.contexts.enrollment.infrastructure.mongo_occurrence_roster_repo import (
    MongoOccurrenceRosterRepository,
)
from backend.v2.contexts.enrollment.infrastructure.mongo_pause_request_repo import (
    MongoPauseRequestRepository,
)
from backend.v2.contexts.enrollment.infrastructure.mongo_scheduled_action_repo import (
    MongoScheduledEnrollmentActionRepository,
)
from backend.v2.contexts.enrollment.infrastructure.mongo_self_service_policy_repo import (
    MongoSelfServicePolicyRepository,
)
from backend.v2.contexts.enrollment.infrastructure.mongo_session_repo import (
    MongoSessionRepository,
)
from backend.v2.contexts.enrollment.infrastructure.mongo_session_writer import (
    MongoSessionWriter,
)
from backend.v2.contexts.enrollment.infrastructure.mongo_student_repo import (
    MongoStudentRepository,
)
from backend.v2.contexts.enrollment.infrastructure.mongo_student_writer import (
    MongoStudentWriter,
)
from backend.v2.contexts.enrollment.infrastructure.mongo_trial_request_repo import (
    MongoTrialRequestRepository,
)
from backend.v2.contexts.enrollment.infrastructure.mongo_waitlist_repo import (
    MongoWaitlistRepository,
)
from backend.v2.contexts.identity.application.use_cases.admin_directory import (
    UpdateAdminUserCommand,
)
from backend.v2.contexts.identity.domain.public_page import PUBLIC_PAGE_FIELD, PublicPageSettings
from backend.v2.contexts.identity.infrastructure.mongo_audit_trail import MongoAuditTrail
from backend.v2.contexts.identity.infrastructure.mongo_user_repo import MongoUserRepository
from backend.v2.contexts.onboarding.application.use_cases.manage_application import (
    GetApplicationStatus,
    PatchApplication,
    StartApplication,
    TransitionApplication,
)
from backend.v2.contexts.onboarding.application.use_cases.parent_student_waivers import (
    AcceptParentWaiver,
    GetParentSignedWaiver,
    GetParentWaiverRequirement,
)
from backend.v2.contexts.onboarding.domain.errors import (
    ApplicationNotEditable,
    IncompleteApplication,
    MissingSelectedSession,
)
from backend.v2.contexts.onboarding.domain.models import ParentProfile, Waiver
from backend.v2.contexts.onboarding.infrastructure.mongo_application_repo import (
    MongoApplicationRepository,
)
from backend.v2.contexts.onboarding.infrastructure.mongo_parent_waiver_repo import (
    MongoParentWaiverRepository,
)
from backend.v2.contexts.onboarding.infrastructure.mongo_registration_waiver_repo import (
    MongoRegistrationWaiverRepository,
)
from backend.v2.shared.comms import CommsService, Message, MongoMessageRepository
from backend.v2.shared.config import get_settings
from backend.v2.shared.events import Outbox
from backend.v2.shared.idempotency import IdempotencyStore
from backend.v2.shared.ids import new_ulid
from backend.v2.shared.profile.completeness import (
    MEDICAL_NONE_SENTINEL,
    ChildFacts,
    ParentFacts,
    evaluate,
)
from backend.v2.shared.security.redirect import InvalidRedirectUrl, validate_redirect_url
from backend.v2.shared.tenancy import (
    TenantContextUnset,
    current_academy_id,
    current_tenant_origins,
    tenant_scope,
)
from backend.v2.shared.time.academy_timezone import (
    academy_timezone_lookup,
    resolve_session_timezone,
)

from .event_handlers import HandlerDeps, install_handlers

T = TypeVar("T")
log = logging.getLogger(__name__)


def _as_datetime(value: object) -> datetime | None:
    """Mongo hands back naive legacy datetimes and aware new ones alike."""
    return value if isinstance(value, datetime) else None


def _as_date(value: object) -> date | None:
    """``hold_return_on`` / ``resume_on`` are stored as ISO calendar strings."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return date.fromisoformat(value.strip()[:10])
        except ValueError:
            return None
    return None


@dataclass
class ParentComposition:
    start_application: StartApplication
    patch_application: PatchApplication
    get_application_status: GetApplicationStatus
    transition_application: TransitionApplication
    start_checkout: StartCheckout
    quote_enrollment: object
    start_checkout_for_application: object
    start_autopay_for_enrollment: object
    open_billing_portal: object
    get_checkout_status: object
    handle_webhook_event: HandleWebhookEvent
    list_available_sessions: ListParentAvailableSessions
    # Issue #697: the composition root wires SeatBroker onto this instance
    # from main.py (set_seat_broker), same pattern as the four use cases on
    # app.state.admin — this is the FIFTH un-brokered construction, reached
    # via install_handlers()/event_handlers.on_enrollment_cancelled, not via
    # a route. It must be exposed here so main.py can reach it after
    # compose_enrollment_holds runs.
    promote_from_waitlist: PromoteFromWaitlist
    #: Issue #782: the ``ResumeEnrollment`` instance the promotion above routes
    #: a paused head-of-queue student through. Exposed for the same reason
    #: ``promote_from_waitlist`` is — it reserves a seat, so main.py must hand
    #: it the SeatBroker once ``compose_enrollment_holds`` has run, or a class
    #: full only of holds refuses the resume instead of reclaiming one.
    promote_resume_enrollment: ResumeEnrollment
    # Issue #704: ConfirmEnrollment (Billing.PaymentSucceeded -> new checkout
    # enrollment) is a sixth un-brokered seat-reservation site, same reason
    # as promote_from_waitlist above — exposed so main.py can wire the
    # broker after compose_enrollment_holds runs.
    confirm_enrollment: ConfirmEnrollment
    list_payments_for_parent: object  # callable
    list_credits_for_parent: object
    list_children_for_parent: object
    list_enrollments_for_parent: object
    request_enrollment_pause: RequestEnrollmentPause
    list_parent_pause_requests: ListParentPauseRequests
    submit_absence_notice: SubmitAbsenceNotice
    list_parent_absences: ListParentAbsences
    withdraw_absence_notice: WithdrawAbsenceNotice
    submit_makeup_request: SubmitMakeupRequest
    list_parent_makeups: ListParentMakeups
    list_eligible_makeup_targets: ListEligibleMakeupTargets
    submit_trial_request: SubmitTrialRequest
    list_parent_trial_requests: ListParentTrialRequests
    preview_self_cancel: PreviewSelfCancel
    self_cancel_enrollment: SelfCancelEnrollment
    list_attendance_for_parent: object
    list_progress_for_parent: object
    list_invoices_for_parent: object
    get_invoice_for_parent: object
    start_invoice_payment_for_parent: object
    start_balance_payment_for_parent: object
    get_child_schedule: object
    get_parent_home: object  # callable
    # #828: claiming a held seat inside the three-day offer window.
    confirm_waitlist_offer: ConfirmWaitlistOffer
    # X2: the family's own offers (the email's landing page) and "no thanks".
    decline_waitlist_offer: DeclineWaitlistOffer
    list_parent_waitlist: object  # callable(parent_id)
    list_parent_registrations: object  # callable(parent_id), S02
    parent_money: ParentMoney  # S57: money summary + invoice/payment labels
    enroll_child: object
    cancel_billing_enrollment: object
    get_parent_waiver_requirement: GetParentWaiverRequirement
    accept_parent_waiver: AcceptParentWaiver
    get_parent_signed_waiver: GetParentSignedWaiver
    get_academy_info: object  # callable accepting academy_id
    get_registration_waiver: object  # callable -> Waiver | None
    student_progress: StudentProgressComposition
    curriculum: CurriculumComposition
    # Self-service profile (issue #380)
    get_parent_profile: object  # callable
    update_parent_profile: object  # callable
    confirm_parent_email: object  # callable
    update_parent_child: object  # callable
    # Messages inbox (UIM13). Defaulted, so these must stay last: a dataclass
    # cannot place a non-default field after a defaulted one.
    list_messages: object = None  # Callable[[str], Awaitable[list[Message]]]
    mark_message_read: object = None  # Callable[[str, str], Awaitable[None]]
    send_academy_message: object = None  # CommsService.send_to_academy (D-18)
    #: callable(parent_id) -> bool: the Stripe portal can open for this parent.
    billing_portal_available: object = None
    # Waivers to sign for a chosen class + whether any is program-scoped
    # (Settings Phase 6): callable(session_id | None) -> (list[Waiver], bool).
    get_registration_waivers: object = None
    # #1038: approved make-up / trial target ids -> class facts + academy
    # timezone, for the parent Requests screen.
    resolve_assigned_classes: object = None
    # Per-child AI/video opt-in and revoke (Phase 3 E1).
    ai_video_consent: object = None
    # Phone-calendar subscription (composition/calendar_feed.py); None when
    # the sign-in repos were not passed in.
    calendar_feed: object = None
    # #1037/#1041: parent makeup picker candidates (server-eligible missed classes).
    list_makeup_candidates: ListMakeupCandidates | None = None
    # Makeup state of each reported absence (Reported / eligible / booked ...).
    describe_absence_makeups: DescribeAbsenceMakeups | None = None
    # S21: the sign-up wizard's parent step fills a blank name/phone on the
    # account; callable(parent_id, display_name, phone) -> None.
    fill_parent_profile_blanks: object = None


class _MongoTransactionRunner:
    def __init__(self, db: AsyncIOMotorDatabase[Any]) -> None:
        self._db = db

    async def run(self, work: Callable[[Any | None], Awaitable[T]]) -> T:
        try:
            session_context = await self._db.client.start_session()
        except (AttributeError, NotImplementedError):
            return await work(None)
        except OperationFailure as exc:
            if self._is_transaction_unavailable(exc):
                return await work(None)
            raise

        async with session_context as session:
            try:
                transaction_context = session.start_transaction()
            except (AttributeError, NotImplementedError):
                return await work(None)
            except OperationFailure as exc:
                if self._is_transaction_unavailable(exc):
                    return await work(None)
                raise
            try:
                async with transaction_context:
                    return await work(session)
            except OperationFailure as exc:
                if self._is_transaction_unavailable(exc):
                    # The transaction context manager already aborted the
                    # transaction on exception exit; work(None) must be safe
                    # to re-invoke since the standalone-Mongo failure occurs
                    # on the FIRST operation inside work, before any writes.
                    return await work(None)
                raise

    @staticmethod
    def _is_transaction_unavailable(exc: OperationFailure) -> bool:
        message = str(exc).lower()
        return ("transaction" in message or "session" in message) and (
            "not supported" in message
            or "replica set" in message
            or "mongos" in message
            or "transaction numbers are only allowed" in message
        )


class _StripeCheckoutAttemptRetirement:
    """Kills a checkout attempt an application no longer owns.

    Onboarding declares the need (``SupersededCheckoutRetirement``); the wiring
    lives here because expiring a Stripe Checkout Session and parking its
    pending Payment are both Billing concerns. Without this, a superseded
    session stays payable and one enrollment has two ways to be charged.

    Failures are deliberately swallowed: Stripe REJECTS expiring a session that
    is already complete or expired, which is exactly the "parent paid on the
    old tab" race. Raising there would unpick the resume/re-stamp we just
    committed and leave the application in a worse state than the one this
    call exists to prevent.
    """

    def __init__(
        self,
        *,
        stripe: StripeGateway,
        payments: Any,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        unretired: Any = None,
        stripe_account: Callable[[], Awaitable[str | None]] | None = None,
    ) -> None:
        self._stripe = stripe
        self._payments = payments
        self._now = clock
        # The Stripe account the academy's checkouts run on (None = platform).
        # A direct-charge session lives on the connected account and can only
        # be expired there. Unset -> the platform, as before.
        self._stripe_account = stripe_account
        # Worklist for sessions that stayed payable because Stripe could not be
        # reached. Optional so the older two-argument construction in tests
        # keeps working; when it is None the failure is still logged loudly.
        self._unretired = unretired

    async def retire_checkout_attempt(
        self, *, checkout_session_id: str | None, payment_id: str | None
    ) -> None:
        if checkout_session_id:
            await self._expire_session(checkout_session_id, payment_id)
        if not payment_id:
            return
        payment = await self._payments.get(payment_id)
        if payment is None or payment.status != "pending":
            # Already succeeded / failed / expired. Leave it exactly as it is —
            # parking a succeeded payment here would erase a real charge.
            return
        # Reuses the status the `checkout.session.expired` webhook writes, so
        # that webhook's own `status == "pending"` guard makes it a no-op when
        # the superseded session's expiry event lands later.
        await self._payments.save(
            payment.model_copy(update={"status": "expired", "updated_at": self._now()})
        )

    async def _expire_session(self, checkout_session_id: str, payment_id: str | None) -> None:
        # Resolved OUTSIDE the try on purpose: a gateway that does not
        # implement the port is a wiring bug and must blow up, not be filed
        # away as another benign "already paid" expiry failure.
        expire = self._stripe.expire_checkout_session
        try:
            account = await self._stripe_account() if self._stripe_account else None
            await expire(checkout_session_id, **({"stripe_account": account} if account else {}))
        except StripeCheckoutSessionNotExpirable as exc:
            # The ONLY benign failure: Stripe will not expire a session that is
            # already complete or expired, which is precisely the race this call
            # has to survive (the parent paid on the old tab). Nothing is left
            # payable, so INFO is honest here.
            log.info(
                "checkout retirement: session %s is already terminal at Stripe err=%s",
                checkout_session_id,
                exc,
            )
        except Exception as exc:
            # Everything else — connection dropped, timeout, 5xx, rate limit,
            # or an error type we do not recognise — leaves the session OPEN and
            # PAYABLE. Before #549 this shared the INFO log above and vanished.
            # It must not unpick the state the caller just committed, so it is
            # still swallowed, but it is recorded where a reconciliation pass
            # can find it and logged at a level that can page someone.
            log.warning(
                "checkout retirement: session %s could NOT be expired and may still be "
                "payable (payment %s) err=%s",
                checkout_session_id,
                payment_id,
                exc,
            )
            await self._record_unretired(checkout_session_id, payment_id, exc)
            return
        await self._clear_unretired(checkout_session_id)

    async def _record_unretired(
        self, checkout_session_id: str, payment_id: str | None, exc: Exception
    ) -> None:
        if self._unretired is None:
            return
        try:
            await self._unretired.record(
                checkout_session_id=checkout_session_id,
                payment_id=payment_id,
                reason=type(exc).__name__,
                error=str(exc),
                occurred_at=self._now(),
            )
        except Exception:
            # The worklist write is the last line of defence; if it fails there
            # is nothing further to fall back on, but it must not take down the
            # caller's already-committed state.
            log.exception(
                "checkout retirement: failed to record un-retired session %s",
                checkout_session_id,
            )

    async def _clear_unretired(self, checkout_session_id: str) -> None:
        if self._unretired is None:
            return
        try:
            await self._unretired.clear(checkout_session_id)
        except Exception:
            log.exception(
                "checkout retirement: failed to clear un-retired session %s",
                checkout_session_id,
            )


# Statuses a parent may start (or re-start) checkout from. DRAFT is the normal
# case, including after a cancel — the wizard's start call RESUMES an abandoned
# attempt back to DRAFT rather than minting a second application. CHECKOUT_PENDING
# survives here for the concurrent/retried POST: two tabs, or a client retry, on
# the SAME application. That path does not move the status, it re-points the
# application at the newer payment and retires the one it replaced. Every other
# status either has no legal outbound CHECKOUT_PENDING transition (see
# _TRANSITIONS in the onboarding manage_application use case) or is past payment.
_CHECKOUT_STARTABLE_STATUSES = frozenset({"DRAFT", "CHECKOUT_PENDING"})


def compose_parent_webhook_handler(
    db: AsyncIOMotorDatabase[Any],
    outbox: Outbox,
    stripe: StripeGateway,
    *,
    academy_id: str | None = None,
) -> HandleWebhookEvent:
    settings = get_settings()
    academy_id = _require_academy_id(academy_id)

    credits_repo = MongoCreditLedgerRepository(db)
    billing_ledger_repo = MongoBillingLedgerRepository(db)
    billing_counters_repo = MongoBillingCounterRepository(db)
    billing_settings_repo = MongoBillingSettingsRepository(db)
    payments_repo = MongoPaymentRepository(db, credit_ledger=credits_repo)
    subscriptions_repo = MongoSubscriptionRepository(db)
    parent_customers_repo = MongoParentBillingCustomerRepository(db)
    autopay_consents_repo = MongoAutopayConsentRepository(db)
    student_billing_enrollments = MongoStudentBillingEnrollmentRepository(db)
    connected_accounts_repo = MongoConnectedAccountRepository(db)
    dedup = MongoStripeEventDedup(db)
    invoice_processing = MongoStripeInvoiceProcessingRepository(db)
    transaction_runner = _MongoTransactionRunner(db)

    class _EnrollmentAutopayState:
        """Routes the webhook/legacy-convergence path through the SAME guarded
        per-enrollment autopay-status write that pause/resume use — the single
        source of truth on `student_billing_enrollments` (BLOCKING #1)."""

        async def set_autopay_state(
            self,
            *,
            enrollment_id: str,
            autopay_enrollment_status: str,
            session: Any | None = None,
        ) -> bool:
            return await student_billing_enrollments.set_autopay_enrollment_status(
                enrollment_id=enrollment_id,
                status=autopay_enrollment_status,  # type: ignore[arg-type]
                session=session,
            )

        async def mark_autopay_active_from_setup(
            self, *, enrollment_id: str, session: Any | None = None
        ) -> bool:
            return await student_billing_enrollments.mark_autopay_active_from_setup(
                enrollment_id=enrollment_id,
                session=session,
            )

    class _EnrollmentBillingIdentity:
        async def get_billing_identity(self, enrollment_id: str) -> dict[str, str | None] | None:
            enrollment = await db["enrollments"].find_one(
                {"academy_id": academy_id, "enrollment_id": enrollment_id}
            )
            if enrollment is None:
                return None
            return {
                "academy_id": academy_id,
                "parent_id": str(
                    enrollment.get("parent_id") or enrollment.get("parent_user_id") or ""
                ),
                "student_id": str(enrollment.get("student_id") or "") or None,
                "enrollment_id": enrollment_id,
                "session_id": str(enrollment.get("session_id") or "") or None,
            }

    return HandleWebhookEvent(
        stripe=stripe,
        dedup=dedup,
        payments=payments_repo,
        subscriptions=subscriptions_repo,
        billing_enrollments=student_billing_enrollments,
        billing_ledger=billing_ledger_repo,
        billing_counters=billing_counters_repo,
        billing_settings=billing_settings_repo,
        parent_customers=parent_customers_repo,
        enrollment_autopay=_EnrollmentAutopayState(),
        consent_repo=autopay_consents_repo,
        transaction_runner=transaction_runner,
        enrollment_identity=_EnrollmentBillingIdentity(),
        invoice_processing=invoice_processing,
        connected_accounts=_ConnectAccountResolver(
            connected_accounts_repo,
            academy_id,
            directory=MongoConnectedAccountDirectory(db),
        ),
        payment_intent_owners=MongoPaymentIntentDirectory(db),
        payment_disputes=MongoPaymentDisputeRepository(db),
        platform_plan_sync=compose_platform_plan_sync(db, stripe=stripe).execute,
        family_autopay=compose_system_family_autopay_pause(db),
        outbox=outbox,
        academy_id=academy_id,
        expected_livemode=True
        if settings.env == "prod"
        else False
        if settings.env == "test"
        else None,
        tenancy_mode=settings.tenancy_mode,
        academy_timezone=academy_timezone_lookup(db),
        billing_audit=MongoBillingAuditLogRepository(db),
    )


def compose_parent(
    db: AsyncIOMotorDatabase[Any],
    outbox: Outbox,
    idempotency_store: IdempotencyStore,
    stripe: StripeGateway,
    *,
    academy_id: str | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    auth_users: Any | None = None,
    auth_memberships: Any | None = None,
) -> ParentComposition:
    """`clock` is the seam the checkout-start path prices against.

    Every quote is "what is left of THIS month", so a test that leans on the
    wall clock silently changes shape as the month runs out (a session quoted
    at $0 skips Stripe entirely). Injecting it keeps those tests pinned instead
    of flaky in the last minutes of a month.
    """
    settings = get_settings()
    academy_id = _require_academy_id(academy_id)
    ensure_multi_academy_composable(settings)

    def request_academy_id() -> str:
        # Request-time tenant for use cases that stamp academy_id at execute
        # time. In multi-academy mode missing context is always a bug — fail
        # closed. The boot fallback only exists so single-academy non-HTTP
        # callers (outbox event handlers, schedulers) behave exactly as today.
        try:
            return current_academy_id()
        except TenantContextUnset:
            if settings.tenancy_mode == "multi_academy":
                raise
            return academy_id

    # Billing
    credits_repo = MongoCreditLedgerRepository(db)
    billing_ledger_repo = MongoBillingLedgerRepository(db)
    billing_counters_repo = MongoBillingCounterRepository(db)
    billing_settings_repo = MongoBillingSettingsRepository(db)
    # The composed clock must reach the payment repo: quotes are minted with
    # `clock` and consume() judges the snapshot TTL with the repo's clock, so
    # letting the repo default to the wall clock would make the two disagree
    # (a pinned test clock, for instance, would see every quote as expired).
    payments_repo = MongoPaymentRepository(db, credit_ledger=credits_repo, clock=clock)
    subscriptions_repo = MongoSubscriptionRepository(db)
    parent_customers_repo = MongoParentBillingCustomerRepository(db)
    autopay_consents_repo = MongoAutopayConsentRepository(db)
    student_billing_enrollments = MongoStudentBillingEnrollmentRepository(db)
    connected_accounts_repo = MongoConnectedAccountRepository(db)
    session_types_repo = MongoSessionTypeRepository(db)
    dedup = MongoStripeEventDedup(db)
    invoice_processing = MongoStripeInvoiceProcessingRepository(db)
    transaction_runner = _MongoTransactionRunner(db)

    # Request-time tenant (issue #532): checkout-path use cases stamp the
    # academy at execute time via request_academy_id, so a second academy's
    # parent can never mint payments stamped with the boot academy.
    start_checkout = StartCheckout(
        payment_repo=payments_repo,
        stripe=stripe,
        academy_id=request_academy_id,
        connected_accounts=connected_accounts_repo,
        settings=billing_settings_repo,
    )
    start_subscription_checkout = StartSubscriptionCheckout(
        subscriptions=subscriptions_repo,
        stripe=stripe,
        academy_id=request_academy_id,
        connected_accounts=connected_accounts_repo,
        settings=billing_settings_repo,
    )
    create_portal = CreateCustomerPortalSession(stripe=stripe)
    issue_refund = IssueRefund(
        payment_repo=payments_repo,
        stripe=stripe,
        outbox=outbox,
        idempotency_store=idempotency_store,
    )

    class _EnrollmentAutopayState:
        """Routes the webhook/legacy-convergence path through the SAME guarded
        per-enrollment autopay-status write that pause/resume use — the single
        source of truth on `student_billing_enrollments` (BLOCKING #1)."""

        async def set_autopay_state(
            self,
            *,
            enrollment_id: str,
            autopay_enrollment_status: str,
            session: Any | None = None,
        ) -> bool:
            return await student_billing_enrollments.set_autopay_enrollment_status(
                enrollment_id=enrollment_id,
                status=autopay_enrollment_status,  # type: ignore[arg-type]
                session=session,
            )

        async def mark_autopay_active_from_setup(
            self, *, enrollment_id: str, session: Any | None = None
        ) -> bool:
            return await student_billing_enrollments.mark_autopay_active_from_setup(
                enrollment_id=enrollment_id,
                session=session,
            )

    class _EnrollmentBillingIdentity:
        async def get_billing_identity(self, enrollment_id: str) -> dict[str, str | None] | None:
            enrollment = await db["enrollments"].find_one(
                {"academy_id": academy_id, "enrollment_id": enrollment_id}
            )
            if enrollment is None:
                return None
            return {
                "academy_id": academy_id,
                "parent_id": str(
                    enrollment.get("parent_id") or enrollment.get("parent_user_id") or ""
                ),
                "student_id": str(enrollment.get("student_id") or "") or None,
                "enrollment_id": enrollment_id,
                "session_id": str(enrollment.get("session_id") or "") or None,
            }

    enrollment_autopay_state = _EnrollmentAutopayState()
    enrollment_identity = _EnrollmentBillingIdentity()
    checkout_status = GetCheckoutStatus(
        payments=payments_repo,
        subscriptions=subscriptions_repo,
        stripe=stripe,
        parent_customers=parent_customers_repo,
        enrollment_autopay=enrollment_autopay_state,
        consent_repo=autopay_consents_repo,
        outbox=outbox,
        transaction_runner=transaction_runner,
        academy_id=request_academy_id,
        connected_accounts=connected_accounts_repo,
        settings=billing_settings_repo,
    )

    handle_webhook = HandleWebhookEvent(
        stripe=stripe,
        dedup=dedup,
        payments=payments_repo,
        subscriptions=subscriptions_repo,
        billing_enrollments=student_billing_enrollments,
        billing_ledger=billing_ledger_repo,
        billing_counters=billing_counters_repo,
        billing_settings=billing_settings_repo,
        parent_customers=parent_customers_repo,
        enrollment_autopay=enrollment_autopay_state,
        consent_repo=autopay_consents_repo,
        transaction_runner=transaction_runner,
        enrollment_identity=enrollment_identity,
        invoice_processing=invoice_processing,
        connected_accounts=_ConnectAccountResolver(
            connected_accounts_repo,
            academy_id,
            directory=MongoConnectedAccountDirectory(db),
        ),
        payment_intent_owners=MongoPaymentIntentDirectory(db),
        payment_disputes=MongoPaymentDisputeRepository(db),
        platform_plan_sync=compose_platform_plan_sync(db, stripe=stripe).execute,
        family_autopay=compose_system_family_autopay_pause(db),
        outbox=outbox,
        academy_id=academy_id,
        expected_livemode=True
        if settings.env == "prod"
        else False
        if settings.env == "test"
        else None,
        tenancy_mode=settings.tenancy_mode,
        academy_timezone=academy_timezone_lookup(db),
        billing_audit=MongoBillingAuditLogRepository(db),
    )
    quote_enrollment_uc = QuoteEnrollment(
        sessions=payments_repo,
        snapshots=payments_repo,
        occurrences=payments_repo,
        clock=clock,
        academy_timezone=academy_timezone_lookup(db),
        class_fees=MongoClassFeeResolver(db),
    )

    # Enrollment
    sessions_query = MongoSessionRepository(db)
    sessions_writer = MongoSessionWriter(db)
    enrollments_writer = MongoEnrollmentWriter(db)
    enrollments_query = MongoEnrollmentRepository(db)
    enrollment_events = MongoEnrollmentEventRepository(db)
    students_writer = MongoStudentWriter(db)
    students_query = MongoStudentRepository(db)
    # No boot-time academy fallback passed here — compose_parent must stay free
    # of that setting (see test_no_raw_tenant_mongo_access.py); every read/write
    # below is either unscoped by user_id or takes academy_id explicitly at
    # call time via current_academy_id().
    users_query = MongoUserRepository(db)
    occurrences_query = MongoSessionOccurrenceRepository(db)
    waitlist = MongoWaitlistRepository(db)
    pause_requests = MongoPauseRequestRepository(db)
    absence_notices_repo = MongoAbsenceNoticeRepository(db)
    self_service_policies_repo = MongoSelfServicePolicyRepository(db)
    makeup_requests_repo = MongoMakeupRequestRepository(db)
    occurrence_roster_repo = MongoOccurrenceRosterRepository(db)
    trial_requests_repo = MongoTrialRequestRepository(db)

    get_child_schedule_uc = GetChildSchedule(
        enrollments=enrollments_query,
        occurrences=occurrences_query,
        sessions=sessions_query,
        students=students_query,
        # #1038: approved make-up / trial attendance (one-time roster rows).
        occurrence_roster=occurrence_roster_repo,
        one_time_occurrences=occurrences_query,
        absence_notices=absence_notices_repo,
    )
    resolve_assigned_occurrences_uc = ResolveAssignedOccurrences(
        occurrences=occurrences_query,
        sessions=sessions_query,
    )

    submit_absence_notice = SubmitAbsenceNotice(
        students=students_query,
        occurrences=occurrences_query,
        enrollments=enrollments_query,
        notices=absence_notices_repo,
        policies=self_service_policies_repo,
        # #616: staff alert + parent confirmation, once per notice.
        notifier=compose_absence_notifier(db, settings),
    )
    list_parent_absences = ListParentAbsences(notices=absence_notices_repo)
    withdraw_absence_notice = WithdrawAbsenceNotice(
        students=students_query,
        occurrences=occurrences_query,
        notices=absence_notices_repo,
        policies=self_service_policies_repo,
        audit=MongoAuditTrail(db),
    )

    student_presence = StudentPresenceAdapter(MongoAttendanceRepository(db))
    submit_makeup_request = SubmitMakeupRequest(
        students=students_query,
        occurrences=occurrences_query,
        enrollments=enrollments_query,
        notices=absence_notices_repo,
        makeups=makeup_requests_repo,
        policies=self_service_policies_repo,
        attendance=student_presence,
    )
    list_parent_makeups = ListParentMakeups(makeups=makeup_requests_repo)
    list_makeup_candidates = ListMakeupCandidates(
        students=students_query,
        enrollments=enrollments_query,
        occurrences=occurrences_query,
        sessions=sessions_query,
        notices=absence_notices_repo,
        makeups=makeup_requests_repo,
        policies=self_service_policies_repo,
        attendance=student_presence,
    )
    describe_absence_makeups = DescribeAbsenceMakeups(
        occurrences=occurrences_query,
        enrollments=enrollments_query,
        notices=absence_notices_repo,
        makeups=makeup_requests_repo,
        policies=self_service_policies_repo,
        attendance=student_presence,
    )
    list_eligible_makeup_targets = ListEligibleMakeupTargets(
        students=students_query,
        occurrences=occurrences_query,
        sessions=sessions_query,
        enrollments=enrollments_query,
        occurrence_roster=occurrence_roster_repo,
        policies=self_service_policies_repo,
        guests=trial_requests_repo,
    )

    class _TrialsOpenGate:
        """Reads the academy's Public page "Accept free trial requests"
        toggle at request time (Settings overhaul Phase 1 Lane C: parent
        trial requests reuse this switch rather than a duplicate one)."""

        async def trials_open(self) -> bool:
            doc = await db["academies"].find_one({"academy_id": current_academy_id()})
            return PublicPageSettings.from_stored((doc or {}).get(PUBLIC_PAGE_FIELD)).trials_open

    submit_trial_request = SubmitTrialRequest(
        students=students_query,
        sessions=sessions_query,
        trials=trial_requests_repo,
        trials_open=_TrialsOpenGate(),
    )
    list_parent_trial_requests = ListParentTrialRequests(trials=trial_requests_repo)

    class _SelfCancelFeeBillingPort(SelfCancelBillingPort):
        """Adapts self-cancel (R4) to the billing context's REAL production
        line-append path (``AddInvoiceLine`` -> ``LedgerRepository.save_line``)
        — never Stripe, never invoice close/settle. Idempotent: before
        appending, checks the resolved invoice's existing lines for one
        already carrying this ``idempotency_key`` as ``source_id`` (with
        ``source_type="self_cancel_fee"``) — a retried cancel call can't
        double-bill even though ``AddInvoiceLine`` itself has no dedupe.
        """

        async def record_cancellation_fee(
            self,
            *,
            enrollment: Any,
            fee_cents: int,
            reason: str,
            actor_id: str,
            idempotency_key: str,
        ) -> dict[str, Any]:
            student = await students_query.by_ids([enrollment.student_id])
            if not student:
                logging.getLogger(__name__).warning(
                    "self-cancel fee skipped: no student found for student_id=%s",
                    enrollment.student_id,
                )
                return {"skipped": True, "reason": "student_not_found"}
            parent_id = student[0].parent_id
            # The fee's period is a *calendar* month label, and both
            # ``get_open_invoice_for_student`` below and
            # ``AddInvoiceLineCommand.period`` key off it. Derive it on the
            # session's own clock, the way QuoteEnrollment labels the checkout
            # quote (#541): a raw UTC label reads a month ahead for the several
            # evening hours before local month-end, so a parent cancelling at
            # 8:30pm Chicago on Nov 30 had the fee attached to — or a fresh
            # invoice opened for — December.
            session = await sessions_query.get(enrollment.session_id)
            # Zoneless legacy session: the tenant's zone, then the legacy one.
            timezone_name = (
                session.timezone if session is not None else None
            ) or resolve_session_timezone(
                None, await academy_timezone_lookup(db)(current_academy_id())
            )
            period = _local_period_label(clock(), timezone_name)

            existing_invoice = await billing_ledger_repo.get_open_invoice_for_student(
                enrollment.student_id, period
            )
            if existing_invoice is not None:
                existing_lines = await billing_ledger_repo.get_lines_for_invoice(
                    existing_invoice.invoice_id
                )
                for line in existing_lines:
                    if line.source_type == "self_cancel_fee" and line.source_id == idempotency_key:
                        return {
                            "line_id": line.line_id,
                            "invoice_id": line.invoice_id,
                            "deduped": True,
                        }

            result = await AddInvoiceLine(
                ledger=billing_ledger_repo,
                counters=billing_counters_repo,
                settings=billing_settings_repo,
            ).execute(
                AddInvoiceLineCommand(
                    student_id=enrollment.student_id,
                    period=period,
                    description=reason,
                    line_type="fee",
                    quantity=1,
                    unit_amount_cents=fee_cents,
                    source_type="self_cancel_fee",
                    source_id=idempotency_key,
                    # Request-time tenant, not the composition-time closure:
                    # every repo in this flow scopes by the ContextVar, and a
                    # multi-tenant process would otherwise write the fee line
                    # to the boot academy while cancelling in another.
                    academy_id=current_academy_id(),
                    parent_id=parent_id,
                )
            )
            return {
                "line_id": result.line.line_id,
                "invoice_id": result.invoice.invoice_id,
                "deduped": False,
            }

    # #612 staff roster alerts for the parent-side triggers: a self-cancel and
    # the waitlist promotion it frees a seat for.
    roster_notifier = compose_roster_notifier(db, settings)

    # Issue #675: the end-of-period date is the academy-local month end —
    # the same boundary billing's ``period_of`` uses. Resolved per request.
    _self_cancel_timezone_lookup = academy_timezone_lookup(db)

    async def self_cancel_academy_timezone() -> str | None:
        return await _self_cancel_timezone_lookup(current_academy_id())

    preview_self_cancel = PreviewSelfCancel(
        enrollments=enrollments_writer,
        students=students_query,
        policies=self_service_policies_repo,
        occurrences=occurrences_query,
        academy_timezone=self_cancel_academy_timezone,
    )
    self_cancel_enrollment = SelfCancelEnrollment(
        enrollments=enrollments_writer,
        students=students_query,
        policies=self_service_policies_repo,
        occurrences=occurrences_query,
        sessions=sessions_writer,
        outbox=outbox,
        billing=_SelfCancelFeeBillingPort(),
        # Issue #651: void later-month invoices + disable autopay on self-cancel.
        billing_sync=compose_enrollment_billing_sync(db, stripe=stripe),
        enrollment_events=enrollment_events,
        roster_notifier=roster_notifier,
        # Issue #675: end_of_period enqueues a month-end cancel instead of
        # flipping status now.
        scheduled_actions=MongoScheduledEnrollmentActionRepository(db),
        academy_timezone=self_cancel_academy_timezone,
    )

    confirm_enrollment = ConfirmEnrollment(
        sessions=sessions_writer,
        enrollments=enrollments_writer,
        enrollment_query=enrollments_query,
        students=students_writer,
        outbox=outbox,
        idempotency_store=idempotency_store,
        enrollment_events=enrollment_events,
        academy_id=request_academy_id,
    )
    # Issue #782: the outbox handler that promotes off a freed seat runs THIS
    # instance, not composition/admin.py's — so a paused head-of-queue student
    # promoted by a drop was flipped active by a bare `update_status` here,
    # leaving autopay paused, the pause deferral open and monthly invoicing
    # skipping a child who was back in class. Same `resume=` wiring as
    # composition/admin.py's promote: one resume path, not two.
    promote_resume = ResumeEnrollment(
        enrollments=enrollments_writer,
        sessions=sessions_writer,
        students=students_query,
        waitlist=waitlist,
        enrollment_events=enrollment_events,
        billing_deferrals=MongoBillingDeferralRepository(db),
        autopay_status=build_autopay_status_gateway(MongoStudentBillingEnrollmentRepository(db)),
        billing_sync=compose_enrollment_billing_sync(db, stripe=stripe),
        roster_notifier=roster_notifier,
    )
    promote = PromoteFromWaitlist(
        waitlist=waitlist,
        sessions=sessions_writer,
        enrollments=enrollments_writer,
        outbox=outbox,
        enrollment_events=enrollment_events,
        roster_notifier=roster_notifier,
        # #828: the family's "a seat opened — confirm by <date>" mail.
        offer_notifier=roster_notifier,
        resume=promote_resume,
        academy_id=request_academy_id,
    )

    # Onboarding
    apps_repo = MongoApplicationRepository(db)
    waivers_repo = MongoRegistrationWaiverRepository(db)
    parent_waivers_repo = MongoParentWaiverRepository(db)
    get_waiver_req = GetParentWaiverRequirement(waivers=parent_waivers_repo)
    accept_waiver = AcceptParentWaiver(
        waivers=parent_waivers_repo,
        academy_id=request_academy_id,
        notifier=compose_waiver_receipt_notifier(db, settings),
    )
    get_signed_waiver = GetParentSignedWaiver(waivers=parent_waivers_repo)

    async def _checkout_stripe_account() -> str | None:
        route = await resolve_charge_route(
            connected_accounts=connected_accounts_repo,
            settings=billing_settings_repo,
            context="checkout_retirement",
        )
        return route.connected_account_id

    checkout_retirement = _StripeCheckoutAttemptRetirement(
        stripe=stripe,
        payments=payments_repo,
        clock=clock,
        unretired=MongoUnretiredCheckoutSessionRepository(db),
        stripe_account=_checkout_stripe_account,
    )

    async def _account_parent_profile(parent_id: str) -> ParentProfile | None:
        """S21 persona follow-up: the account's name and phone for a new
        application. A name that is only the signup fallback (the email) is blank."""
        user = await users_query.get_by_id(parent_id)
        if user is None:
            return None
        name = (user.display_name or "").strip()
        if name.lower() == str(user.email).lower():
            name = ""
        first, _, last = name.partition(" ")
        return ParentProfile(
            first_name=first, last_name=last.strip(), phone=(user.phone or "").strip()
        )

    start_app = StartApplication(
        apps=apps_repo,
        academy_id=request_academy_id,
        clock=clock,
        checkout_retirement=checkout_retirement,
        account_profile=_account_parent_profile,
    )
    patch_app = PatchApplication(
        apps=apps_repo,
        waivers=waivers_repo,
        student_registrations=students_query,
    )
    get_status = GetApplicationStatus(apps=apps_repo)
    transition = TransitionApplication(
        apps=apps_repo,
        student_registrations=students_query,
        clock=clock,
        checkout_retirement=checkout_retirement,
        # Issue #776: the moment an application becomes reviewable, staff hear
        # about it — otherwise a 22:00 registration waits for whoever next
        # happens to open the queue.
        submitted_notifier=compose_registration_decision_notifier(db, settings),
    )
    list_available_sessions = ListParentAvailableSessions(sessions=sessions_query)
    # Issue #616: a request nobody is told about sits PENDING for months.
    request_pause = RequestEnrollmentPause(
        pause_requests=pause_requests,
        notifier=roster_notifier,
        policies=self_service_policies_repo,
    )
    list_parent_pause_requests = ListParentPauseRequests(pause_requests=pause_requests)

    # Cross-context handlers register themselves at import time via @handler.
    # We install the deps holder so they can call the real use cases.
    install_handlers(
        HandlerDeps(
            confirm_enrollment=confirm_enrollment,
            promote_from_waitlist=promote,
            issue_refund=issue_refund,
            transition_application=transition,
            expire_level_up_recommendations=compose_expire_level_up_recommendations(db),
        )
    )

    async def list_payments_for_parent(parent_id: str):
        # Request-time tenant, not the composition-time closure (C4): a
        # multi-tenant process would otherwise read the boot academy's rows.
        academy_id = current_academy_id()
        from dataclasses import dataclass as _dc

        @_dc
        class _Row:
            payment_id: str
            amount_cents: int
            currency: str
            status: str
            refunded_cents: int
            created_at: datetime
            session_id: str | None
            stripe_payment_intent_id: str | None = None
            stripe_invoice_id: str | None = None
            invoice_id: str | None = None
            invoice_period: str | None = None

        rows: list[_Row] = []
        legacy_rows: list[_Row] = []
        for p in await payments_repo.list_for_parent(parent_id):
            legacy_rows.append(
                _Row(
                    payment_id=p.payment_id,
                    amount_cents=p.amount_cents,
                    currency=p.currency or "usd",
                    status=p.status,
                    refunded_cents=p.refunded_cents,
                    created_at=p.created_at,
                    session_id=p.session_id,
                    stripe_payment_intent_id=p.stripe_payment_intent_id,
                )
            )
        ledger_keys: set[str] = set()
        ledger_row_ids: set[str] = set()
        async for doc in db["ledger_payments"].find(
            {"academy_id": academy_id, "parent_id": parent_id},
            sort=[("created_at", -1)],
            limit=100,
        ):
            ledger_row_ids.add(str(doc.get("payment_id") or ""))
            stripe_payment_intent_id = (
                str(doc.get("stripe_payment_intent_id"))
                if doc.get("stripe_payment_intent_id")
                else None
            )
            stripe_invoice_id = (
                str(doc.get("stripe_invoice_id")) if doc.get("stripe_invoice_id") else None
            )
            ledger_keys.update(key for key in (stripe_payment_intent_id, stripe_invoice_id) if key)
            rows.append(
                _Row(
                    payment_id=str(doc.get("payment_id") or ""),
                    amount_cents=int(doc.get("amount_cents") or 0),
                    currency=str(doc.get("currency") or "usd"),
                    status=str(doc.get("status") or ""),
                    refunded_cents=0,
                    created_at=doc["created_at"],
                    session_id=None,
                    stripe_payment_intent_id=stripe_payment_intent_id,
                    stripe_invoice_id=stripe_invoice_id,
                )
            )
        # Label ledger payments with the invoice they paid: payment_allocations
        # links payment_id -> invoice_id, and the invoice carries the period,
        # so two monthly payments stop looking like a duplicate charge.
        ledger_payment_ids = [row.payment_id for row in rows if row.payment_id]
        if ledger_payment_ids:
            invoice_by_payment: dict[str, str] = {}
            async for alloc in db["payment_allocations"].find(
                {"academy_id": academy_id, "payment_id": {"$in": ledger_payment_ids}}
            ):
                payment_key = str(alloc.get("payment_id") or "")
                alloc_invoice_id = str(alloc.get("invoice_id") or "")
                if payment_key and alloc_invoice_id and payment_key not in invoice_by_payment:
                    invoice_by_payment[payment_key] = alloc_invoice_id
            period_by_invoice: dict[str, str] = {}
            if invoice_by_payment:
                async for inv in db["invoices"].find(
                    {
                        "academy_id": academy_id,
                        "invoice_id": {"$in": sorted(set(invoice_by_payment.values()))},
                    },
                    {"invoice_id": 1, "period": 1},
                ):
                    period_by_invoice[str(inv.get("invoice_id") or "")] = str(
                        inv.get("period") or ""
                    )
            for row in rows:
                linked_invoice_id = invoice_by_payment.get(row.payment_id)
                if linked_invoice_id:
                    row.invoice_id = linked_invoice_id
                    row.invoice_period = period_by_invoice.get(linked_invoice_id) or None

        rows.extend(
            row
            for row in legacy_rows
            if row.payment_id not in ledger_row_ids
            and (
                not row.stripe_payment_intent_id or row.stripe_payment_intent_id not in ledger_keys
            )
        )
        rows.sort(
            key=lambda r: r.created_at or datetime.min.replace(tzinfo=UTC),
            reverse=True,
        )
        return rows

    async def list_credits_for_parent(parent_id: str):
        return await credits_repo.list_for_parent(parent_id)

    async def _parent_students(parent_id: str) -> list[dict[str, Any]]:
        academy_id = current_academy_id()  # request-time tenant (C4)
        cursor = (
            db["students"]
            .find(
                {
                    "academy_id": academy_id,
                    "$or": [{"parent_id": parent_id}, {"parent_user_id": parent_id}],
                }
            )
            .sort([("full_name", 1)])
        )
        return [doc async for doc in cursor]

    async def _child_lifecycle(academy_id: str, student_id: str) -> PersonLifecycleState:
        """Issue #773: the SAME derivation the admin directory and the coach
        roster use — the parent portal used to print ``students.status``, a
        field nothing but the admin edit form ever wrote, so a paused or held
        child still read "active" to their own family."""
        cursor = db["enrollments"].find(
            {"academy_id": academy_id, "student_id": student_id},
            projection={
                "status": 1,
                "pending_cancellation_at": 1,
                "hold_return_on": 1,
                "resume_on": 1,
                "withdrawal_date": 1,
                "cancelled_at": 1,
                "ended_at": 1,
                "created_at": 1,
                "updated_at": 1,
            },
        )
        rows = [
            LifecycleEnrollment(
                status=str(doc.get("status") or "active"),
                pending_cancellation_at=_as_datetime(doc.get("pending_cancellation_at")),
                hold_return_on=_as_date(doc.get("hold_return_on")),
                resume_on=_as_date(doc.get("resume_on")),
                ended_at=(
                    _as_datetime(doc.get("withdrawal_date"))
                    or _as_datetime(doc.get("cancelled_at"))
                    or _as_datetime(doc.get("ended_at"))
                ),
                ordinal=_as_datetime(doc.get("updated_at")) or _as_datetime(doc.get("created_at")),
            )
            async for doc in cursor
        ]
        # at_risk is an operator's word, not a parent's: the portal never tells
        # a family their child is "at risk", so no attendance window is passed.
        return derive_lifecycle(rows)

    async def list_children_for_parent(parent_id: str) -> list[dict[str, Any]]:
        academy_id = current_academy_id()  # request-time tenant (C4)
        students = await _parent_students(parent_id)
        rows: list[dict[str, Any]] = []
        for student in students:
            student_id = str(student.get("student_id") or student["_id"])
            lifecycle = await _child_lifecycle(academy_id, student_id)
            active_session_count = await db["enrollments"].count_documents(
                {"academy_id": academy_id, "student_id": student_id, "status": "active"}
            )
            # Issue #740: held is neither attending nor gone. Counting it into
            # active would promise classes that will not run; leaving it out
            # entirely is what made a held child's card silently shrink.
            held_session_count = await db["enrollments"].count_documents(
                {"academy_id": academy_id, "student_id": student_id, "status": "held"}
            )
            attended_count = await db["attendance"].count_documents(
                {
                    "academy_id": academy_id,
                    "student_id": student_id,
                    "status": {"$in": ["present", "late"]},
                }
            )
            absent_count = await db["attendance"].count_documents(
                {"academy_id": academy_id, "student_id": student_id, "status": "absent"}
            )
            rows.append(
                {
                    "student_id": student_id,
                    "full_name": str(student.get("full_name") or "Unnamed student"),
                    "lifecycle": lifecycle.state,
                    "lifecycle_as_of": lifecycle.as_of,
                    "active_session_count": active_session_count,
                    "held_session_count": held_session_count,
                    "attended_count": attended_count,
                    "absent_count": absent_count,
                }
            )
        return rows

    def _child_facts(student: dict[str, Any]) -> ChildFacts:
        raw_medical = student.get("medical_notes")
        return ChildFacts(
            student_id=str(student.get("student_id") or student["_id"]),
            full_name=student.get("full_name"),
            date_of_birth=(str(student["date_of_birth"]) if student.get("date_of_birth") else None),
            emergency_contact_name=student.get("emergency_contact_name"),
            emergency_contact_phone=student.get("emergency_contact_phone"),
            medical_notes=str(raw_medical) if raw_medical else None,
        )

    def _child_view(student: dict[str, Any]) -> dict[str, Any]:
        facts = _child_facts(student)
        no_medical_conditions = facts.medical_notes == MEDICAL_NONE_SENTINEL
        return {
            "student_id": facts.student_id,
            "full_name": facts.full_name or "Unnamed student",
            "date_of_birth": facts.date_of_birth,
            "emergency_contact_name": facts.emergency_contact_name,
            "emergency_contact_phone": facts.emergency_contact_phone,
            "medical_notes": None if no_medical_conditions else facts.medical_notes,
            "no_medical_conditions": no_medical_conditions,
        }

    async def get_parent_profile(parent_id: str) -> dict[str, Any] | None:
        """Parent's own editable fields, their children's, and the computed
        completeness gaps — backs GET /api/v2/parent/profile (issue #380)."""
        user = await users_query.get_by_id(parent_id)
        if user is None:
            return None
        students = await _parent_students(parent_id)
        parent_facts = ParentFacts(
            display_name=user.display_name,
            phone=user.phone,
            email_confirmed_at=user.email_confirmed_at,
        )
        child_facts = [_child_facts(s) for s in students]
        gaps = evaluate(parent_facts, child_facts)
        return {
            "user_id": user.user_id,
            "display_name": user.display_name,
            "email": str(user.email),
            "email_confirmed": user.email_confirmed_at is not None,
            "phone": user.phone,
            "children": [_child_view(s) for s in students],
            "gaps": {
                "parent": gaps.parent,
                "children": gaps.children,
                "is_complete": gaps.is_complete,
            },
        }

    async def update_parent_profile(parent_id: str, request: Any) -> dict[str, Any] | None:
        """Parent editing their own display name / phone. Reuses the audited
        admin-user write with the parent as both actor and target — matching
        how the coach self-service profile already updates identity.User."""
        academy_id = current_academy_id()
        command = UpdateAdminUserCommand(
            display_name=request.display_name,
            phone=request.phone,
            actor_id=parent_id,
            reason="parent self-service profile update",
        )
        result = await users_query.update_admin_user(parent_id, command, academy_id=academy_id)
        if result is None:
            return None
        return await get_parent_profile(parent_id)

    async def fill_parent_profile_blanks(
        parent_id: str, display_name: str | None, phone: str | None
    ) -> None:
        """Copy the wizard's parent name and phone onto the account where the
        account has none. Never overwrites: a name that is only the signup
        fallback (the email address) counts as blank."""
        user = await users_query.get_by_id(parent_id)
        if user is None:
            return
        current_name = (user.display_name or "").strip()
        name_blank = not current_name or current_name.lower() == str(user.email).lower()
        new_name = (display_name or "").strip()[:120] if name_blank else ""
        new_phone = (phone or "").strip()[:40] if not (user.phone or "").strip() else ""
        if not new_name and not new_phone:
            return
        await users_query.update_admin_user(
            parent_id,
            UpdateAdminUserCommand(
                display_name=new_name or None,
                phone=new_phone or None,
                actor_id=parent_id,
                reason="parent sign-up details",
            ),
            academy_id=current_academy_id(),
        )

    async def confirm_parent_email(parent_id: str) -> dict[str, Any] | None:
        user = await users_query.confirm_email(parent_id)
        if user is None:
            return None
        return await get_parent_profile(parent_id)

    async def update_parent_child(
        parent_id: str, student_id: str, request: Any
    ) -> dict[str, Any] | None:
        """Parent editing their own child's safety details. Ownership is
        verified against the tenant-scoped student list before any write —
        this is the first parent write path in the codebase, so a student
        belonging to another parent (or another academy) must never be
        reachable, and both cases return None (404) rather than distinguishing
        them, matching the existing _verify_child_ownership convention used
        elsewhere in the parent BFF (progress_skill_routes.py)."""
        students = await _parent_students(parent_id)
        owned_ids = {str(s.get("student_id") or s["_id"]) for s in students}
        if student_id not in owned_ids:
            return None

        medical_notes = request.medical_notes
        if request.no_medical_conditions:
            medical_notes = MEDICAL_NONE_SENTINEL

        command = UpdateAdminStudentCommand(
            date_of_birth=request.date_of_birth,
            emergency_contact_name=request.emergency_contact_name,
            emergency_contact_phone=request.emergency_contact_phone,
            medical_notes=medical_notes,
            actor_id=parent_id,
            reason="parent self-service profile update",
        )
        updated = await students_query.update_student_profile(student_id, command)
        if updated is None:
            return None
        return await get_parent_profile(parent_id)

    async def _next_autopay_fee_cents(
        academy_id: str, session_doc: dict[str, Any], timezone_name: str | None
    ) -> int:
        """The fee the first autopay charge collects: next month's class fee."""
        timezone_name = timezone_name or resolve_session_timezone(
            None, await academy_timezone_lookup(db)(academy_id)
        )
        autopay_period = next_period(_local_period_label(clock(), timezone_name))
        return await class_fee_cents_for_period(db, session_doc, autopay_period)

    async def _online_offer() -> str:
        """What a priced class offers, from the route autopay start checks.
        Only an academy with no Stripe account is paid at the desk; a broken
        account is a temporary "unavailable", not a payment policy. An
        unreadable route keeps the button, as before this offer existed."""
        route = await academy_card_route(db)
        if route is None or route.payments_possible:
            return "available"
        return "manual_payments" if route.kind == "no_account" else "unavailable"

    async def _autopay_offer(
        academy_id: str, enrollment: dict[str, Any], session: dict[str, Any] | None, online: str
    ) -> str:
        # Mirrors start_autopay_for_enrollment's refusals so the page never
        # offers a button that can only fail.
        if str(enrollment.get("status") or "active") != "active" or session is None:
            return "not_active"
        if await _next_autopay_fee_cents(academy_id, session, session.get("timezone")) <= 0:
            return "free_class"
        return online

    async def billing_portal_available(parent_id: str) -> bool:
        """The portal opens only for a parent with a Stripe customer here
        (open_billing_portal's own precondition)."""
        with tenant_scope(request_academy_id()):
            customer_doc = await parent_customers_repo.get_academy_customer(parent_id=parent_id)
        return bool((customer_doc or {}).get("stripe_customer_id"))

    async def list_enrollments_for_parent(parent_id: str) -> list[dict[str, Any]]:
        academy_id = current_academy_id()  # request-time tenant (C4)
        students = await _parent_students(parent_id)
        by_id = {str(s.get("student_id") or s["_id"]): s for s in students}
        if not by_id:
            return []
        online = await _online_offer()
        # #981: a card on another Stripe account than autopay charges is no card.
        billing_customer = await parent_customers_repo.get_display_customer(parent_id=parent_id)
        autopay_payment_method_type = None
        autopay_payment_method_label = None
        autopay_payment_method_last4 = None
        autopay_setup_status = None
        if billing_customer:
            autopay_payment_method_type = billing_customer.get(
                "primary_payment_method_type"
            ) or billing_customer.get("payment_method_type")
            autopay_payment_method_label = billing_customer.get(
                "primary_payment_method_label"
            ) or billing_customer.get("payment_method_label")
            autopay_payment_method_last4 = billing_customer.get(
                "primary_payment_method_last4"
            ) or billing_customer.get("payment_method_last4")
            autopay_setup_status = billing_customer.get(
                "primary_setup_status"
            ) or billing_customer.get("setup_status")
        cursor = (
            db["enrollments"]
            .find(
                {
                    "academy_id": academy_id,
                    "student_id": {"$in": list(by_id)},
                    # Issue #740: a held row kept its seat but was filtered
                    # out here, so the class vanished from the parent portal
                    # with no badge and no return date.
                    "status": {"$in": ["active", "paused", "held"]},
                }
            )
            .sort([("created_at", -1), ("enrollment_id", 1)])
        )
        rows: list[dict[str, Any]] = []
        async for enrollment in cursor:
            student_id = str(enrollment["student_id"])
            enrollment_id = str(enrollment.get("enrollment_id") or enrollment["_id"])
            session = await db["sessions"].find_one(
                {"academy_id": academy_id, "session_id": enrollment["session_id"]}
            )
            billing_enrollment = await db["student_billing_enrollments"].find_one(
                {
                    "academy_id": academy_id,
                    "parent_id": parent_id,
                    "enrollment_id": enrollment_id,
                }
            )
            rows.append(
                {
                    "enrollment_id": enrollment_id,
                    "student_id": student_id,
                    "student_name": str(by_id[student_id].get("full_name") or "Unnamed student"),
                    "session_id": str(enrollment["session_id"]),
                    "session_title": str(session.get("title") if session else "Session"),
                    "status": str(enrollment.get("status") or "active"),
                    # Issue #675: still active; ends at this instant.
                    "pending_cancellation_at": enrollment.get("pending_cancellation_at"),
                    # Issue #740: the calendar date the hold is expected to
                    # end, stored as an ISO date string; None unless held.
                    "hold_return_on": (
                        str(enrollment["hold_return_on"])
                        if enrollment.get("status") == "held" and enrollment.get("hold_return_on")
                        else None
                    ),
                    "payment_mode": enrollment.get("payment_mode"),
                    "subscription_status": enrollment.get("subscription_status"),
                    "autopay_enrollment_status": (
                        billing_enrollment.get("autopay_enrollment_status")
                        if billing_enrollment
                        else None
                    ),
                    "last_attempt_outcome": (
                        billing_enrollment.get("last_attempt_outcome")
                        if billing_enrollment
                        else None
                    ),
                    "last_attempt_at": (
                        billing_enrollment.get("last_attempt_at") if billing_enrollment else None
                    ),
                    "last_failure_code": (
                        billing_enrollment.get("last_failure_code") if billing_enrollment else None
                    ),
                    "autopay_payment_method_type": autopay_payment_method_type,
                    "autopay_payment_method_label": autopay_payment_method_label,
                    "autopay_payment_method_last4": autopay_payment_method_last4,
                    "autopay_setup_status": autopay_setup_status,
                    "autopay_offer": await _autopay_offer(academy_id, enrollment, session, online),
                }
            )
        rows.extend(await _departed_enrollment_rows(academy_id, by_id))
        return rows

    async def _departed_enrollment_rows(
        academy_id: str, students_by_id: dict[str, dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Issue #775: the most recent departure per child, as history.

        A family that left was a dead end: the read above filters to
        active/paused/held, so a dropped child's card rendered empty — no
        record that they ever came, and nothing to click to come back. These
        rows exist to be *read*, never to be billed, so every autopay and
        attempt field is pinned to ``None`` rather than joined from
        ``student_billing_enrollments``: a stale declined attempt on a
        long-dead enrollment must not arm the parent home's payment banner.

        Capped at one row per student — the latest ending — because a
        long-lived family with many past drops would otherwise turn the
        children card into a changelog.
        """
        cursor = db["enrollments"].find(
            {
                "academy_id": academy_id,
                "student_id": {"$in": list(students_by_id)},
                "status": {"$in": sorted(TERMINAL)},
                # Mirrors the admin past-enrollments reader (#674): a
                # soft-deleted row is not a departure the family should see.
                "is_deleted": {"$ne": True},
            }
        )
        latest: dict[str, tuple[datetime | None, dict[str, Any]]] = {}
        async for enrollment in cursor:
            student_id = str(enrollment["student_id"])
            status = canonical_status(str(enrollment.get("status") or ""))
            # Issue #699: a withdrawal dates from withdrawal_date, a removal
            # from cancelled_at; fall back across both so a legacy row that
            # only stamped one of them still carries a date.
            withdrawal_date = enrollment.get("withdrawal_date")
            cancelled_at = enrollment.get("cancelled_at")
            left_on = withdrawal_date if status in DROPPED_SPELLINGS else cancelled_at
            left_on = left_on or cancelled_at or withdrawal_date
            previous = latest.get(student_id)
            if previous is not None:
                previous_left_on = previous[0]
                # An undated row never displaces a dated one; between two
                # undated rows the first seen wins, deterministically.
                if previous_left_on is not None and (
                    left_on is None or left_on <= previous_left_on
                ):
                    continue
                if previous_left_on is None and left_on is None:
                    continue
            latest[student_id] = (left_on, enrollment)

        departed: list[dict[str, Any]] = []
        for student_id, (left_on, enrollment) in latest.items():
            session = await db["sessions"].find_one(
                {"academy_id": academy_id, "session_id": enrollment["session_id"]}
            )
            departed.append(
                {
                    "enrollment_id": str(enrollment.get("enrollment_id") or enrollment["_id"]),
                    "student_id": student_id,
                    "student_name": str(
                        students_by_id[student_id].get("full_name") or "Unnamed student"
                    ),
                    "session_id": str(enrollment["session_id"]),
                    "session_title": str(session.get("title") if session else "Session"),
                    "status": canonical_status(str(enrollment.get("status") or "")),
                    #: The flag every reader keys off. Status alone is not
                    #: enough: the live list already carries four spellings.
                    "departed": True,
                    "left_on": left_on,
                    "departure_reason": (
                        str(enrollment["cancellation_reason"])
                        if enrollment.get("cancellation_reason")
                        else None
                    ),
                    "pending_cancellation_at": None,
                    "hold_return_on": None,
                    "payment_mode": enrollment.get("payment_mode"),
                    "subscription_status": None,
                    "autopay_enrollment_status": None,
                    "last_attempt_outcome": None,
                    "last_attempt_at": None,
                    "last_failure_code": None,
                    "autopay_payment_method_type": None,
                    "autopay_payment_method_label": None,
                    "autopay_payment_method_last4": None,
                    "autopay_setup_status": None,
                    "autopay_offer": "not_active",
                }
            )
        departed.sort(
            key=lambda row: (
                -(row["left_on"].timestamp() if row["left_on"] else float("-inf")),
                row["enrollment_id"],
            )
        )
        return departed

    async def _resolve_coach_name(coach_id: str | None) -> str | None:
        if not coach_id:
            return None
        academy_id = current_academy_id()  # request-time tenant (C4)
        user = await db["users"].find_one(
            {"academy_id": academy_id, "$or": [{"user_id": coach_id}, {"firebase_uid": coach_id}]}
        )
        if not user:
            return None
        for field in ("full_name", "display_name", "name"):
            if user.get(field):
                return str(user[field])
        first = str(user.get("first_name") or "")
        last = str(user.get("last_name") or "")
        name = f"{first} {last}".strip()
        return name or None

    async def list_attendance_for_parent(
        parent_id: str, *, limit: int = 50, offset: int = 0
    ) -> tuple[list[dict[str, Any]], int]:
        academy_id = current_academy_id()  # request-time tenant (C4)
        students = await _parent_students(parent_id)
        by_id = {str(s.get("student_id") or s["_id"]): s for s in students}
        if not by_id:
            return [], 0
        query = {"academy_id": academy_id, "student_id": {"$in": list(by_id)}}
        total = await db["attendance"].count_documents(query)
        cursor = db["attendance"].find(query).sort([("marked_at", -1)]).skip(offset).limit(limit)
        attendance_rows = [doc async for doc in cursor]

        # Batch-fetch all sessions referenced in this page
        session_ids = list(
            {str(row["session_id"]) for row in attendance_rows if row.get("session_id")}
        )
        sessions_map: dict[str, Any] = {}
        if session_ids:
            async for sdoc in db["sessions"].find(
                {"academy_id": academy_id, "session_id": {"$in": session_ids}}
            ):
                sessions_map[str(sdoc.get("session_id") or sdoc["_id"])] = sdoc

        # Batch-fetch all coaches up-front to avoid N serial DB round-trips in the loop.
        unique_coach_ids = list(
            {
                str(a.get("marked_by") or a.get("coach_id"))
                for a in attendance_rows
                if a.get("marked_by") or a.get("coach_id")
            }
        )
        coach_cache: dict[str, str | None] = {cid: None for cid in unique_coach_ids}
        if unique_coach_ids:
            async for user in db["users"].find(
                {
                    "academy_id": academy_id,
                    "$or": [
                        {"user_id": {"$in": unique_coach_ids}},
                        {"firebase_uid": {"$in": unique_coach_ids}},
                    ],
                }
            ):
                uid = str(user.get("user_id") or user.get("firebase_uid") or "")
                if uid not in coach_cache:
                    continue
                for field in ("full_name", "display_name", "name"):
                    if user.get(field):
                        coach_cache[uid] = str(user[field])
                        break
                else:
                    name = f"{user.get('first_name', '')} {user.get('last_name', '')}".strip()
                    coach_cache[uid] = name or None

        rows: list[dict[str, Any]] = []
        for attendance in attendance_rows:
            student_id = str(attendance["student_id"])
            session = sessions_map.get(str(attendance["session_id"]))
            coach_id = str(attendance.get("marked_by") or attendance.get("coach_id") or "")
            coach_name = coach_cache.get(coach_id)
            rows.append(
                {
                    "attendance_id": str(attendance["attendance_id"]),
                    "student_id": student_id,
                    "student_name": str(
                        by_id.get(student_id, {}).get("full_name") or "Unnamed student"
                    ),
                    "session_id": str(attendance["session_id"]),
                    "session_title": str((session or {}).get("title") or "Session"),
                    "status": str(attendance["status"]),
                    "previous_status": (
                        str(attendance["previous_status"])
                        if attendance.get("previous_status")
                        else None
                    ),
                    "marked_at": attendance["marked_at"],
                    "coach_name": coach_name,
                }
            )
        return rows, total

    async def list_progress_for_parent(
        parent_id: str, *, limit: int = 50, offset: int = 0, student_id: str | None = None
    ) -> tuple[list[dict[str, Any]], int]:
        academy_id = current_academy_id()  # request-time tenant (C4)
        students = await _parent_students(parent_id)
        by_id = {str(s.get("student_id") or s["_id"]): s for s in students}
        # One child's notes (the Progress tab). A child outside this family
        # reads as empty, never as another family's notes.
        if student_id is not None:
            by_id = {student_id: by_id[student_id]} if student_id in by_id else {}
        if not by_id:
            return [], 0
        query = {"academy_id": academy_id, "student_id": {"$in": list(by_id)}}
        # Coach notes default to private; a parent sees only the ones the
        # coach explicitly shared. Legacy docs without the field are private
        # (migration 0167 backfills them), so an equality match is exact.
        notes_query = {**query, "visibility": "shared"}
        total_notes = await db["progress_notes"].count_documents(notes_query)
        total_feedback = await db["session_feedback"].count_documents(query)
        total = total_notes + total_feedback
        # Fetch ALL matching rows from both collections (no skip/limit on DB queries)
        # so we can merge and slice correctly — avoids page 2 repeating feedback items.
        note_rows = [
            doc async for doc in db["progress_notes"].find(notes_query).sort([("created_at", -1)])
        ]
        feedback_rows = [
            doc async for doc in db["session_feedback"].find(query).sort([("created_at", -1)])
        ]

        # Batch-fetch all sessions referenced in this page
        all_session_ids = list(
            {str(n["session_id"]) for n in note_rows + feedback_rows if n.get("session_id")}
        )
        sessions_map: dict[str, Any] = {}
        if all_session_ids:
            async for sdoc in db["sessions"].find(
                {"academy_id": academy_id, "session_id": {"$in": all_session_ids}}
            ):
                sessions_map[str(sdoc.get("session_id") or sdoc["_id"])] = sdoc

        coach_cache: dict[str, str | None] = {}
        rows: list[dict[str, Any]] = []

        for note in note_rows:
            student_id = str(note["student_id"])
            coach_id = note.get("coach_id")
            if coach_id not in coach_cache:
                coach_cache[coach_id] = await _resolve_coach_name(coach_id)
            coach_name = coach_cache[coach_id]
            session_id = note.get("session_id")
            session = sessions_map.get(str(session_id)) if session_id else None
            session_title: str | None = str(session.get("title") or "Session") if session else None
            rows.append(
                {
                    "note_id": str(note.get("note_id") or note["_id"]),
                    "student_id": student_id,
                    "student_name": str(
                        by_id.get(student_id, {}).get("full_name") or "Unnamed student"
                    ),
                    "session_id": str(session_id) if session_id else None,
                    "session_title": session_title,
                    "coach_id": coach_id,
                    "coach_name": coach_name,
                    "body": str(note.get("body") or note.get("note") or ""),
                    "created_at": note.get("created_at") or datetime.now(UTC),
                    "note_type": "progress_note",
                }
            )

        for fb in feedback_rows:
            student_id = str(fb["student_id"])
            coach_id = fb.get("coach_id")
            if coach_id not in coach_cache:
                coach_cache[coach_id] = await _resolve_coach_name(coach_id)
            coach_name = coach_cache[coach_id]
            session_id = fb.get("session_id")
            session = sessions_map.get(str(session_id)) if session_id else None
            session_title = str(session.get("title") or "Session") if session else None
            rows.append(
                {
                    "note_id": str(fb.get("feedback_id") or fb["_id"]),
                    "student_id": student_id,
                    "student_name": str(
                        by_id.get(student_id, {}).get("full_name") or "Unnamed student"
                    ),
                    "session_id": str(session_id) if session_id else None,
                    "session_title": session_title,
                    "coach_id": coach_id,
                    "coach_name": coach_name,
                    "body": str(fb.get("body") or ""),
                    "created_at": fb.get("created_at") or datetime.now(UTC),
                    "note_type": "feedback",
                    "rating": fb.get("rating"),
                }
            )

        # Re-sort blended results by created_at descending, then slice for the requested page
        rows.sort(key=lambda r: r["created_at"], reverse=True)
        page = rows[offset : offset + limit]
        return page, total

    # #932: both reads key on every id the parent answers to (identity's
    # per-field alias lookup), inside the tenant-scoped ledger.
    _list_parent_invoices = ListParentInvoices(identity=users_query, ledger=billing_ledger_repo)
    _get_parent_invoice = GetParentInvoice(identity=users_query, ledger=billing_ledger_repo)

    async def _parent_display_name(parent_id: str) -> str | None:
        user = await users_query.get_by_id(parent_id)
        return ((user.display_name or "").strip() or None) if user else None

    async def list_invoices_for_parent(parent_id: str):
        return await _list_parent_invoices.execute(parent_id)

    async def get_invoice_for_parent(*, parent_id: str, invoice_id: str):
        detail = await _get_parent_invoice.execute(parent_id=parent_id, invoice_id=invoice_id)
        if detail is None:
            return None
        return {"invoice": detail.invoice, "lines": detail.lines}

    def _validate_checkout_redirect_urls(*urls: str) -> None:
        # Static env-var origins PLUS the request's resolved tenant origins
        # (rebuilt from stored slug/verified domains, never the raw Host), so a
        # newly onboarded academy can check out on its own host without a
        # CORS_ORIGINS edit.
        _tenant_origins = current_tenant_origins()
        _allowed = (*settings.cors_allowed_origins(), *_tenant_origins)
        for url in urls:
            try:
                validate_redirect_url(url, allowed_origins=_allowed)
            except InvalidRedirectUrl:
                if not _tenant_origins:
                    # Resolvable host but no derivable origins — typically an
                    # unverified custom_domain. Ops needs to see this: the
                    # tenant is browsable but cannot pay.
                    log.info(
                        "checkout_redirect_rejected_without_tenant_origins url=%s",
                        url,
                    )
                raise

    async def _enrollment_is_active(enrollment_id: str) -> bool:
        # Enrollment lifecycle (issue #651): only "active" enrollments may be
        # placed on autopay. Documents without a status predate the lifecycle
        # fields and are treated as active so legacy rows keep working.
        doc = await db["enrollments"].find_one(
            {"academy_id": current_academy_id(), "enrollment_id": enrollment_id}
        )
        if doc is None:
            return False
        return str(doc.get("status") or "active") == "active"

    async def start_invoice_payment_for_parent(
        *,
        parent_id: str,
        invoice_id: str,
        success_url: str,
        cancel_url: str,
        enroll_autopay: bool = False,
        bundle_student_balance: bool = False,
    ):
        _validate_checkout_redirect_urls(success_url, cancel_url)
        # Tenant-scoped fetch first, then ownership against every id the
        # parent answers to: the same set the list/detail reads show (#932).
        invoice = await billing_ledger_repo.get_invoice(invoice_id)
        if invoice is None or not await parent_owns_invoice(users_query, parent_id, invoice):
            return None
        if invoice.status not in {"open", "partially_paid"} or invoice.balance_due_cents <= 0:
            raise ValueError("invoice is not payable")
        if enroll_autopay and invoice.enrollment_id:
            # Server-side backstop for the opt-in checkbox (issue #651): the
            # final invoice of a cancelled/withdrawn/paused enrollment is still
            # payable, but there is nothing to enrol in autopay any more.
            # Silently drop the flag rather than reject the payment.
            if not await _enrollment_is_active(invoice.enrollment_id):
                log.info(
                    "invoice_payment_autopay_optin_ignored invoice=%s enrollment=%s "
                    "reason=enrollment_not_active",
                    invoice_id,
                    invoice.enrollment_id,
                )
                enroll_autopay = False
        invoice_stripe = stripe if hasattr(stripe, "create_invoice_checkout_session") else None
        # EVERY checkout return carries a checkout_session_id (issue #635):
        # webhooks are processed on a 60s tick, so without it the parent lands
        # back on a still-PENDING invoice with no way to tell that settlement
        # is in flight. Opted-in payments additionally use it to pick up
        # autopay activation. Stripe substitutes the id at redirect time.
        redirect_success_url = _success_url_with_checkout_session_placeholder(success_url)
        result = await SendInvoice(
            ledger=billing_ledger_repo,
            stripe=invoice_stripe,
            email=None,
            connected_accounts=connected_accounts_repo,
            settings=billing_settings_repo,
            success_url=redirect_success_url,
            cancel_url=cancel_url,
        ).execute(
            invoice_id,
            enroll_autopay=enroll_autopay,
            bundle_student_balance=bundle_student_balance,
        )
        if not result.checkout_url:
            # Still 409, but now with a machine-readable code and the concrete
            # reason SendInvoice recorded (issue #426) instead of a bare string.
            raise InvoicePayLinkUnavailable(
                "invoice payment link unavailable",
                reason=result.checkout_failure_code,
            )
        return {
            "invoice_id": result.invoice.invoice_id,
            "checkout_url": result.checkout_url,
        }

    async def start_balance_payment_for_parent(
        *,
        parent_id: str,
        success_url: str,
        cancel_url: str,
        enroll_autopay: bool = False,
    ):
        academy_id = current_academy_id()  # request-time tenant (C4)
        _validate_checkout_redirect_urls(success_url, cancel_url)
        # Same alias-aware set the home banner and invoice list show (#932),
        # so the Pay button never offers money no pay path can take.
        all_invoices = await _list_parent_invoices.execute(parent_id)
        payable = [
            inv
            for inv in all_invoices
            if inv.status in {"open", "partially_paid"} and inv.balance_due_cents > 0
        ]
        if not payable:
            raise ValueError("no payable invoices")
        if len(payable) == 1:
            result = await start_invoice_payment_for_parent(
                parent_id=parent_id,
                invoice_id=payable[0].invoice_id,
                success_url=success_url,
                cancel_url=cancel_url,
                enroll_autopay=enroll_autopay,
            )
            if result is None:
                raise ValueError("invoice not found")
            return {"redirect_url": result["checkout_url"]}
        invoice_stripe = stripe if hasattr(stripe, "create_invoice_checkout_session") else None
        if invoice_stripe is None:
            # No Stripe wiring at all — nothing is broken, this academy just
            # does not collect online. Same 409, no failure recorded.
            raise InvoicePayLinkUnavailable("balance payment unavailable")
        # One routing rule (billing/application/charge_route.py): the house
        # academy charges on the platform; any other academy needs a
        # charge-ready connected account or the pay link is refused.
        route = await resolve_charge_route(
            connected_accounts=connected_accounts_repo,
            settings=billing_settings_repo,
            context=f"start_balance_payment parent={parent_id}",
        )
        if route.refused:
            # Same split as SendInvoice (issue #426): an academy with no
            # Connect account at all has simply never onboarded online
            # payments — nothing is broken, so record nothing. An account
            # that EXISTS but cannot charge is a real, operator-visible
            # failure.
            account_exists = route.kind != "no_account"
            if account_exists:
                log.error(
                    "start_balance_payment: refusing pay link parent=%s invoice_count=%d "
                    "— connected account not ready",
                    parent_id,
                    len(payable),
                )
                await record_checkout_mint_failure(
                    billing_ledger_repo,
                    invoices=payable,
                    failure_code=CHECKOUT_FAILURE_ACCOUNT_NOT_READY,
                    failure_message=(
                        route.refusal_message
                        if route.kind == "account_platform_liable" and route.refusal_message
                        else "Academy Stripe connected account exists but is not ready for "
                        "charges, and platform-charge fallback is off."
                    ),
                )
            raise InvoicePayLinkUnavailable(
                "balance payment unavailable",
                reason=(CHECKOUT_FAILURE_ACCOUNT_NOT_READY if account_exists else None),
            )
        currencies = {inv.currency for inv in payable}
        if len(currencies) != 1:
            raise ValueError("cannot pay invoices with mixed currencies in one checkout")
        currency = next(iter(currencies))
        total_cents = sum(inv.balance_due_cents for inv in payable)
        invoice_ids_sorted = sorted(inv.invoice_id for inv in payable)
        invoice_ids = ",".join(invoice_ids_sorted)
        # Deterministic idempotency key so retries/re-clicks for the same unpaid
        # invoice set reuse one Stripe Checkout session instead of creating
        # duplicate collection attempts.
        fingerprint = hashlib.sha256(f"{academy_id}:{parent_id}:{invoice_ids}".encode()).hexdigest()
        # Autopay opt-in kwargs are only passed when requested so the plain
        # balance-payment gateway call stays byte-identical. The opt-in
        # idempotency key is distinct: an earlier one-time balance session must
        # not be replayed without the saved-payment-method params.
        idempotency_key = f"balance-payment:{fingerprint}"
        autopay_kwargs: dict[str, Any] = {}
        if enroll_autopay:
            # Issue #651: only ACTIVE enrollments may be put on autopay — a
            # cancelled/paused enrollment's final invoice must not re-arm it.
            active_ids = sorted(
                {
                    inv.enrollment_id
                    for inv in payable
                    if inv.enrollment_id and await _enrollment_is_active(inv.enrollment_id)
                }
            )
            idempotency_key = f"{idempotency_key}:autopay-optin"
            autopay_kwargs = {
                "save_payment_method_for_autopay": True,
                "autopay_enrollment_ids": active_ids,
            }
        # Roadmap L9b: the academy's platform application fee (0 by default).
        fee_cents = route.application_fee_cents(total_cents)
        idempotency_key = idempotency_key_with_fee(idempotency_key, fee_cents)
        # House: unchanged key. A direct charge scopes it to the academy account.
        idempotency_key = route.idempotency_key(idempotency_key)
        # One key per attempt, same as SendInvoice: a fixed key replays the
        # first (possibly dead) session for 24h.
        idempotency_key = f"{idempotency_key}:attempt-{new_ulid()}"
        # Same reasoning as the single-invoice path (issue #635): every return
        # needs a checkout_session_id so the settlement poll can run, and the
        # opted-in case also picks up autopay activation from it.
        redirect_success_url = _success_url_with_checkout_session_placeholder(success_url)
        try:
            checkout_session_id, url = await invoice_stripe.create_invoice_checkout_session(
                invoice_id=f"balance-{parent_id[:8]}",
                amount_cents=total_cents,
                currency=currency,
                success_url=redirect_success_url,
                cancel_url=cancel_url,
                metadata={
                    "academy_id": academy_id,
                    "parent_id": parent_id,
                    "invoice_ids": invoice_ids,
                    "source": "invoice_balance",
                    "type": "balance_payment",
                },
                idempotency_key=idempotency_key,
                # House: platform. Otherwise a DIRECT charge on the academy's
                # own connected account.
                **route.on_account_kwargs(),
                **autopay_kwargs,
                **application_fee_kwargs(fee_cents),
            )
        except Exception as exc:
            # Loud, and recorded per invoice (issue #426) — this is the parent
            # portal's primary payment CTA, so a broken gateway here is exactly
            # the outage signal an operator needs the same day.
            log.error(
                "start_balance_payment: checkout creation FAILED parent=%s invoice_count=%d "
                "idempotency_key=%s err=%s",
                parent_id,
                len(payable),
                idempotency_key,
                exc,
                exc_info=True,
            )
            await record_checkout_mint_failure(
                billing_ledger_repo,
                invoices=payable,
                failure_code=CHECKOUT_FAILURE_STRIPE_ERROR,
                failure_message=str(exc),
            )
            raise InvoicePayLinkUnavailable(
                "balance payment unavailable",
                reason=CHECKOUT_FAILURE_STRIPE_ERROR,
            ) from exc
        # Same hold SendInvoice places (#434): autopay and the pay-first expiry
        # stand off while the parent may still pay. The webhook releases every
        # invoice in ``invoice_ids``.
        now = datetime.now(UTC)
        for invoice_id in invoice_ids_sorted:
            try:
                invoice = await billing_ledger_repo.get_invoice(invoice_id)
                if invoice is not None:
                    await billing_ledger_repo.save_invoice(
                        place_checkout_hold(
                            invoice, checkout_session_id=checkout_session_id, now=now
                        )
                    )
            except Exception:
                log.error(
                    "start_balance_payment: FAILED to hold invoice=%s for checkout "
                    "session=%s; autopay may double-charge it",
                    invoice_id,
                    checkout_session_id,
                    exc_info=True,
                )
        return {"redirect_url": url}

    async def quote_enrollment(
        *,
        parent_id: str,
        session_id: str,
        student_id: str | None = None,
    ):
        """Price a parent's enrollment from *now*, and only from now.

        There is deliberately no caller-chosen billing start here. Since #731
        checkout consumes and charges the snapshot this quote minted, so any
        lever a parent could pull to move ``billing_start_at`` forward is a
        lever on their own price: a start date late in the month excludes the
        classes before it (``BEFORE_BILLING_START`` in
        ``FirstMonthProrationPolicy.quote``), mints a near-zero OPEN snapshot,
        and checkout would then charge that figure while the enrollment went
        ahead at full value. Pricing from the server clock — the same instant
        checkout falls back to — keeps a review-step quote from ever being
        lower than what the server would charge on its own. Admins still get
        a start date on their own quote path, which is trusted and audited.
        """
        if student_id:
            students = await _parent_students(parent_id)
            owned = {str(s.get("student_id") or s["_id"]) for s in students}
            if student_id not in owned:
                raise SessionNotFound("student not found", student_id=student_id)
        return await quote_enrollment_uc.execute(
            QuoteEnrollmentCommand(
                session_id=session_id,
                # Same seam checkout prices against — identical in production
                # (the default clock IS `datetime.now(UTC)`), but it keeps the
                # quote the review step shows and the quote checkout consumes
                # on one clock for the tests that pin it.
                billing_start_at=clock(),
                calculated_by=parent_id,
                parent_id=parent_id,
                student_id=student_id,
            )
        )

    async def start_checkout_for_application(
        *,
        parent_id: str,
        application_id: str,
        success_url: str,
        cancel_url: str,
        snapshot_id: str | None = None,
    ):
        """`snapshot_id` is the quote the review step actually SHOWED (#731).

        When the client hands it back, that snapshot is what gets consumed and
        charged — the parent pays the figure they read. Omitting it keeps the
        pre-#731 behaviour (quote now, consume what we just minted) so an older
        cached bundle still checks out.
        """
        _validate_checkout_redirect_urls(success_url, cancel_url)
        app = await get_status.execute(application_id, caller_user_id=parent_id)
        # Refuse a checkout this application can never legally complete, and
        # refuse it BEFORE any side effect. Everything below mints a quote
        # snapshot, a Stripe Checkout Session and a pending Payment before the
        # CHECKOUT_PENDING transition at the end gets to reject the status —
        # so without this guard a retry from, say, terminal CHECKOUT_EXPIRED
        # leaves a burnt quote and a dangling pending Payment row behind every
        # single time, on top of the 409 the parent already sees.
        if app.status not in _CHECKOUT_STARTABLE_STATUSES or app.is_expired(clock()):
            # An expired DRAFT/CHECKOUT_PENDING is still nominally in a
            # "startable" status, but the TTL means the parent's seat hold and
            # quoted price are stale (issue #537) — reject it the same way as
            # a terminal status, before any Stripe/Payment side effect below.
            raise ApplicationNotEditable(
                "illegal application transition",
                from_status=app.status,
                to_status="CHECKOUT_PENDING",
            )
        # Stop new registrations from landing incomplete (issue #380). This
        # runs BEFORE the paid/zero-amount branch below — the $0 path skips
        # Stripe entirely and jumps straight to PENDING_APPROVAL, so a guard
        # placed after that branch would let free registrations through with
        # missing safety details.
        missing_fields = [
            field
            for field, value in (
                ("date_of_birth", app.child_profile.date_of_birth),
                ("emergency_contact_name", app.child_profile.emergency_contact_name),
                ("emergency_contact_phone", app.child_profile.emergency_contact_phone),
                ("parent_phone", app.parent_profile.phone),
            )
            if not value.strip()
        ]
        if missing_fields:
            # `missing` rides along in DomainError.details so the wizard can
            # send the parent back to the step that owns the field instead of
            # stranding them on the review screen with a raw field name.
            raise IncompleteApplication(
                f"Application is missing required details: {', '.join(missing_fields)}",
                missing=missing_fields,
            )
        if not app.selected_session_id:
            raise MissingSelectedSession(
                "application must have a selected session",
                application_id=application_id,
            )
        catalog = await list_available_sessions.execute()
        selected = next(
            (session for session in catalog if session.session_id == app.selected_session_id),
            None,
        )
        if selected is None:
            raise SessionNotFound(
                "selected session is not available for checkout",
                session_id=app.selected_session_id,
            )
        # The review step already priced this enrollment and showed the parent
        # the result — amount, class count, and the quote's own expiry. Charge
        # THAT snapshot. Re-quoting here mints an independent one whose amount
        # can legitimately differ (a class crossed the two-hour cutoff while
        # the parent filled the form in, a date was cancelled, the session was
        # repriced), so the parent was charged a figure they never saw while
        # the displayed snapshot stayed OPEN forever, consumed by nobody (#731).
        quote_already_consumed = False
        if snapshot_id:
            quote = await payments_repo.consume_quote_snapshot(
                snapshot_id,
                parent_id=parent_id,
                session_id=selected.session_id,
            )
            if quote is None:
                # Expired, already burnt by a concurrent attempt, or not this
                # parent's quote for this session. Refuse instead of quietly
                # charging a fresh figure: the wizard re-quotes, re-renders the
                # review step, and the next attempt consumes the snapshot the
                # parent has actually read. Deliberately no replacement quote
                # is minted here — that would leave another OPEN row nobody
                # consumes, which is the very leak this fix closes.
                raise QuoteExpired(
                    "quote expired before checkout could start; please retry",
                    snapshot_id=snapshot_id,
                    application_id=application_id,
                )
            quote_already_consumed = True
        else:
            quote = await quote_enrollment_uc.execute(
                QuoteEnrollmentCommand(
                    session_id=selected.session_id,
                    billing_start_at=clock(),
                    calculated_by=parent_id,
                    parent_id=parent_id,
                )
            )
        if quote.final_amount_cents <= 0:
            # No billable classes remain this month, so there is nothing to
            # charge — Stripe rejects zero-amount Checkout Sessions. Skip
            # payment and move the application straight to admin review;
            # regular monthly billing starts next month.
            #
            # Persist which period was quoted $0 so admin approval can stamp
            # skip_periods on the enrollment — otherwise the monthly billing
            # generator has no proration signal at all (enrollment docs never
            # carry billing_start_at/created_at) and would charge full tuition
            # for this period once the enrollment exists.
            # Reuse the quote's own label instead of re-deriving one from a
            # fresh UTC now(): the quote's period is built in the session's
            # timezone, so a UTC label disagrees with it (and with the monthly
            # generator's skip_periods comparison) for the several evening
            # hours before local month-end (#541).
            zero_quote_period = quote.billing_period_label
            await apps_repo.save(app.model_copy(update={"zero_quote_period": zero_quote_period}))
            if quote.snapshot_id and not quote_already_consumed:
                consumed = await payments_repo.consume_quote_snapshot(quote.snapshot_id)
                if consumed is None:
                    # The snapshot expired (or a concurrent request burnt it)
                    # between quoting and consuming. Refuse the transition so
                    # the parent re-quotes rather than enrolling against an
                    # audit snapshot stamped EXPIRED (issue #530).
                    raise QuoteExpired(
                        "quote expired before checkout could start; please retry",
                        snapshot_id=quote.snapshot_id,
                        application_id=application_id,
                    )
            await transition.execute(app.application_id, "CHECKOUT_PENDING")
            await transition.execute(app.application_id, "PENDING_APPROVAL")
            return StartCheckoutResult(
                payment_id="",
                checkout_session_id="",
                redirect_url=success_url,
            )
        # Consume the snapshot BEFORE minting the Stripe Checkout Session:
        # consume() is the TTL gate, so running it first guarantees no
        # session (with the quote's amount frozen into it) can exist for a
        # snapshot that was already expired or burnt. If consume refuses,
        # nothing has been created yet and the parent simply re-quotes.
        # (If the Stripe call below then fails, the snapshot stays CONSUMED
        # and a retry mints a fresh quote — the pre-existing behaviour.)
        # A client-supplied snapshot was already consumed above, for the same
        # reason and with the same TTL gate.
        if quote.snapshot_id and not quote_already_consumed:
            consumed = await payments_repo.consume_quote_snapshot(quote.snapshot_id)
            if consumed is None:
                raise QuoteExpired(
                    "quote expired before checkout could start; please retry",
                    snapshot_id=quote.snapshot_id,
                    application_id=application_id,
                )
        result = await start_checkout.execute(
            StartCheckoutCommand(
                parent_id=parent_id,
                session_id=selected.session_id,
                amount_cents=quote.final_amount_cents,
                calculation_snapshot_id=quote.snapshot_id,
                success_url=success_url,
                cancel_url=cancel_url,
            )
        )
        # From here to the transition below there is a PAYABLE Stripe session
        # and a pending ledger_payments row that NO application references yet
        # — the transition is what stamps the claim, so it cannot run first
        # (it consumes both ids). Every raise in this window therefore has to
        # unwind the attempt itself, or the parent can still pay a session
        # nothing points back at: `checkout.session.completed` resolves the
        # payment by checkout_session_id and marks it succeeded, then
        # `execute_for_payment` looks the application up by payment_id, finds
        # None and returns silently. Money taken, application stuck, no alert,
        # and there is no sweeper (issue #590).
        #
        # The window is genuinely reachable: the transition's own
        # `_assert_child_not_enrolled` runs BEFORE its CAS (ambiguous
        # same-name registration, or an enrollment that appeared since the
        # last child-profile patch), the composition's status guard above is
        # a TOCTOU read, and the transition's re-read can raise
        # ApplicationNotFound or any Mongo error.
        try:
            await transition.execute(
                app.application_id,
                "CHECKOUT_PENDING",
                stripe_checkout_session_id=result.checkout_session_id,
                payment_id=result.payment_id,
            )
        except Exception:
            try:
                # Same instance the transition itself retires with, and it can
                # run over ids the transition already touched on TWO paths:
                #
                #  * lost CAS — the transition retires the attempt it just
                #    minted and THEN raises ApplicationNotEditable, so this is
                #    a second retirement of the SAME ids. Harmless by
                #    construction: _expire_session swallows Stripe's "already
                #    expired" refusal, and retire_checkout_attempt no-ops on a
                #    payment that is no longer `pending`.
                #
                #  * post-commit — on the re-stamp path _restamp_checkout
                #    retires the OLD attempt AFTER its CAS has committed, and
                #    that call is not exception-guarded (only the Stripe expire
                #    inside it is; _payments.get/save are not). A Mongo error
                #    there raises with the new ids already stamped, so this
                #    compensation retires the session the application NOW
                #    points at. Accepted: no money is at risk, because execute
                #    raised and the caller therefore never receives
                #    `redirect_url` — the parent is never sent to that session.
                #    And it self-heals: the application is left
                #    CHECKOUT_PENDING, which is in _CHECKOUT_STARTABLE_STATUSES,
                #    so the next start re-stamps it with a fresh session. The
                #    composition cannot tell "committed" from "did not commit"
                #    here, and guessing the other way leaks a payable orphan —
                #    the bug this whole block exists to close.
                await checkout_retirement.retire_checkout_attempt(
                    checkout_session_id=result.checkout_session_id,
                    payment_id=result.payment_id,
                )
            except Exception:
                # Never let the compensation's own failure mask the error the
                # wizard is supposed to render — but never let it pass unseen
                # either, since what it leaks is a payable session.
                log.exception(
                    "checkout compensation failed: session %s / payment %s may still be "
                    "payable for application %s",
                    result.checkout_session_id,
                    result.payment_id,
                    app.application_id,
                )
            raise
        return result

    async def start_autopay_for_enrollment(
        *,
        parent_id: str,
        enrollment_id: str,
        success_url: str,
        cancel_url: str,
    ):
        academy_id = current_academy_id()  # request-time tenant (C4)
        _validate_checkout_redirect_urls(success_url, cancel_url)
        enrollment = await db["enrollments"].find_one(
            {"academy_id": academy_id, "enrollment_id": enrollment_id}
        )
        if not enrollment:
            raise SessionNotFound("enrollment not found", enrollment_id=enrollment_id)
        student = await db["students"].find_one(
            {"academy_id": academy_id, "student_id": enrollment.get("student_id")}
        )
        if (
            not student
            or str(student.get("parent_id") or student.get("parent_user_id")) != parent_id
        ):
            raise SessionNotFound("enrollment not found", enrollment_id=enrollment_id)
        enrollment_status = str(enrollment.get("status") or "active")
        if enrollment_status != "active":
            # Same 409 shape as a non-payable invoice (ValueError -> 409 in the
            # route). A paused/cancelled/withdrawn enrollment has had its
            # autopay moved to paused/disabled by the lifecycle sync; letting
            # the parent re-enable it here would silently undo that.
            raise ValueError(f"enrollment is not active (status={enrollment_status})")
        session = await sessions_query.get(str(enrollment["session_id"]))
        if session is None:
            raise SessionNotFound("session not found", session_id=str(enrollment["session_id"]))
        session_doc = await db["sessions"].find_one(
            {"academy_id": academy_id, "session_id": session.session_id}
        )
        # The fee the first autopay charge will collect: the next monthly
        # invoice, i.e. the billing month after the current one on the
        # session's own clock (the month the checkout quote calls "Starting
        # next month"). Read through the same month-aware fee every charge path
        # uses, so a scheduled plan price change is reflected here too.
        amount_cents = await _next_autopay_fee_cents(
            academy_id, session_doc or {}, session.timezone
        )
        if amount_cents <= 0:
            # An unpriced class reads $0, exactly as checkout reads it (a $0
            # quote skips payment): there is no monthly charge to automate.
            # 409 with its own code so the parent portal can say why.
            raise AutopayClassUnpriced(
                "this class has no monthly fee, so there is nothing to put on autopay"
            )
        result = await start_subscription_checkout.execute(
            StartSubscriptionCheckoutCommand(
                parent_id=parent_id,
                enrollment_id=enrollment_id,
                session_id=session.session_id,
                amount_cents=amount_cents,
                success_url=success_url,
                cancel_url=cancel_url,
            )
        )
        # Do NOT stamp subscription_id / subscription_status here. Autopay setup
        # no longer writes a `subscriptions` document (removed in #266): the setup
        # runs in Stripe "setup" mode and completion is tracked on
        # student_billing_enrollments.autopay_enrollment_status via
        # CompleteAutopaySetup. Writing result.subscription_id would leave the
        # enrollment pointing at a nonexistent doc, and "incomplete" would never
        # be cleared — producing permanent dangling/stuck state on every setup.
        await db["enrollments"].update_one(
            {"academy_id": academy_id, "enrollment_id": enrollment_id},
            {
                "$set": {
                    "payment_mode": "monthly",
                    "updated_at": datetime.now(UTC),
                }
            },
        )
        return result

    async def open_billing_portal(*, parent_id: str, return_url: str):
        _validate_checkout_redirect_urls(return_url)
        # Request-time tenant (C4): re-scoping to the boot academy here would
        # look up another tenant's Stripe customer in multi-academy mode.
        with tenant_scope(request_academy_id()):
            customer_doc = await parent_customers_repo.get_academy_customer(parent_id=parent_id)
        customer_doc = customer_doc or {}
        result = await create_portal.execute(
            CreateCustomerPortalSessionCommand(
                parent_id=parent_id,
                return_url=return_url,
                stripe_customer_id=str(customer_doc.get("stripe_customer_id") or "") or None,
                # A direct-charge customer lives on the academy's account.
                stripe_account_id=stored_stripe_account(customer_doc),
            )
        )
        return result.model_dump()

    async def get_checkout_status(
        *,
        parent_id: str,
        checkout_session_id: str,
        source: str | None = None,
        actor_id: str | None = None,
        ip: str | None = None,
        user_agent: str | None = None,
    ):
        result = await checkout_status.execute(
            checkout_session_id,
            parent_id=parent_id,
            consent_context=AutopayConsentCaptureContext(
                source=source or "unknown",
                actor_id=actor_id,
                ip=ip,
                user_agent=user_agent,
            ),
        )
        return result.model_dump()

    async def get_registration_waiver():
        return await waivers_repo.get_active()

    async def get_registration_waivers(session_id: str | None = None) -> tuple[list[Waiver], bool]:
        return (
            await waivers_repo.list_required(session_id),
            await waivers_repo.has_program_scoped_waivers(),
        )

    async def get_academy_info(*, academy_id: str) -> dict[str, Any]:
        # Settings overhaul Phase 1 Lane C: the parent shell hides disabled
        # self-service actions rather than only disabling them, so the
        # switches ride along on the same academy payload it already loads.
        policy = await self_service_policies_repo.get_or_default()
        doc = await db["academies"].find_one({"academy_id": academy_id})
        # Free trial requests reuse the Public page "Accept free trial
        # requests" toggle rather than a duplicate switch (see release note).
        trials_open = PublicPageSettings.from_stored((doc or {}).get(PUBLIC_PAGE_FIELD)).trials_open
        self_service = {
            "can_report_absence": policy.can_report_absence,
            "can_request_makeup": policy.can_request_makeup,
            "can_request_pause": policy.can_request_pause,
            "can_request_cancel": policy.can_request_cancel,
            "can_claim_waitlist_offer": policy.can_claim_waitlist_offer,
            "can_request_trial": trials_open,
            "dropoff_checkin_enabled": policy.dropoff_checkin_enabled,
        }
        if not doc:
            return {
                "display_name": "Academy",
                "timezone": None,
                "contact_email": None,
                "contact_phone": None,
                "hours_text": None,
                "address": None,
                "logo_url": None,
                "brand_color": None,
                "self_service": self_service,
                "payment_instructions": policy.payment_instructions or None,
                "schedule_published_through": policy.schedule_published_through,
            }
        return {
            "display_name": str(doc.get("display_name") or "Academy"),
            "timezone": doc.get("timezone"),
            "contact_email": doc.get("contact_email"),
            "contact_phone": doc.get("contact_phone"),
            "hours_text": doc.get("hours_text"),
            "address": doc.get("address"),
            "logo_url": doc.get("logo_url"),
            "brand_color": doc.get("brand_color"),
            "self_service": self_service,
            "payment_instructions": policy.payment_instructions or None,
            "schedule_published_through": policy.schedule_published_through,
        }

    async def get_child_schedule(
        *,
        parent_id: str,
        student_id: str,
        frm: date | None = None,
        to: date | None = None,
        limit: int = 50,
        offset: int = 0,
        include_started_within: timedelta = timedelta(0),
    ):
        return await get_child_schedule_uc.execute(
            parent_id,
            student_id,
            frm=frm,
            to=to,
            limit=limit,
            offset=offset,
            include_started_within=include_started_within,
        )

    async def resolve_assigned_classes(occurrence_ids: list[str]) -> dict[str, dict[str, Any]]:
        """Class facts behind approved make-up / trial ids (issue #1038).

        Tenant comes from the request (never a boot-time default); the
        timezone is the academy's own so the client can render academy-local
        date/time without guessing an offset.
        """
        resolved = await resolve_assigned_occurrences_uc.execute(occurrence_ids)
        if not resolved:
            return {}
        timezone_name = await academy_timezone_lookup(db)(current_academy_id())
        return {
            occurrence_id: {**details.model_dump(), "timezone": timezone_name}
            for occurrence_id, details in resolved.items()
        }

    async def get_parent_home(*, parent_id: str) -> dict[str, Any]:
        """Everything the kid-first Home screen needs, in one read.

        Fan-out is deliberately per child and deliberately forgiving: one
        child's schedule or skill feed failing must degrade that card only,
        never 500 the page (decision 11). The month window is the academy's
        month, not UTC's and not the device's (decision 3).
        """
        academy_id = current_academy_id()  # request-time tenant (C4)
        academy = await get_academy_info(academy_id=academy_id)
        timezone_name = str(academy.get("timezone") or "").strip() or "UTC"
        now = clock()
        start_utc, end_utc, month_label, timezone_name = _academy_month_window(now, timezone_name)

        children = await list_children_for_parent(parent_id)
        student_ids = [str(child["student_id"]) for child in children]

        if not student_ids:
            return {
                "children": [],
                "balance": await _parent_home_balance(parent_id),
                "month_label": month_label,
                "timezone": timezone_name,
            }

        # Next session per child. `frm` is today on the ACADEMY clock so a
        # class earlier today is still inside the window the use case scans;
        # the `start_at >= now` filter below is what actually makes it "next".
        local_today = now.astimezone(_resolve_zone(timezone_name)).date()

        async def _next_session(student_id: str) -> dict[str, Any] | None:
            entries, _total = await get_child_schedule(
                parent_id=parent_id,
                student_id=student_id,
                frm=local_today,
                to=None,
                limit=10,
                offset=0,
            )
            for entry in entries:
                # `list_for_session_between` is the one occurrence query that
                # does NOT filter cancelled rows out, so a cancelled class
                # would otherwise be announced as the child's next session.
                if str(entry.status) == "cancelled":
                    continue
                start_at = _as_utc(entry.start_at)
                if start_at is None or start_at < now:
                    continue
                return {
                    "occurrence_id": entry.occurrence_id,
                    "session_id": entry.session_id,
                    "session_title": entry.session_title,
                    "location": entry.location,
                    "start_at": start_at,
                    "end_at": _as_utc(entry.end_at) or start_at,
                    # Always None today — see ParentHomeNextSessionView.
                    "coach_name": entry.coach_name,
                    "source": entry.source,
                    # S17: Home shows "Absent (reported)" on the next class.
                    "absence_reported": entry.absence_reported,
                    **await _next_class_family_info(entry.session_id, entry.occurrence_id),
                }
            return None

        async def _next_class_family_info(session_id: str, occurrence_id: str) -> dict[str, Any]:
            """S45: where to go, what to bring and who coaches, from the class as stored.

            Only reached for an entry ``get_child_schedule`` already proved is
            this parent's child; both reads are tenant-scoped.
            """
            session = await sessions_query.get(session_id)
            occurrence = await occurrences_query.get(occurrence_id)
            coach_id: str | None
            if occurrence is not None:
                coach_id = (
                    occurrence.substitute_coach_id
                    or occurrence.actual_coach_id
                    or occurrence.scheduled_coach_id
                )
            else:
                coach_id = getattr(session, "coach_id", None)
            return {
                "coach_name": await _resolve_coach_name(coach_id),
                "venue_address": getattr(session, "venue_address", None)
                or academy.get("address")
                or None,
                "parking_notes": getattr(session, "parking_notes", None),
                "what_to_bring": getattr(session, "what_to_bring", None),
                "arrival_minutes_before": getattr(session, "arrival_minutes_before", None),
            }

        schedule_results = await asyncio.gather(
            *(_next_session(student_id) for student_id in student_ids),
            return_exceptions=True,
        )
        next_session_by_student: dict[str, dict[str, Any] | None] = {}
        for student_id, outcome in zip(student_ids, schedule_results, strict=True):
            if isinstance(outcome, BaseException):
                log.warning(
                    "parent home: schedule leg failed for student %s",
                    student_id,
                    exc_info=outcome,
                )
                next_session_by_student[student_id] = None
            else:
                next_session_by_student[student_id] = outcome

        # Attendance is COUNTED, never paged: list_attendance_for_parent caps
        # at 50 rows and has no date filter, so folding it would silently
        # undercount a busy family (decision 13).
        attendance_by_student: dict[str, dict[str, int]] = {
            student_id: {"present": 0, "total": 0} for student_id in student_ids
        }
        attendance_cursor = db["attendance"].aggregate(
            [
                {
                    "$match": {
                        "academy_id": academy_id,
                        "student_id": {"$in": student_ids},
                        "marked_at": {"$gte": start_utc, "$lt": end_utc},
                    }
                },
                {
                    "$group": {
                        "_id": "$student_id",
                        "total": {"$sum": 1},
                        "present": {"$sum": {"$cond": [{"$eq": ["$status", "present"]}, 1, 0]}},
                    }
                },
            ]
        )
        async for group in attendance_cursor:
            student_id = str(group.get("_id") or "")
            if student_id in attendance_by_student:
                attendance_by_student[student_id] = {
                    "present": int(group.get("present") or 0),
                    "total": int(group.get("total") or 0),
                }

        milestone_by_student = await _parent_home_milestones(parent_id, student_ids)
        # S45: "Before your first class" shows until a child is first marked in class.
        attended = set(
            await db["attendance"].distinct(
                "student_id",
                {
                    "academy_id": academy_id,
                    "student_id": {"$in": student_ids},
                    "status": {"$in": ["present", "late"]},
                },
            )
        )

        return {
            "children": [
                {
                    "student_id": student_id,
                    "full_name": str(child.get("full_name") or "Unnamed student"),
                    "next_session": next_session_by_student.get(student_id),
                    "attendance_this_month": attendance_by_student[student_id],
                    "latest_milestone": milestone_by_student.get(student_id),
                    "first_class_pending": student_id not in attended,
                }
                for child, student_id in zip(children, student_ids, strict=True)
            ],
            "balance": await _parent_home_balance(parent_id),
            "month_label": month_label,
            "timezone": timezone_name,
        }

    async def _parent_home_milestones(
        parent_id: str, student_ids: list[str]
    ) -> dict[str, dict[str, Any] | None]:
        """Latest parent-visible milestone per child (decision 4, S18).

        Only a PASSED skill is a milestone, and it wins. Without one, the newer
        of the newest shared note and the skill being worked on, labelled as
        such ("note" / "working_on") so Home never calls practice a milestone.
        """
        newest_note: dict[str, dict[str, Any]] = {}

        def _absorb(rows: list[dict[str, Any]]) -> None:
            for note in rows:
                student_id = str(note.get("student_id") or "")
                if student_id in newest_note:
                    continue
                created_at = _as_utc(note.get("created_at"))
                if created_at is None:
                    continue
                newest_note[student_id] = {
                    "kind": "note",
                    "label": _milestone_label(str(note.get("body") or "")),
                    "at": created_at,
                }

        try:
            # One family-wide call. list_progress_for_parent fetches every
            # matching row internally and slices, so a generous limit is cheap
            # — and it already drops private notes (visibility != "shared").
            first_page = max(len(student_ids) * 25, 100)
            notes, total = await list_progress_for_parent(parent_id, limit=first_page, offset=0)
            _absorb(notes)
            # The page is sliced across the WHOLE family, so one busy child can
            # fill it and hide a sibling's newest note entirely. If anyone is
            # still missing and there are rows we have not seen, take the lot —
            # the underlying query already read them all.
            if total > len(notes) and any(sid not in newest_note for sid in student_ids):
                notes, _total = await list_progress_for_parent(parent_id, limit=total, offset=0)
                _absorb(notes)
        except Exception:  # pragma: no cover - defensive; one leg must not 500 Home
            log.warning("parent home: progress leg failed for parent %s", parent_id, exc_info=True)

        async def _newest_skill(student_id: str) -> dict[str, Any] | None:
            if sp_composition is None:
                return None
            updates = await sp_composition.get_recent_skill_updates.execute(student_id)
            for update in updates:
                at = _as_utc(update.updated_at)
                if at is None or update.status == "NOT_STARTED":
                    continue
                # Only a pass is a milestone; anything newer reads "Working on".
                kind = "skill" if update.status == "PASSED" else "working_on"
                return {
                    "kind": kind,
                    "label": _milestone_label(str(update.skill_name or "")),
                    "at": at,
                }
            return None

        skill_results = await asyncio.gather(
            *(_newest_skill(student_id) for student_id in student_ids),
            return_exceptions=True,
        )

        milestones: dict[str, dict[str, Any] | None] = {}
        for student_id, outcome in zip(student_ids, skill_results, strict=True):
            skill: dict[str, Any] | None
            if isinstance(outcome, BaseException):
                log.warning(
                    "parent home: skill leg failed for student %s", student_id, exc_info=outcome
                )
                skill = None
            else:
                skill = outcome
            latest_note = newest_note.get(student_id)
            candidates: list[dict[str, Any]] = [
                candidate for candidate in (latest_note, skill) if candidate and candidate["label"]
            ]
            milestones[student_id] = max(candidates, key=lambda c: c["at"]) if candidates else None
        return milestones

    async def _parent_home_balance(parent_id: str) -> dict[str, Any]:
        """Family-level money summary (decisions 5, 6 and 6b).

        ``list_invoices_for_parent`` applies no status filter, so restricting
        to what is actually payable is this method's job: the amount due is
        the ``{open, partially_paid}`` + positive-balance set the pay
        endpoints accept, so ``partially_paid`` counts and ``draft`` does not.
        ``_SETTLED_INVOICE_STATUSES`` stays for the payment-attention rule,
        where "no longer needs attention" really is "paid or void".
        """
        try:
            invoices = await list_invoices_for_parent(parent_id)
        except Exception:  # pragma: no cover - defensive
            log.warning("parent home: invoice leg failed for parent %s", parent_id, exc_info=True)
            invoices = []
        # Filter POSITIVELY on the statuses the pay endpoints accept
        # (start_invoice_payment_for_parent / start_balance_payment_for_parent
        # both gate on {open, partially_paid} AND a positive balance). A
        # `not in {paid, void}` negation would count `draft` invoices, and the
        # banner would then offer a Pay button for money no surface can take.
        unpaid = [inv for inv in invoices if invoice_is_due(inv)]  # S57: shared with Payments
        amount_due_cents = sum(int(inv.balance_due_cents) for inv in unpaid)
        due_dates = [inv.due_date for inv in unpaid if inv.due_date]
        currency = next((str(inv.currency) for inv in unpaid if inv.currency), None)

        try:
            enrollments = await list_enrollments_for_parent(parent_id)
        except Exception:  # pragma: no cover - defensive
            log.warning(
                "parent home: enrollment leg failed for parent %s", parent_id, exc_info=True
            )
            enrollments = []
        # Source 1: the autopay attempt projection. A declined attempt that
        # never minted a payment row exists ONLY here.
        payment_failed = any(
            # Issue #775: the enrollment list now carries departed rows for
            # history. They are billed by nobody, so they may not arm this
            # banner — belt-and-braces next to the None-pinned fields above.
            not row.get("departed")
            and str(row.get("last_attempt_outcome") or "") in _FAILED_ATTEMPT_OUTCOMES
            for row in enrollments
        )
        if not payment_failed:
            # Source 2: the payments-history rule ported verbatim from
            # frontend/lib/parent-home.ts findPaymentNeedingAttention.
            has_active_enrollment = any(
                str(row.get("status") or "") == "active" for row in enrollments
            )
            if has_active_enrollment:
                try:
                    payments = await list_payments_for_parent(parent_id)
                except Exception:  # pragma: no cover - defensive
                    log.warning(
                        "parent home: payment leg failed for parent %s", parent_id, exc_info=True
                    )
                    payments = []
                invoice_status_by_id = {str(inv.invoice_id): str(inv.status) for inv in invoices}
                payment_failed = any(
                    str(payment.status) in _PAYMENT_ISSUE_STATUSES
                    and invoice_status_by_id.get(str(payment.invoice_id or ""))
                    not in _SETTLED_INVOICE_STATUSES
                    for payment in payments
                )

        return {
            "amount_due_cents": amount_due_cents,
            "currency": currency or "usd",
            "due_date": min(due_dates) if due_dates else None,
            "open_invoice_count": len(unpaid),
            "payment_failed": payment_failed,
        }

    # Session-type billing enrollment. Ownership check and enrollment stamping
    # both resolve the tenant at request time (issue #532): a parent of academy
    # B must never enroll against — or leak Stripe checkout metadata for — the
    # boot academy.
    class _StudentOwnerLookup:
        async def is_owned(self, parent_id: str, student_id: str) -> bool:
            doc = await db["students"].find_one(
                {
                    "academy_id": request_academy_id(),
                    "student_id": student_id,
                    "$or": [{"parent_id": parent_id}, {"parent_user_id": parent_id}],
                }
            )
            return doc is not None

    enroll_child_uc = EnrollChildInSessionType(
        enrollments=student_billing_enrollments,
        session_types=session_types_repo,
        stripe=stripe,
        student_owner_lookup=_StudentOwnerLookup(),
        academy_id=request_academy_id,
        connected_accounts=connected_accounts_repo,
        settings=billing_settings_repo,
    )
    cancel_billing_enrollment_uc = CancelBillingEnrollment(
        enrollments=student_billing_enrollments,
        stripe=stripe,
    )

    sp_composition = compose_student_progress(db, outbox)
    curriculum_composition = compose_curriculum(db)
    # Messages inbox (UIM13) — shared comms store, per-recipient read routes.
    messages_repo = MongoMessageRepository(db)

    async def _visible_session_ids(parent_id: str) -> list[str]:
        """Sessions this parent's children are ACTIVELY enrolled in (#614).

        Resolved per request, never captured at composition time: the tenant
        comes from ``current_academy_id()`` inside the closure, and the roster
        is read live so a family that joins or leaves a class gains or loses
        that class's announcements immediately, with no backfill.

        A withdrawn family losing access to the class's past announcements is
        the intended, privacy-correct behaviour — the announcement is about a
        class they are no longer in.
        """
        academy_id = current_academy_id()  # request-time tenant (C4)
        students = await _parent_students(parent_id)
        student_ids = [str(s.get("student_id") or s["_id"]) for s in students]
        if not student_ids:
            return []
        cursor = db["enrollments"].find(
            {
                "academy_id": academy_id,
                "student_id": {"$in": student_ids},
                "status": "active",
            },
            {"session_id": 1},
        )
        return sorted({str(doc["session_id"]) async for doc in cursor if doc.get("session_id")})

    async def list_messages(parent_id: str) -> list[Message]:
        return await messages_repo.for_recipient(
            parent_id, visible_session_ids=await _visible_session_ids(parent_id)
        )

    async def mark_message_read(message_id: str, user_id: str) -> None:
        await messages_repo.mark_read(
            message_id, user_id, visible_session_ids=await _visible_session_ids(user_id)
        )

    return ParentComposition(
        start_application=start_app,
        patch_application=patch_app,
        get_application_status=get_status,
        transition_application=transition,
        start_checkout=start_checkout,
        quote_enrollment=quote_enrollment,
        start_checkout_for_application=start_checkout_for_application,
        start_autopay_for_enrollment=start_autopay_for_enrollment,
        open_billing_portal=open_billing_portal,
        get_checkout_status=get_checkout_status,
        handle_webhook_event=handle_webhook,
        list_available_sessions=list_available_sessions,
        promote_from_waitlist=promote,
        promote_resume_enrollment=promote_resume,
        confirm_enrollment=confirm_enrollment,
        list_payments_for_parent=list_payments_for_parent,
        list_credits_for_parent=list_credits_for_parent,
        list_children_for_parent=list_children_for_parent,
        list_enrollments_for_parent=list_enrollments_for_parent,
        billing_portal_available=billing_portal_available,
        request_enrollment_pause=request_pause,
        list_parent_pause_requests=list_parent_pause_requests,
        submit_absence_notice=submit_absence_notice,
        list_parent_absences=list_parent_absences,
        withdraw_absence_notice=withdraw_absence_notice,
        submit_makeup_request=submit_makeup_request,
        list_parent_makeups=list_parent_makeups,
        list_eligible_makeup_targets=list_eligible_makeup_targets,
        list_makeup_candidates=list_makeup_candidates,
        describe_absence_makeups=describe_absence_makeups,
        submit_trial_request=submit_trial_request,
        list_parent_trial_requests=list_parent_trial_requests,
        preview_self_cancel=preview_self_cancel,
        self_cancel_enrollment=self_cancel_enrollment,
        list_attendance_for_parent=list_attendance_for_parent,
        list_progress_for_parent=list_progress_for_parent,
        list_invoices_for_parent=list_invoices_for_parent,
        get_invoice_for_parent=get_invoice_for_parent,
        start_invoice_payment_for_parent=start_invoice_payment_for_parent,
        start_balance_payment_for_parent=start_balance_payment_for_parent,
        get_child_schedule=get_child_schedule,
        get_parent_home=get_parent_home,
        resolve_assigned_classes=resolve_assigned_classes,
        ai_video_consent=compose_parent_ai_video_consent(db),
        # The feed checks access with sign-in's own repos; without them there
        # is no feed at all (fail closed), not a weaker check.
        calendar_feed=(
            compose_calendar_feed(
                db,
                list_children_for_parent=list_children_for_parent,
                get_child_schedule=get_child_schedule,
                users=auth_users,
                memberships=auth_memberships,
                clock=clock,
            )
            if auth_users is not None and auth_memberships is not None
            else None
        ),
        # #828: claiming a held seat inside the three-day window.
        confirm_waitlist_offer=compose_confirm_waitlist_offer(db, settings),
        decline_waitlist_offer=compose_decline_waitlist_offer(db, promote=promote),
        list_parent_waitlist=compose_list_parent_waitlist(db),
        list_parent_registrations=compose_list_parent_registrations(db),
        parent_money=compose_parent_money(
            db,
            list_invoices=list_invoices_for_parent,
            get_invoice=get_invoice_for_parent,
            get_lines=billing_ledger_repo.get_lines_for_invoice,
            list_children=list_children_for_parent,
            list_enrollments=list_enrollments_for_parent,
            get_academy_info=get_academy_info,
            payer_name=_parent_display_name,
            clock=clock,
        ),
        enroll_child=enroll_child_uc.execute,
        cancel_billing_enrollment=cancel_billing_enrollment_uc.execute,
        get_parent_waiver_requirement=get_waiver_req,
        accept_parent_waiver=accept_waiver,
        get_parent_signed_waiver=get_signed_waiver,
        get_academy_info=get_academy_info,
        get_registration_waiver=get_registration_waiver,
        get_registration_waivers=get_registration_waivers,
        student_progress=sp_composition,
        curriculum=curriculum_composition,
        list_messages=list_messages,
        mark_message_read=mark_message_read,
        send_academy_message=compose_send_academy_message(
            db,
            settings,
            CommsService(messages=messages_repo, academy_id=current_academy_id).send_to_academy,
        ),
        get_parent_profile=get_parent_profile,
        update_parent_profile=update_parent_profile,
        confirm_parent_email=confirm_parent_email,
        update_parent_child=update_parent_child,
        fill_parent_profile_blanks=fill_parent_profile_blanks,
    )


class _StripeGatewayProto(Protocol):
    """Re-export to make this module importable without backing import."""


class _ConnectAccountResolver:
    """Connected-account access for the webhook handler (Slice I).

    ``academy_id_for_account`` answers which academy OWNS an account, across
    every academy: direct charges deliver each academy's payment events as
    Connect events to the one boot-academy endpoint, so ingest must attribute
    an account it does not own, and the processing guard must be able to say
    "this belongs to academy B" rather than "unknown". That lookup goes
    through the platform-scoped ``ConnectedAccountDirectory``, never through
    the tenant-scoped repo.

    ``get_by_stripe_account_id`` / ``update_status`` stay tenant-scoped to the
    handler's own academy: only the owner's processor may read or change the
    account row. Bridges the repo method names to the resolver names the
    handler expects — the Slice-B name-mismatch lesson, covered by a
    port-drive test.
    """

    def __init__(
        self,
        repo: MongoConnectedAccountRepository,
        academy_id: str,
        *,
        directory: ConnectedAccountDirectory,
    ) -> None:
        self._repo = repo
        self._academy_id = academy_id
        self._directory = directory

    async def academy_id_for_account(self, stripe_account_id: str) -> str | None:
        return await self._directory.owner_academy_id(stripe_account_id)

    async def get_by_stripe_account_id(self, stripe_account_id: str) -> ConnectedAccount | None:
        with tenant_scope(self._academy_id):
            return await self._repo.get_by_stripe_account_id(stripe_account_id)

    async def update_status(
        self,
        *,
        stripe_account_id: str,
        status: str,
        charges_enabled: bool | None,
        payouts_enabled: bool | None,
        capabilities: dict[str, str],
        skip_if_disconnected: bool = False,
        liability: dict[str, str] | None = None,
    ) -> bool:
        with tenant_scope(self._academy_id):
            return await self._repo.update_status(
                stripe_account_id=stripe_account_id,
                status=status,  # type: ignore[arg-type]
                charges_enabled=charges_enabled,
                payouts_enabled=payouts_enabled,
                capabilities=capabilities,
                skip_if_disconnected=skip_if_disconnected,
                liability=liability,
            )


# Boot-frozen tenant wiring (issue #532), re-audited 2026-09-28 (P1 hardcoded
# #1). What is left, and why each item is safe:
#
# - HandleWebhookEvent / _EnrollmentBillingIdentity: per-academy BY DESIGN —
#   the scheduler composes one processor per academy, ingest resolves the
#   tenant from the event payload, and the handler's cross-academy guards
#   quarantine mismatches.
# - The parent read-path closures (payments/credits/children/enrollments/
#   attendance/invoices/schedule) all re-read ``current_academy_id()`` at call
#   time now; none of them uses the boot value.
# - compose_admin / compose_coach: the cancellation, pause-approval, session,
#   waitlist, expense, message and coach-attendance use cases take the
#   request-tenant callable (tests/contract/test_boot_academy_cancellation_
#   isolation.py), and TenantScopedRepository re-stamps academy_id in update
#   bodies. ``MongoUserRepository(default_academy_id=...)`` still falls back to
#   the boot academy for legacy ``users`` rows that carry no academy_id; the
#   multi-academy pre-flight lists those rows.
#
# The guard below stays fail-closed: switching production to SaaS mode is an
# owner decision taken after the pre-flight in
# docs/runbooks/enable-multi-academy.md passes, and the acknowledgement flag is
# how that decision is recorded in config.
_STATIC_TENANT_WIRING_NOTE = (
    "Serving multiple academies (saas_mode=True with tenancy_mode=multi_academy) "
    "is an explicit owner decision. Run the pre-flight in "
    "docs/runbooks/enable-multi-academy.md "
    "(python -m backend.scripts.multi_academy_preflight), then set "
    "V2_ALLOW_STATIC_TENANT_PARENT_WIRING=true to acknowledge the remaining "
    "boot-frozen academy_id fallback for legacy users rows without academy_id "
    "(see _STATIC_TENANT_WIRING_NOTE in backend/v2/composition/parent.py, "
    "issue #532). Otherwise keep APP_TENANCY_MODE=single_academy."
)


def ensure_multi_academy_composable(settings: Any) -> None:
    """Fail-closed startup guard (issue #532).

    ``tenancy_mode`` defaults to ``multi_academy`` but without ``saas_mode``
    the tenant middleware resolves every request to ``default_academy_id``, so
    the boot-frozen wiring is harmless. The dangerous config is the flip that
    actually serves multiple tenants: ``saas_mode=True`` + ``multi_academy``.
    Refuse to compose the parent BFF in that mode unless the operator has
    explicitly acknowledged the remaining static-tenant wiring.
    """
    if (
        getattr(settings, "saas_mode", False)
        and getattr(settings, "tenancy_mode", "multi_academy") == "multi_academy"
        and not getattr(settings, "allow_static_tenant_parent_wiring", False)
    ):
        raise RuntimeError(_STATIC_TENANT_WIRING_NOTE)


def _require_academy_id(academy_id: str | None) -> str:
    if not academy_id:
        raise ValueError("academy_id is required for parent composition")
    return academy_id


# Invoice statuses where nothing more is owed and a failed attempt against the
# invoice no longer needs the parent's attention. Everything else — including
# ``partially_paid`` — counts as due (decision 6). Mirrors
# SETTLED_INVOICE_STATUSES in frontend/lib/parent-home.ts.
_SETTLED_INVOICE_STATUSES = frozenset({"void", "paid"})
# ``AutopayAttemptOutcome`` values that mean the last charge did not work.
# The legacy strings are what migration 0137 could have backfilled from older
# payment rows; keeping them here is cheap and fails visible rather than
# silently dropping a real failure.
_FAILED_ATTEMPT_OUTCOMES = frozenset(
    {"declined", "requires_action", "error", "failed", "past_due", "requires_payment_method"}
)
# Ported verbatim from PAYMENT_ISSUE_STATUSES in frontend/lib/parent-home.ts.
_PAYMENT_ISSUE_STATUSES = frozenset({"failed", "past_due", "requires_payment_method"})
_MILESTONE_LABEL_MAX = 80


def _resolve_zone(timezone_name: str) -> ZoneInfo:
    """Academy zone, falling back to UTC rather than raising — a bad zone name
    must never be able to blank out the parent's home screen."""
    try:
        return ZoneInfo(timezone_name)
    except (KeyError, ValueError):
        return ZoneInfo("UTC")


def _academy_month_window(
    instant: datetime, timezone_name: str
) -> tuple[datetime, datetime, str, str]:
    """``(start_utc, end_utc, month_label, resolved_timezone)`` for the calendar
    month containing ``instant`` **on the academy's clock** (decision 3).

    The month is picked with ``_local_period_label`` so this site cannot drift
    from the billing-period label sites at a local month boundary (#541).
    Returns the resolved zone name so callers report the zone they actually
    bucketed by, not the unusable one they were handed.
    """
    period = _local_period_label(instant, timezone_name)
    year, month = int(period[:4]), int(period[5:7])
    try:
        ZoneInfo(timezone_name)
        resolved = timezone_name
    except (KeyError, ValueError):
        resolved = "UTC"
    tz = _resolve_zone(resolved)
    start_local = datetime(year, month, 1, tzinfo=tz)
    next_year, next_month = (year + 1, 1) if month == 12 else (year, month + 1)
    end_local = datetime(next_year, next_month, 1, tzinfo=tz)
    return (
        start_local.astimezone(UTC),
        end_local.astimezone(UTC),
        start_local.strftime("%B"),
        resolved,
    )


def _as_utc(value: Any) -> datetime | None:
    """Normalise a stored timestamp to a UTC instant. Naive datetimes are UTC
    (what Mongo hands back after dropping tzinfo)."""
    if not isinstance(value, datetime):
        return None
    return (value if value.tzinfo is not None else value.replace(tzinfo=UTC)).astimezone(UTC)


def _milestone_label(text: str) -> str:
    """First line of a note body (or a skill name), trimmed for a card row."""
    first_line = text.strip().splitlines()[0].strip() if text.strip() else ""
    if len(first_line) <= _MILESTONE_LABEL_MAX:
        return first_line
    return first_line[: _MILESTONE_LABEL_MAX - 1].rstrip() + "…"


def _local_period_label(instant: datetime, timezone_name: str) -> str:
    """``YYYY-MM`` label of ``instant`` on the session's own clock.

    Mirrors ``_period_label`` in
    ``backend.v2.contexts.billing.application.use_cases.quote_enrollment`` and
    ``_local_period_label`` in
    ``backend.v2.contexts.billing.infrastructure.mongo_monthly_billing`` — every
    site that turns an instant into a billing-period label has to agree, or the
    labels stop naming the same invoice at the local month boundary (#541).

    Naive datetimes are treated as UTC instants (what Mongo hands back after
    dropping tzinfo); an unknown zone name falls back to UTC rather than
    raising, because a bad zone must not be able to block a cancellation.
    """
    moment = instant if instant.tzinfo is not None else instant.replace(tzinfo=UTC)
    try:
        tz = ZoneInfo(timezone_name)
    except (KeyError, ValueError):
        tz = ZoneInfo("UTC")
    return moment.astimezone(tz).strftime("%Y-%m")
