"""Admin registration review and approval workflow."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from pydantic import BaseModel, Field

from backend.v2.contexts.billing.application.use_cases.issue_refund import IssueRefundCommand
from backend.v2.contexts.enrollment.application.first_month_billing import (
    EnrollmentFirstMonthBilling,
    bill_new_enrollment_quietly,
)
from backend.v2.contexts.enrollment.application.ports import (
    EnrollmentEventRepository,
    EnrollmentLevelPlacement,
    EnrollmentWelcomeNotifier,
    EnrollmentWriter,
    RosterChangeNotifier,
    SessionWriter,
    StudentWriter,
    WaitlistRepository,
)
from backend.v2.contexts.enrollment.application.pricing_state import is_unpriced
from backend.v2.contexts.enrollment.application.seat_broker import SeatAcquisition, SeatBroker
from backend.v2.contexts.enrollment.domain.events import (
    EnrollmentLifecycleEvent,
    EnrollmentLifecycleEventType,
)
from backend.v2.contexts.enrollment.domain.models import (
    NON_TERMINAL,
    Enrollment,
    Session,
    Student,
)
from backend.v2.contexts.enrollment.domain.models_extra import WaitlistEntry
from backend.v2.contexts.onboarding.application.ports import ApplicationRepository
from backend.v2.contexts.onboarding.application.use_cases.admin_waiver_templates import (
    AdminWaiverTemplateRecord,
)
from backend.v2.contexts.onboarding.application.use_cases.manage_application import (
    ALREADY_IN_THIS_CLASS,
)
from backend.v2.contexts.onboarding.application.use_cases.parent_student_waivers import (
    WaiverSignedNotifier,
)
from backend.v2.contexts.onboarding.domain.errors import (
    ApplicationNotEditable,
    ApplicationNotFound,
    IncompleteApplication,
)
from backend.v2.contexts.onboarding.domain.models import Application, WaiverSignature
from backend.v2.shared.ids import new_ulid, stable_ulid
from backend.v2.shared.tenancy import current_academy_id

logger = logging.getLogger(__name__)
REVIEW_CLAIM_TTL = timedelta(minutes=15)

# Sentinel distinguishing "no templates argument given" (fetch them) from an
# explicit `templates=[]` (no waiver required) in `_row`.
_UNSET = object()


class RegistrationWaiverTemplateQuery(Protocol):
    async def list_required_templates(self) -> list[AdminWaiverTemplateRecord]: ...

    async def program_id_for_session(self, session_id: str | None) -> str | None: ...


class RegistrationWaiverSignatureWriter(Protocol):
    async def save_signature(self, signature: WaiverSignature) -> None: ...

    async def signed_copy(self, waiver_signature_id: str) -> object | None: ...


class StudentRegistrationQuery(Protocol):
    async def get_by_id(self, student_id: str) -> Student | None: ...

    async def find_registration_student(
        self,
        *,
        parent_id: str,
        full_name: str,
        date_of_birth: str | None,
    ) -> str | None: ...

    async def has_ambiguous_registration_match(
        self,
        *,
        parent_id: str,
        full_name: str,
        date_of_birth: str | None,
    ) -> bool: ...

    async def has_active_enrollment(
        self,
        student_id: str,
        *,
        exclude_enrollment_id: str | None = None,
        session_id: str | None = None,
    ) -> bool: ...

    async def claim_registration(
        self,
        student_id: str,
        application_id: str,
        *,
        claim_token: str,
        claimed_at: datetime,
        stale_before: datetime,
    ) -> bool: ...

    async def release_registration(
        self, student_id: str, application_id: str, *, claim_token: str
    ) -> None: ...


class RegistrationRefundIssuer(Protocol):
    """Port for refunding a registration payment when the application is
    declined (issue #514). Implementations must be safe to call for payments
    that are not refundable (missing, never captured, already refunded) —
    those calls are a no-op, so declining an unpaid application still works.

    Returns ``True`` only when money was actually sent back, so the decline
    email (#776) can tell the family the truth instead of inferring a refund
    from the fact that a refund port happened to be wired."""

    async def refund_registration_payment(self, *, payment_id: str, reason: str) -> bool: ...


class RegistrationDecisionNotifier(Protocol):
    """Tells a family what their registration decision was (issue #776).

    Approval already had a channel (the #613 welcome email); the two outcomes
    that leave the family with nothing to do next — waitlisted, and declined
    with a refund on the way — had none, so a parent who had paid could be
    refunded in silence.

    Sibling of ``EnrollmentWelcomeNotifier``/``RosterChangeNotifier`` and held
    to the same contract: implementations are best-effort and are called AFTER
    the decision is committed, so a mail outage can never roll a decision back.
    """

    async def registration_waitlisted(
        self,
        *,
        application_id: str,
        parent_user_id: str,
        parent_email: str | None,
        parent_name: str | None,
        student_name: str,
        session_id: str,
        reason: str | None,
    ) -> None: ...

    async def registration_declined(
        self,
        *,
        application_id: str,
        parent_user_id: str,
        parent_email: str | None,
        parent_name: str | None,
        student_name: str,
        reason: str,
        refund_issued: bool,
    ) -> None: ...


class TrialConversionLinker(Protocol):
    """Port for the enrollment context's ``LinkTrialConversion`` use case
    (R3, Task 7). Declared here (rather than imported directly) so this
    composition module documents the cross-context dependency as a narrow
    port instead of depending on the concrete use case class — even though
    ``backend/v2/composition/`` already imports both the enrollment and
    onboarding contexts directly and is exempt from the no-cross-context-
    imports rule (that rule only scans ``backend/v2/contexts/**``)."""

    async def execute(self, *, parent_user_id: str, application_id: str) -> None: ...


class LeadConversionLinker(Protocol):
    """Port for the crm context's ``MarkLeadEnrolled`` use case (AI strategy
    Phase 1, item #1): the inquiry that led to this registration becomes
    ``enrolled``. Same shape and reasons as ``TrialConversionLinker``."""

    async def execute(
        self, *, parent_user_id: str, parent_email: str | None, application_id: str
    ) -> int: ...


class PaidPeriodResolver(Protocol):
    """Port for resolving which billing period a registration checkout
    payment already covered (#506).

    The first-month proration paid at registration checkout is persisted
    with ``enrollment_id=None`` (the enrollment does not exist yet), so
    neither of the monthly generator's dedupe layers can see it. At
    approval time — the first moment the enrollment exists — this port
    resolves the paid period label (e.g. ``"2026-08"``) from the payment's
    consumed calculation snapshot so it can be stamped as a skip period,
    exactly like the zero-quote path stamps ``zero_quote_period``.

    Returns ``None`` when the payment cannot be tied to a successfully
    paid first-month proration period.
    """

    async def paid_period_for_payment(self, payment_id: str) -> str | None: ...


class RegistrationCheckoutLedger(Protocol):
    """Puts the first month a registration paid at checkout into the ledger
    (invoice, payment, allocation) once the enrollment exists. Idempotent by
    payment id and never raises: a miss is logged as
    ``registration_checkout_ledger_failed`` (or skipped with its reason) and
    found by ``scripts/prod/repair_registration_checkout_payments.py``."""

    async def record_first_month(
        self,
        *,
        payment_ids: list[str],
        enrollment_id: str,
        student_id: str,
        parent_id: str,
        actor_id: str,
    ) -> None: ...


class UnsignedWaiver(BaseModel):
    model_config = {"frozen": True}

    waiver_template_id: str
    title: str
    version: str | None = None


class AdminRegistrationRow(BaseModel):
    model_config = {"frozen": True}

    application_id: str
    status: str
    parent_email: str
    parent_name: str | None = None
    student_name: str | None = None
    selected_session_id: str | None = None
    # Issue #891: the class this family asked for, so the queue row answers
    # "who wants which class" without opening the application.
    session_title: str | None = None
    waiver_required: bool = False
    waiver_satisfied: bool = False
    # Required waivers this application has not signed. An unsigned waiver
    # WARNS staff and never blocks approval (Settings overhaul decision 9).
    unsigned_waivers: list[UnsignedWaiver] = Field(default_factory=list)
    zero_quote_period: str | None = None
    family_notified_at: datetime | None = None
    updated_at: datetime


class AdminRegistrationDetail(AdminRegistrationRow):
    parent_user_id: str
    child_first_name: str = ""
    child_last_name: str = ""
    child_skill_level: str = ""
    payment_id: str | None = None
    student_id: str | None = None
    enrollment_id: str | None = None
    waitlist_id: str | None = None
    session_capacity: int | None = None
    waiver_template_id: str | None = None
    waiver_title: str | None = None
    waiver_version: str | None = None


class ApproveRegistrationCommand(BaseModel):
    model_config = {"frozen": True}

    application_id: str
    actor_id: str
    session_id: str | None = None
    waiver_override_reason: str | None = None
    effective_at: datetime | None = None
    #: D-10 "Start at level"; None places a new child on the first level.
    start_level_id: str | None = None


class WaitlistRegistrationCommand(BaseModel):
    model_config = {"frozen": True}

    application_id: str
    actor_id: str
    session_id: str | None = None
    reason: str | None = None


class RejectRegistrationCommand(BaseModel):
    model_config = {"frozen": True}

    application_id: str
    actor_id: str
    reason: str = Field(min_length=1)


class AdminRegistrationReview:
    def __init__(
        self,
        *,
        apps: ApplicationRepository,
        sessions: SessionWriter,
        students: StudentWriter,
        enrollments: EnrollmentWriter,
        waitlist: WaitlistRepository,
        academy_id: str | None,
        waiver_templates: RegistrationWaiverTemplateQuery | None = None,
        waiver_signatures: RegistrationWaiverSignatureWriter | None = None,
        enrollment_events: EnrollmentEventRepository | None = None,
        trial_conversion: TrialConversionLinker | None = None,
        lead_conversion: LeadConversionLinker | None = None,
        student_registrations: StudentRegistrationQuery | None = None,
        refunds: RegistrationRefundIssuer | None = None,
        paid_period_resolver: PaidPeriodResolver | None = None,
        welcome_notifier: EnrollmentWelcomeNotifier | None = None,
        roster_notifier: RosterChangeNotifier | None = None,
        decision_notifier: RegistrationDecisionNotifier | None = None,
        waiver_receipt_notifier: WaiverSignedNotifier | None = None,
        seat_broker: SeatBroker | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._apps = apps
        self._sessions = sessions
        self._students = students
        self._enrollments = enrollments
        self._waitlist = waitlist
        self._academy_id = academy_id
        self._waiver_templates = waiver_templates
        self._waiver_signatures = waiver_signatures
        self._waiver_receipt_notifier = waiver_receipt_notifier
        self._enrollment_events = enrollment_events
        self._trial_conversion = trial_conversion
        self._lead_conversion = lead_conversion
        self._student_registrations = student_registrations
        self._refunds = refunds
        self._paid_period_resolver = paid_period_resolver
        self._welcome_notifier = welcome_notifier
        self._roster_notifier = roster_notifier
        self._decision_notifier = decision_notifier
        # Departures design contract §3.1: every caller that needs a seat
        # routes through SeatBroker.acquire so a class that is full only
        # because held enrollments occupy it reclaims the longest-held hold
        # instead of just refusing. Optional + a setter (rather than a
        # required constructor argument) so existing callers/tests keep
        # working unwired; production wiring injects this from main.py via
        # `set_seat_broker`, the same pattern as EditRosterAdd et al.
        self._seat_broker = seat_broker
        self._placement: EnrollmentLevelPlacement | None = None
        self._first_month_billing: EnrollmentFirstMonthBilling | None = None
        self._checkout_ledger: RegistrationCheckoutLedger | None = None
        self._now = clock

    def set_seat_broker(self, seat_broker: SeatBroker) -> None:
        self._seat_broker = seat_broker

    def set_first_month_billing(self, billing: EnrollmentFirstMonthBilling) -> None:
        """Attached from ``main.py`` like ``set_seat_broker``. Bills the
        approval month only when it is LATER than the month the registration
        started: checkout owns the first month (see
        ``in_new_enrollment_scope``)."""
        self._first_month_billing = billing

    def set_checkout_ledger(self, ledger: RegistrationCheckoutLedger) -> None:
        """Attached from ``main.py`` like ``set_seat_broker``."""
        self._checkout_ledger = ledger

    def set_level_placement(self, placement: EnrollmentLevelPlacement) -> None:
        """D-10, attached from ``main.py`` like ``set_seat_broker``."""
        self._placement = placement

    def set_lead_conversion(self, lead_conversion: LeadConversionLinker) -> None:
        """Attached from ``main.py`` like ``set_seat_broker``: the crm use case
        is composed outside the line-capped ``composition/admin.py``."""
        self._lead_conversion = lead_conversion

    async def list_pending(self) -> list[AdminRegistrationRow]:
        apps = await self._apps.list_by_status(
            ["PENDING_APPROVAL", "APPROVING", "WAITLISTING", "DECLINING"]
        )
        # Fetch the required waivers once for the whole page instead of once
        # per row: the live set does not vary per application, only which of
        # them a row's class asks for.
        templates = await self._required_templates()
        # Issue #891: class titles are Mongo reads too, and a page of
        # applications usually points at a handful of classes -- resolve each
        # distinct one once for the whole page, not once per row.
        titles: dict[str, str | None] = {}
        programs: dict[str, str | None] = {}
        rows: list[AdminRegistrationRow] = []
        for app in apps:
            if app.status != "PENDING_APPROVAL" and not self._review_claim_is_stale(app):
                continue
            session_title = await self._cached_session_title(app.selected_session_id, titles)
            try:
                existing_student_id = await self._active_existing_student_id(app)
            except ApplicationNotEditable:
                # Keep ambiguous legacy identities visible to academy staff
                # without guessing which child record should be changed.
                rows.append(
                    (
                        await self._row(
                            app,
                            templates=templates,
                            session_title=session_title,
                            program_cache=programs,
                        )
                    ).model_copy(update={"status": "MANUAL_REVIEW"})
                )
                continue
            if existing_student_id is None:
                rows.append(
                    await self._row(
                        app,
                        templates=templates,
                        session_title=session_title,
                        program_cache=programs,
                    )
                )
        return rows

    async def _cached_session_title(
        self, session_id: str | None, cache: dict[str, str | None]
    ) -> str | None:
        if not session_id:
            return None
        if session_id not in cache:
            session = await self._sessions.get(session_id)
            cache[session_id] = session.title if session else None
        return cache[session_id]

    async def detail(self, application_id: str) -> AdminRegistrationDetail:
        app = await self._get(application_id)
        return await self._detail(app)

    async def approve(self, command: ApproveRegistrationCommand) -> AdminRegistrationDetail:
        app = await self._get(command.application_id)
        if app.status == "APPROVED" and app.enrollment_id:
            return await self._detail(app)
        self._assert_reviewable(app, "APPROVING")
        session_id = command.session_id or app.selected_session_id
        if not session_id:
            raise IncompleteApplication("Registration approval requires a session target")
        if command.session_id and command.session_id != app.selected_session_id:
            raise ApplicationNotEditable(
                "Registration session changed; update the parent application before approval"
            )
        # Decision 9: an unsigned required waiver warns staff (the queue row and
        # detail show it) and never blocks enrollment, so approval does not look
        # at it. The optional reason is still recorded on the decision.

        # S42 / D-01: a family's own registration never lands in an unpriced
        # class; refuse before any claim or seat side effect.
        target = await self._sessions.get(session_id)
        if target is not None and is_unpriced(target.amount_cents):
            raise ApplicationNotEditable(
                f"{target.title} has no price yet. The owner must set a price or mark it "
                "Free before this registration can be approved."
            )

        now = self._now()
        app = await self._claim_review(app, "APPROVING", now)
        student_id: str | None = None
        try:
            student_id = await self._available_student_id(
                app,
                session_id=session_id,
                allow_current_enrollment=True,
            )
            session = await self._sessions.get(session_id)
            if session is None:
                raise IncompleteApplication("Selected session is not available")

            full_name = self._student_name(app)
            await self._students.upsert(await self._merged_student(app, student_id, full_name))
            await self._claim_student_registration(student_id, app)
            await self._renew_review_claim(app)
            expected_enrollment_id = app.enrollment_id or self._registration_enrollment_id(
                app.application_id, student_id, session_id
            )
            await self._assert_no_other_active_enrollment(
                student_id, expected_enrollment_id, session_id
            )
            existing = await self._enrollments.find_for_session_student(session_id, student_id)
            # Issue #651: a cancelled or withdrawn row from an earlier stint in
            # the same session is history and must not permanently block a
            # fresh registration for that child; it gets a new enrollment.
            #
            # Issue #782: the set used to be the literal {"active", "paused"},
            # written before `held` existed (#697). A child on hold in this
            # session therefore read as "no conflict" and approval minted a
            # SECOND active row — whose seat SeatBroker could satisfy by
            # reclaiming the longest-held hold in the session, i.e. the very
            # hold being duplicated. `NON_TERMINAL` is the domain's name for
            # LIVE plus the in-flight `reclaim_pending`: everything that has
            # not ended, which is exactly what "already enrolled here" means.
            if existing is not None and existing.status not in NON_TERMINAL:
                existing = None
            if existing is not None and (
                existing.enrollment_id != expected_enrollment_id
                or existing.registration_application_id != app.application_id
            ):
                raise ApplicationNotEditable(ALREADY_IN_THIS_CLASS)
            acquisition: SeatAcquisition | None = None
            if existing is None:
                if self._seat_broker is not None:
                    acquisition = await self._seat_broker.acquire(
                        session_id, requested_by=f"registration:{app.application_id}"
                    )
                    reserved = acquisition.granted
                else:
                    reserved = await self._sessions.try_reserve_seat(session_id)
                if not reserved:
                    raise ApplicationNotEditable("Selected session is full; waitlist instead")
            enrollment = Enrollment(
                enrollment_id=expected_enrollment_id,
                academy_id=self._request_academy_id(),
                session_id=session_id,
                student_id=student_id,
                status="active",
                enrolled_at=app.created_at,
                created_at=now,
                registration_application_id=app.application_id,
                # S48: one live registration enrollment per child AND class; the
                # unique index (0185) is the race backstop for the same class only.
                registration_student_lock=f"{student_id}|{session_id}",
            )
            if existing is None:
                try:
                    created = await self._enrollments.create_if_absent(enrollment)
                except Exception:
                    await self._release_quietly(session_id, acquisition)
                    raise
                if not created:
                    await self._release_quietly(session_id, acquisition)
                    existing = await self._enrollments.get(expected_enrollment_id)
                    if (
                        existing is None
                        or existing.registration_application_id != app.application_id
                    ):
                        raise ApplicationNotEditable(
                            "Registration approval conflicted; refresh and try again"
                        )
                    enrollment = existing
            else:
                enrollment = existing
            if enrollment.enrolled_at is None:
                await self._enrollments.set_enrolled_at_if_missing(
                    enrollment.enrollment_id, app.created_at
                )
                enrollment = enrollment.model_copy(update={"enrolled_at": app.created_at})
            if app.zero_quote_period:
                await self._enrollments.add_skip_period(
                    enrollment.enrollment_id, app.zero_quote_period
                )
            # #506: the first-month proration paid at checkout is stored with
            # enrollment_id=None, so the monthly generator's dedupe layers
            # (existing-payment check and CONSUMED-snapshot check) cannot see
            # it and an intra-month generation run would invoice the same
            # period again. Stamp the paid period as a skip period the moment
            # the enrollment exists, mirroring the zero-quote path above.
            # Deliberately NOT wrapped in try/except: failing open here would
            # silently reintroduce the double charge, and approval is safely
            # retryable after a transient failure.
            if app.payment_id and self._paid_period_resolver is not None:
                paid_period = await self._paid_period_resolver.paid_period_for_payment(
                    app.payment_id
                )
                if paid_period:
                    await self._enrollments.add_skip_period(enrollment.enrollment_id, paid_period)
            effective_at = command.effective_at or now
            await self._record_event(
                event_id=stable_ulid("registration-approved-event", app.application_id),
                event_type="created",
                actor_id=command.actor_id,
                enrollment_id=enrollment.enrollment_id,
                session_id=session_id,
                student_id=student_id,
                reason=command.waiver_override_reason or "registration_approved",
                effective_at=effective_at,
            )
            await self._record_registration_waiver_signature(app, student_id)
            await self._release_student_registration(student_id, app)
            decided = app.model_copy(
                update={
                    "status": "APPROVED",
                    "selected_session_id": session_id,
                    "student_id": student_id,
                    "enrollment_id": enrollment.enrollment_id,
                    "decision_reason": command.waiver_override_reason,
                    "decided_by": command.actor_id,
                    "decided_at": now,
                    "review_claimed_at": None,
                    "updated_at": now,
                }
            )
            await self._complete_review(decided, app)
            if app.payment_id and self._checkout_ledger is not None:
                # After the approval is durable: the month is already skipped
                # by the stamp above, this only makes the money visible.
                await self._checkout_ledger.record_first_month(
                    payment_ids=[app.payment_id, *app.superseded_payment_ids],
                    enrollment_id=enrollment.enrollment_id,
                    student_id=student_id,
                    parent_id=app.parent_user_id,
                    actor_id=command.actor_id,
                )
            await bill_new_enrollment_quietly(self._first_month_billing, enrollment.enrollment_id)
            await self._place_on_level(student_id, command)
            try:
                await self._link_trial_conversion(decided)
            except Exception:
                logger.exception(
                    "Registration %s was approved, but trial conversion linking failed",
                    decided.application_id,
                )
            try:
                await self._link_lead_conversion(decided)
            except Exception:
                logger.exception(
                    "Registration %s was approved, but lead conversion failed",
                    decided.application_id,
                )
            # #613 welcome email. After `_complete_review`, so the approval is
            # already durable, and swallowing: a Resend outage must never turn
            # into a failed approval, and re-running approve() on a decided
            # application is a no-op the admin cannot use to retry the send.
            await self._notify_welcome(decided, session=session, full_name=full_name)
            # #612 staff alert, same best-effort contract as the welcome mail
            # and deliberately after `_complete_review`: the alert quotes a
            # roster count, which is only final once the approval is.
            await self._notify_roster(decided, session=session, full_name=full_name)
            return await self._detail(decided)
        except Exception:
            if student_id is not None:
                await self._release_student_registration(student_id, app)
            await self._apps.release_review(
                app.application_id,
                "APPROVING",
                claim_token=self._claim_token(app),
                updated_at=self._now(),
            )
            raise

    async def _place_on_level(self, student_id: str, command: ApproveRegistrationCommand) -> None:
        """D-10: an approved child starts on a level; never fails the approval."""
        if self._placement is None:
            return
        try:
            await self._placement.place_new_enrollee(
                student_id, level_id=command.start_level_id, actor_id=command.actor_id
            )
        except Exception:
            logger.exception(
                "registration.placement_failed", extra={"application_id": command.application_id}
            )

    async def _release_quietly(self, session_id: str, acquisition: SeatAcquisition | None) -> None:
        """Give a just-acquired seat back without masking the error being
        handled. Mirrors ``admin_writes.EditRosterAdd._release_quietly``
        (contract §3.8): when the seat came from ``SeatBroker.acquire``
        (``acquisition`` is not ``None``), compensation MUST go through
        ``SeatBroker.release`` rather than a bare ``sessions.release_seat`` —
        a reclaim-granted acquisition already dropped and emailed a
        different family for THEIR seat, and only the broker knows to
        record that ``hold_reclaim_orphaned`` audit event."""
        try:
            if self._seat_broker is not None and acquisition is not None:
                await self._seat_broker.release(acquisition)
            else:
                await self._sessions.release_seat(session_id)
        except Exception:
            logger.exception("registration_seat_release_failed", extra={"session_id": session_id})

    async def _notify_welcome(
        self,
        app: Application,
        *,
        session: Session,
        full_name: str,
    ) -> None:
        """Best-effort parent welcome email on approval (#613).

        Never raises: approval is already committed by the time this runs, and
        an approval that reports failure because a mail provider blipped would
        be re-attempted against an already-decided application.
        """
        if self._welcome_notifier is None:
            return
        try:
            await self._welcome_notifier.send_welcome(
                session_id=session.session_id,
                student_name=full_name,
                parent_user_id=app.parent_user_id,
                parent_email=str(app.parent_email) or None,
            )
        except Exception:
            logger.exception(
                "Registration %s was approved, but the welcome email failed",
                app.application_id,
            )

    async def _notify_roster(
        self,
        app: Application,
        *,
        session: Session,
        full_name: str,
    ) -> None:
        """Best-effort roster alert to the coach and the academy's staff (#612)."""
        if self._roster_notifier is None:
            return
        try:
            await self._roster_notifier.roster_changed(
                change="approved",
                session_id=session.session_id,
                student_id=str(app.student_id or ""),
                student_name=full_name,
                actor_id=getattr(app, "decided_by", None),
                parent_user_id=app.parent_user_id,
            )
        except Exception:
            logger.exception(
                "enrollment.roster_notification_failed",
                extra={"change": "approved", "application_id": app.application_id},
            )

    async def waitlist(self, command: WaitlistRegistrationCommand) -> AdminRegistrationDetail:
        app = await self._get(command.application_id)
        if app.status == "WAITLISTED" and app.waitlist_id:
            return await self._detail(app)
        self._assert_reviewable(app, "WAITLISTING")
        session_id = command.session_id or app.selected_session_id
        if not session_id:
            raise IncompleteApplication("Waitlisting requires a session target")
        session = await self._sessions.get(session_id)
        if session is None:
            raise IncompleteApplication("Selected session is not available")

        now = self._now()
        app = await self._claim_review(app, "WAITLISTING", now)
        student_id: str | None = None
        try:
            student_id = await self._available_student_id(app, session_id=session_id)
            await self._students.upsert(
                await self._merged_student(app, student_id, self._student_name(app))
            )
            await self._claim_student_registration(student_id, app)
            await self._renew_review_claim(app)
            existing = await self._waitlist.find_waiting_for_session_student(session_id, student_id)
            if existing is None:
                entry = WaitlistEntry(
                    waitlist_id=str(new_ulid()),
                    academy_id=self._request_academy_id(),
                    session_id=session_id,
                    student_id=student_id,
                    parent_id=app.parent_user_id,
                    joined_at=now,
                    status="waiting",
                )
                await self._waitlist.add(entry)
                waitlist_id = entry.waitlist_id
            else:
                waitlist_id = existing.waitlist_id
            await self._record_event(
                event_id=stable_ulid("registration-waitlisted-event", app.application_id),
                event_type="waitlisted",
                actor_id=command.actor_id,
                waitlist_id=waitlist_id,
                session_id=session_id,
                student_id=student_id,
                reason=command.reason or "registration_waitlisted",
                effective_at=now,
            )
            await self._record_registration_waiver_signature(app, student_id)
            await self._release_student_registration(student_id, app)
            decided = app.model_copy(
                update={
                    "status": "WAITLISTED",
                    "selected_session_id": session_id,
                    "student_id": student_id,
                    "waitlist_id": waitlist_id,
                    "decision_reason": command.reason,
                    "decided_by": command.actor_id,
                    "decided_at": now,
                    "review_claimed_at": None,
                    "updated_at": now,
                }
            )
            await self._complete_review(decided, app)
            # Issue #776. After `_complete_review`, never before: the family is
            # told about a decision that is already durable, and a mail failure
            # cannot unwind it.
            decided = await self._notify_family(
                decided,
                lambda notifier, target: notifier.registration_waitlisted(
                    application_id=target.application_id,
                    parent_user_id=target.parent_user_id,
                    parent_email=str(target.parent_email) or None,
                    parent_name=self._parent_name(target) or None,
                    student_name=self._student_name(target),
                    session_id=session_id,
                    reason=command.reason,
                ),
            )
            return await self._detail(decided)
        except Exception:
            if student_id is not None:
                await self._release_student_registration(student_id, app)
            await self._apps.release_review(
                app.application_id,
                "WAITLISTING",
                claim_token=self._claim_token(app),
                updated_at=self._now(),
            )
            raise

    async def reject(self, command: RejectRegistrationCommand) -> AdminRegistrationDetail:
        app = await self._get(command.application_id)
        if app.status == "DECLINED":
            return await self._detail(app)
        self._assert_reviewable(app, "DECLINING")
        now = self._now()
        app = await self._claim_review(app, "DECLINING", now)
        decided = app.model_copy(
            update={
                "status": "DECLINED",
                "decision_reason": command.reason,
                "decided_by": command.actor_id,
                "decided_at": now,
                "review_claimed_at": None,
                "updated_at": now,
            }
        )
        try:
            await self._renew_review_claim(app)
            # Issue #514: a parent who paid at checkout and is then declined
            # must get their money back. Refund BEFORE recording the decision —
            # if the refund fails the decline is aborted and released back to
            # PENDING_APPROVAL, so the admin sees the error instead of the
            # payment being silently retained. The refund itself is idempotent
            # (and a no-op for unpaid / already-refunded payments), so retrying
            # the decline after a transient failure is safe.
            refund_issued = False
            if self._refunds is not None and app.payment_id:
                refund_issued = await self._refunds.refund_registration_payment(
                    payment_id=app.payment_id,
                    reason="registration_declined",
                )
            await self._complete_review(decided, app)
        except Exception:
            await self._apps.release_review(
                app.application_id,
                "DECLINING",
                claim_token=self._claim_token(app),
                updated_at=self._now(),
            )
            raise
        # Issue #776. Strictly outside the try/except above: that block's job is
        # to release the review when the refund or the write fails, and a
        # decline email must never be what triggers a release of an application
        # whose money has already gone back.
        decided = await self._notify_family(
            decided,
            lambda notifier, target: notifier.registration_declined(
                application_id=target.application_id,
                parent_user_id=target.parent_user_id,
                parent_email=str(target.parent_email) or None,
                parent_name=self._parent_name(target) or None,
                student_name=self._student_name(target),
                reason=command.reason,
                refund_issued=refund_issued,
            ),
        )
        return await self._detail(decided)

    async def _notify_family(
        self,
        decided: Application,
        send: Callable[[RegistrationDecisionNotifier, Application], Awaitable[None]],
    ) -> Application:
        """Best-effort decision email, stamped only when it actually went.

        Returns the application to render: the stamped copy on success, the
        unchanged one otherwise, so ``family_notified_at`` is evidence rather
        than an intention — an admin looking at the queue can tell a family
        that was told from one that still needs a phone call.
        """
        if self._decision_notifier is None:
            return decided
        try:
            await send(self._decision_notifier, decided)
        except Exception:
            logger.exception(
                "registration_decision_notification_failed",
                extra={"application_id": decided.application_id, "status": decided.status},
            )
            return decided
        stamped = decided.model_copy(update={"family_notified_at": self._now()})
        try:
            await self._apps.save(stamped)
        except Exception:
            logger.exception(
                "registration_decision_notified_stamp_failed",
                extra={"application_id": decided.application_id},
            )
            return decided
        return stamped

    async def _get(self, application_id: str) -> Application:
        app = await self._apps.get(application_id)
        if app is None:
            raise ApplicationNotFound("registration application not found")
        return app

    async def _link_trial_conversion(self, app: Application) -> None:
        """R3 conversion tracking hook: after a successful registration
        approval, tell the enrollment context so it can link the newest
        convertible trial request (if any) for this parent to this
        application. No-op if no ``trial_conversion`` port was wired
        (e.g. in tests that don't care about R3), matching
        ``LinkTrialConversion``'s own silent-no-op-on-no-match design."""
        if self._trial_conversion is None:
            return
        await self._trial_conversion.execute(
            parent_user_id=app.parent_user_id,
            application_id=app.application_id,
        )

    async def _link_lead_conversion(self, app: Application) -> None:
        """Phase 1 lead-loop hook: after a successful approval, tell the crm
        context so the inquiry filed under this parent's email (if any) is
        marked ``enrolled`` and linked to the family. No-op when unwired."""
        if self._lead_conversion is None:
            return
        await self._lead_conversion.execute(
            parent_user_id=app.parent_user_id,
            parent_email=str(app.parent_email) or None,
            application_id=app.application_id,
        )

    def _assert_reviewable(self, app: Application, processing_status: str) -> None:
        if app.status == "PENDING_APPROVAL":
            return
        if app.status == processing_status and self._review_claim_is_stale(app):
            return
        if app.status != "PENDING_APPROVAL":
            raise ApplicationNotEditable("registration is not pending admin approval")

    async def _required_templates(self) -> list[AdminWaiverTemplateRecord]:
        if self._waiver_templates is None:
            return []
        return await self._waiver_templates.list_required_templates()

    async def _required_for(
        self,
        app: Application,
        templates: list[AdminWaiverTemplateRecord],
        program_cache: dict[str, str | None] | None = None,
    ) -> list[AdminWaiverTemplateRecord]:
        """The live waivers this application's class asks the family to sign."""
        if not templates or self._waiver_templates is None:
            return []
        session_id = app.selected_session_id
        cache = program_cache if program_cache is not None else {}
        program_id: str | None = None
        if session_id:
            if session_id not in cache:
                cache[session_id] = await self._waiver_templates.program_id_for_session(session_id)
            program_id = cache[session_id]
        chosen = [
            template
            for template in templates
            if template.assignment.for_all_families or template.assignment.applies_to([program_id])
        ]
        chosen.sort(key=lambda template: 0 if template.assignment.for_all_families else 1)
        return chosen

    @staticmethod
    def _unsigned(
        app: Application, required: list[AdminWaiverTemplateRecord]
    ) -> list[AdminWaiverTemplateRecord]:
        accepted_lineages = {item.lineage_key or "legacy" for item in app.all_waiver_acceptances}
        accepted_ids = {
            item.waiver_template_id
            for item in app.all_waiver_acceptances
            if item.waiver_template_id
        }
        return [
            template
            for template in required
            if template.lineage not in accepted_lineages
            and template.waiver_template_id not in accepted_ids
        ]

    async def _record_registration_waiver_signature(
        self, app: Application, student_id: str
    ) -> None:
        if self._waiver_signatures is None:
            return
        fallback_name = self._parent_name(app) or str(app.parent_email)
        created: list[str] = []
        for acceptance in app.all_waiver_acceptances:
            if not acceptance.waiver_template_id:
                continue
            signature_id = (
                f"ws_registration_{app.application_id}_{student_id}_{acceptance.waiver_template_id}"
            )
            # Ids are deterministic, so a retried approval re-saves the same rows;
            # only rows this call creates earn a receipt.
            if (
                self._waiver_receipt_notifier is not None
                and await self._waiver_signatures.signed_copy(signature_id) is None
            ):
                created.append(signature_id)
            await self._waiver_signatures.save_signature(
                WaiverSignature(
                    waiver_signature_id=signature_id,
                    academy_id=self._request_academy_id(),
                    waiver_template_id=acceptance.waiver_template_id,
                    student_id=student_id,
                    parent_user_id=app.parent_user_id,
                    signed_at=acceptance.accepted_at,
                    # The name the parent typed; older acceptances predate it.
                    signer_name=acceptance.signer_name or fallback_name,
                    signer_email=app.parent_email,
                    content_hash=acceptance.content_hash,
                    ip_address=acceptance.ip_address,
                    user_agent=acceptance.user_agent,
                    consent_text=acceptance.consent_text,
                    initials=dict(acceptance.initials),
                    signing_path=acceptance.signing_path,
                )
            )
        if created and self._waiver_receipt_notifier is not None:
            try:
                await self._waiver_receipt_notifier.waivers_signed(
                    parent_user_id=app.parent_user_id,
                    signer_email=str(app.parent_email),
                    waiver_signature_ids=created,
                )
            except Exception:
                # Best-effort: approval already stored the signatures.
                logger.exception(
                    "waiver.receipt_email_failed",
                    extra={"application_id": app.application_id},
                )

    async def _row(
        self,
        app: Application,
        *,
        templates: list[AdminWaiverTemplateRecord] = _UNSET,  # type: ignore[assignment]
        session_title: str | None = None,
        program_cache: dict[str, str | None] | None = None,
    ) -> AdminRegistrationRow:
        if templates is _UNSET:
            templates = await self._required_templates()
        required = await self._required_for(app, templates, program_cache)
        unsigned = self._unsigned(app, required)
        return AdminRegistrationRow(
            application_id=app.application_id,
            status=app.status,
            parent_email=str(app.parent_email),
            parent_name=self._parent_name(app) or None,
            student_name=self._student_name(app) or None,
            selected_session_id=app.selected_session_id,
            session_title=session_title,
            waiver_required=bool(required),
            waiver_satisfied=not unsigned,
            unsigned_waivers=[
                UnsignedWaiver(
                    waiver_template_id=template.waiver_template_id,
                    title=template.title,
                    version=template.version,
                )
                for template in unsigned
            ],
            zero_quote_period=app.zero_quote_period,
            family_notified_at=app.family_notified_at,
            updated_at=app.updated_at,
        )

    async def _detail(self, app: Application) -> AdminRegistrationDetail:
        display_app = app
        if app.status == "PENDING_APPROVAL" and self._student_registrations is not None:
            try:
                await self._registration_student_id(app)
            except ApplicationNotEditable:
                display_app = app.model_copy(update={"status": "MANUAL_REVIEW"})
        templates = await self._required_templates()
        required = await self._required_for(app, templates)
        template = required[0] if required else None
        session: Session | None = None
        if app.selected_session_id:
            session = await self._sessions.get(app.selected_session_id)
        row = await self._row(
            display_app,
            templates=templates,
            session_title=session.title if session else None,
        )
        return AdminRegistrationDetail(
            **row.model_dump(),
            parent_user_id=app.parent_user_id,
            child_first_name=app.child_profile.first_name,
            child_last_name=app.child_profile.last_name,
            child_skill_level=app.child_profile.skill_level,
            payment_id=app.payment_id,
            student_id=app.student_id,
            enrollment_id=app.enrollment_id,
            waitlist_id=app.waitlist_id,
            session_capacity=session.capacity if session else None,
            waiver_template_id=template.waiver_template_id if template else None,
            waiver_title=template.title if template else None,
            waiver_version=template.version if template else None,
        )

    @staticmethod
    def _parent_name(app: Application) -> str:
        return f"{app.parent_profile.first_name} {app.parent_profile.last_name}".strip()

    @staticmethod
    def _student_name(app: Application) -> str:
        return f"{app.child_profile.first_name} {app.child_profile.last_name}".strip()

    def _request_academy_id(self) -> str:
        if self._academy_id is not None:
            return self._academy_id
        return current_academy_id()

    async def _registration_student_id(self, app: Application) -> str | None:
        if self._student_registrations is None:
            return app.student_id
        if await self._student_registrations.has_ambiguous_registration_match(
            parent_id=app.parent_user_id,
            full_name=self._student_name(app),
            date_of_birth=app.child_profile.date_of_birth or None,
        ):
            raise ApplicationNotEditable(
                "We found more than one possible child record. Contact the academy to continue."
            )
        resolved = await self._student_registrations.find_registration_student(
            parent_id=app.parent_user_id,
            full_name=self._student_name(app),
            date_of_birth=app.child_profile.date_of_birth or None,
        )
        if resolved is not None:
            return resolved
        # Only retain a non-matching stored binding for replay recovery after
        # this application already owns an enrollment artifact.
        return app.student_id if app.enrollment_id else None

    async def _active_existing_student_id(self, app: Application) -> str | None:
        student_id = await self._registration_student_id(app)
        if student_id is None or self._student_registrations is None:
            return None
        expected_enrollment_id = app.enrollment_id or (
            self._registration_enrollment_id(
                app.application_id, student_id, app.selected_session_id
            )
            if app.selected_session_id
            else None
        )
        # S48: a child enrolled in ANOTHER class still shows in the queue.
        if await self._student_registrations.has_active_enrollment(
            student_id,
            exclude_enrollment_id=expected_enrollment_id,
            session_id=app.selected_session_id,
        ):
            return student_id
        return None

    async def _available_student_id(
        self,
        app: Application,
        *,
        session_id: str,
        allow_current_enrollment: bool = False,
    ) -> str:
        existing_student_id = await self._registration_student_id(app)
        if (
            existing_student_id is not None
            and self._student_registrations is not None
            and await self._student_registrations.has_active_enrollment(
                existing_student_id,
                exclude_enrollment_id=(
                    app.enrollment_id
                    or self._registration_enrollment_id(
                        app.application_id, existing_student_id, session_id
                    )
                    if allow_current_enrollment
                    else None
                ),
                session_id=session_id,
            )
        ):
            raise ApplicationNotEditable(ALREADY_IN_THIS_CLASS)
        return (
            existing_student_id
            or (app.student_id if self._student_registrations is None else None)
            or stable_ulid(
                "registration-student",
                self._request_academy_id(),
                app.parent_user_id,
                " ".join(self._student_name(app).casefold().split()),
                app.child_profile.date_of_birth,
            )
        )

    @staticmethod
    def _registration_enrollment_id(application_id: str, student_id: str, session_id: str) -> str:
        return stable_ulid("registration-enrollment", application_id, student_id, session_id)

    async def _merged_student(self, app: Application, student_id: str, full_name: str) -> Student:
        """Build the ``Student`` to upsert on approve/waitlist.

        ``MongoStudentWriter.upsert`` does a blanket ``$set`` from the full
        model, so a blank field here would null out a value the existing
        student record already has (e.g. one the parent set later via
        self-service). Prefer the incoming application value when non-blank;
        otherwise keep whatever the matched existing student already has.
        """
        existing = (
            await self._student_registrations.get_by_id(student_id)
            if self._student_registrations is not None
            else None
        )

        def carry(new_value: str | None, existing_value: str | None) -> str | None:
            return new_value if new_value else existing_value

        return Student(
            student_id=student_id,
            academy_id=self._request_academy_id(),
            parent_id=app.parent_user_id,
            full_name=full_name,
            date_of_birth=carry(
                app.child_profile.date_of_birth, existing.date_of_birth if existing else None
            ),
            emergency_contact_name=carry(
                app.child_profile.emergency_contact_name,
                existing.emergency_contact_name if existing else None,
            ),
            emergency_contact_phone=carry(
                app.child_profile.emergency_contact_phone,
                existing.emergency_contact_phone if existing else None,
            ),
            medical_notes=carry(
                app.child_profile.medical_notes, existing.medical_notes if existing else None
            ),
            student_user_id=existing.student_user_id if existing else None,
        )

    async def _claim_review(
        self,
        app: Application,
        processing_status: str,
        now: datetime,
    ) -> Application:
        claimed = await self._apps.claim_for_review(
            app.application_id,
            processing_status,
            claim_token=str(new_ulid()),
            updated_at=now,
            stale_before=now - REVIEW_CLAIM_TTL,
        )
        if claimed is not None:
            return claimed
        raise ApplicationNotEditable(
            "Registration is already being reviewed; refresh and try again"
        )

    async def _claim_student_registration(self, student_id: str, app: Application) -> None:
        if self._student_registrations is None:
            return
        now = self._now()
        if not await self._student_registrations.claim_registration(
            student_id,
            app.application_id,
            claim_token=self._claim_token(app),
            claimed_at=now,
            stale_before=now - REVIEW_CLAIM_TTL,
        ):
            raise ApplicationNotEditable(
                "Another registration for this child is already being reviewed"
            )

    async def _release_student_registration(self, student_id: str, app: Application) -> None:
        if self._student_registrations is not None:
            await self._student_registrations.release_registration(
                student_id,
                app.application_id,
                claim_token=self._claim_token(app),
            )

    async def _assert_no_other_active_enrollment(
        self, student_id: str, expected_enrollment_id: str, session_id: str
    ) -> None:
        if self._student_registrations is None:
            return
        if await self._student_registrations.has_active_enrollment(
            student_id, exclude_enrollment_id=expected_enrollment_id, session_id=session_id
        ):
            raise ApplicationNotEditable(ALREADY_IN_THIS_CLASS)

    async def _renew_review_claim(self, app: Application) -> None:
        if not await self._apps.renew_review_claim(
            app.application_id,
            self._claim_token(app),
            claimed_at=self._now(),
        ):
            raise ApplicationNotEditable(
                "Registration review ownership changed; refresh and try again"
            )

    async def _complete_review(self, decided: Application, claimed: Application) -> None:
        if not await self._apps.complete_review(decided, claim_token=self._claim_token(claimed)):
            raise ApplicationNotEditable(
                "Registration review ownership changed; refresh and try again"
            )

    @staticmethod
    def _claim_token(app: Application) -> str:
        if not app.review_claim_token:
            raise ApplicationNotEditable("Registration review claim is missing")
        return app.review_claim_token

    def _review_claim_is_stale(self, app: Application) -> bool:
        if app.review_claimed_at is None:
            return True
        claimed_at = app.review_claimed_at
        if claimed_at.tzinfo is None:
            claimed_at = claimed_at.replace(tzinfo=UTC)
        now = self._now()
        if now.tzinfo is None:
            now = now.replace(tzinfo=UTC)
        return claimed_at <= (now - REVIEW_CLAIM_TTL)

    async def _record_event(
        self,
        *,
        event_id: str | None = None,
        event_type: EnrollmentLifecycleEventType,
        actor_id: str,
        session_id: str,
        student_id: str,
        reason: str,
        effective_at: datetime,
        enrollment_id: str | None = None,
        waitlist_id: str | None = None,
    ) -> None:
        if self._enrollment_events is None:
            return
        await self._enrollment_events.record(
            EnrollmentLifecycleEvent(
                event_id=event_id or str(new_ulid()),
                academy_id=self._request_academy_id(),
                event_type=event_type,
                enrollment_id=enrollment_id,
                waitlist_id=waitlist_id,
                session_id=session_id,
                student_id=student_id,
                actor_id=actor_id,
                reason=reason,
                effective_at=effective_at,
                occurred_at=self._now(),
            )
        )


class RefundExecutor(Protocol):
    """Narrow view of Billing's ``IssueRefund`` use case: refund the remaining
    captured amount of ``payment_id`` (``amount_cents=None`` semantics)."""

    async def refund_remaining(self, *, payment_id: str, reason: str) -> None: ...


class RegistrationPaymentQuery(Protocol):
    """Narrow view of Billing's payment repository for refundability checks."""

    async def get(self, payment_id: str) -> _RefundablePayment | None: ...


class _RefundablePayment(Protocol):
    @property
    def status(self) -> str: ...

    @property
    def amount_cents(self) -> int: ...

    @property
    def refunded_cents(self) -> int: ...


_REFUNDABLE_PAYMENT_STATUSES = frozenset({"succeeded", "partially_paid", "partially_refunded"})


class RegistrationDeclineRefunds:
    """`RegistrationRefundIssuer` adapter (issue #514).

    Decides whether the application's payment actually holds captured money
    before delegating to Billing's refund use case:

    - no payment record, never captured (pending/failed/expired/waived), or
      already fully refunded → no-op, the decline proceeds;
    - captured with a refundable remainder → refund it; any failure propagates
      so the decline is aborted and surfaced to the admin.
    """

    def __init__(
        self,
        *,
        payments: RegistrationPaymentQuery,
        refunds: RefundExecutor,
    ) -> None:
        self._payments = payments
        self._refunds = refunds

    async def refund_registration_payment(self, *, payment_id: str, reason: str) -> bool:
        payment = await self._payments.get(payment_id)
        if payment is None:
            logger.info(
                "Declining registration with payment_id=%s but no payment record; skipping refund",
                payment_id,
            )
            return False
        if payment.status not in _REFUNDABLE_PAYMENT_STATUSES:
            return False
        if payment.amount_cents <= 0 or payment.refunded_cents >= payment.amount_cents:
            return False
        await self._refunds.refund_remaining(payment_id=payment_id, reason=reason)
        return True


def compose_registration_decline_refunds(
    payments: RegistrationPaymentQuery,
    issue_refund: Any,
) -> RegistrationDeclineRefunds:
    """Wire the #514 decline refund over Billing's ``IssueRefund`` use case.

    Lives here rather than in ``composition/admin.py`` so that module stays one
    line per concern under the wiring line budget enforced by
    ``tests/structural/test_composition_is_wiring.py``.
    """

    class _RefundExecutor:
        async def refund_remaining(self, *, payment_id: str, reason: str) -> None:
            await issue_refund.execute(
                IssueRefundCommand(
                    payment_id=payment_id,
                    amount_cents=None,
                    reason=reason,
                    # One decline refund per payment: a retried decline replays
                    # it instead of tripping the keyless-duplicate 409 (#930).
                    idempotency_key="registration_declined",
                )
            )

    return RegistrationDeclineRefunds(payments=payments, refunds=_RefundExecutor())
