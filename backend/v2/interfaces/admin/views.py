"""Admin BFF view DTOs.

Admin-shaped — academy-wide read fields included. Per docs/security-matrix.md.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    EmailStr,
    Field,
    computed_field,
    field_validator,
    model_validator,
)

from backend.v2.contexts.enrollment.application.pricing_state import is_unpriced
from backend.v2.contexts.enrollment.application.use_cases.departure_reasons import (
    DepartureReasonCode,
)
from backend.v2.contexts.enrollment.application.use_cases.person_lifecycle import (
    PersonLifecycle,
)
from backend.v2.contexts.identity.application.update_academy_use_case import validate_https_url
from backend.v2.interfaces.dropoff_views import StaffDropoffCheckinView
from backend.v2.shared.auth.claims import Role
from backend.v2.shared.comms import MAX_ANNOUNCEMENT_BODY
from backend.v2.shared.comms.colour import _HEX as _HEX_COLOR_RE
from backend.v2.shared.comms.sender_identity import (
    validate_reply_to,
    validate_sender_name,
    validate_support_email,
)
from backend.v2.shared.security.external_url import InvalidExternalUrl, validate_external_url

# --- Directory ---


class AdminUserView(BaseModel):
    """One row of the admin user directory.

    ``role``/``roles`` are typed as the full domain ``Role`` (which includes
    ``student``) rather than the narrower set an admin may *assign*. A
    ``users`` doc can legitimately hold ``student`` next to ``parent`` or a
    staff role (a former student who later registered as a parent goes through
    ``ensure_parent_user`` and ends up with ``roles=["parent", "student"]``),
    and one such row must not 500 the whole list. The assignable set stays on
    the request models and query params below.
    """

    user_id: str
    email: EmailStr
    display_name: str
    role: Role
    status: str
    roles: list[Role] = []


class AdminUserDetailView(AdminUserView):
    phone: str | None = None
    linked_student_count: int = 0
    session_count: int = 0
    login_invite_sent_at: datetime | None = None


class LoginInviteOutcomeView(BaseModel):
    """Result of the automatic re-invite that follows an email edit (#436)."""

    status: Literal["not_needed", "sent", "failed"]
    sent_at: datetime | None = None
    error: str | None = None


class AdminUserUpdatedView(AdminUserDetailView):
    """PATCH /admin/users/{id} response.

    Superset of the detail view: the edit itself succeeded either way, but the
    admin also needs to know whether the user got a working set-password link.
    """

    login_invite: LoginInviteOutcomeView | None = None


class AdminUserList(BaseModel):
    users: list[AdminUserView]


class ModifyUserRoleRequest(BaseModel):
    role: Literal["admin", "coach", "assistant_coach", "parent", "owner", "billing", "front_desk"]
    reason: str = Field(default="Admin role change", min_length=1, max_length=500)


class AdminStudentView(BaseModel):
    student_id: str
    full_name: str
    parent_id: str
    parent_name: str | None = None
    parent_email: str | None = None
    # Issue #773: the derived person lifecycle, replacing the free-text
    # ``students.status`` that only the edit form ever wrote.
    lifecycle: PersonLifecycle = "never_enrolled"
    lifecycle_as_of: date | None = None
    active_session_count: int
    # Distinct active sessions and their names, capped server-side (issue #104).
    # The remainder beyond the cap is active_session_total - len(names).
    active_session_total: int = 0
    active_session_names: list[str] = Field(default_factory=list)
    last_seen_at: datetime | None = None
    attendance_rate: float | None = None
    dues_status: Literal["current", "due", "overdue"] = "current"
    #: Every live class is not billed: listed, but out of the headcount tiles.
    not_billed: bool = False


class AdminStudentSessionDiscountView(BaseModel):
    """Recurring tuition discount badge data for a student's session (issue #244)."""

    category: str
    category_label: str | None = None
    kind: str
    label: str
    gross_cents: int
    discount_cents: int
    net_cents: int
    status: str
    effective_start: date | None = None
    effective_end: date | None = None


class AdminStudentSessionSummaryView(BaseModel):
    enrollment_id: str
    session_id: str
    session_title: str
    location: str | None = None
    start_at: datetime | None = None
    end_at: datetime | None = None
    #: S27: the weekly pattern; ``start_at`` alone is the class's first date.
    days_of_week: list[str] = Field(default_factory=list)
    start_time: str | None = None
    end_time: str | None = None
    status: str
    pending_cancellation_at: datetime | None = None
    payment_mode: str | None = None
    subscription_status: str | None = None
    amount_cents: int | None = None
    #: Not billed (``billing_type`` outside the invoiced types, e.g. ``NoCharge``):
    #: the child attends but is never invoiced; reason/note when an admin set it.
    not_billed: bool = False
    not_billed_reason: str | None = None
    not_billed_note: str | None = None
    discount: AdminStudentSessionDiscountView | None = None
    # Issue #674: billing autopay axis on current rows; lifecycle facts on past rows.
    autopay_status: str | None = None
    cancelled_at: datetime | None = None
    withdrawal_date: datetime | None = None
    ended_at: datetime | None = None
    cancelled_by: str | None = None
    reason: str | None = None


class AdminStudentPaymentSummaryView(BaseModel):
    payment_id: str
    session_id: str | None = None
    period: str | None = None
    amount_cents: int
    paid_amount_cents: int
    balance_due_cents: int
    status: str
    payment_method: str | None = None
    invoice_number: str | None = None
    paid_at: datetime | None = None
    stripe_invoice_id: str | None = None
    stripe_payment_intent_id: str | None = None
    created_at: datetime


class AdminStudentCurrentPaymentSummaryView(BaseModel):
    amount_cents: int
    source: Literal["invoice"]
    status: str
    period: str | None = None
    payment_id: str | None = None
    session_id: str | None = None
    session_title: str | None = None


class AdminStudentRecentAttendanceView(BaseModel):
    session_id: str | None = None
    date: str | None = None
    status: str
    marked_at: datetime | None = None
    class_session_id: str | None = None
    class_title: str | None = None
    class_start_at: datetime | None = None
    class_timezone: str | None = None
    occurrence_id: str | None = None
    previous_status: str | None = None
    corrected_at: datetime | None = None


class AdminStudentDetailView(AdminStudentView):
    date_of_birth: date | None = None
    level: str | None = None
    notes: str | None = None
    parent_phone: str | None = None
    parent_details: str | None = None
    previous_experience: str | None = None
    medical_notes: str | None = None
    emergency_contact_name: str | None = None
    emergency_contact_phone: str | None = None
    t_shirt_size: str | None = None
    waiver_status: Literal["signed", "missing", "unknown"] = "unknown"
    waiver_signed_at: datetime | None = None
    waiver_version: str | None = None
    recent_attendance: list[AdminStudentRecentAttendanceView] = Field(default_factory=list)
    enrolled_sessions: list[AdminStudentSessionSummaryView] = Field(default_factory=list)
    past_enrollments: list[AdminStudentSessionSummaryView] = Field(default_factory=list)
    payment_history: list[AdminStudentPaymentSummaryView] = Field(default_factory=list)
    current_payment: AdminStudentCurrentPaymentSummaryView | None = None
    outstanding_balance_cents: int = 0


class AdminStudentList(BaseModel):
    students: list[AdminStudentView]
    next_cursor: str | None = None
    # Issue #773: counts over the whole directory, not the loaded page, so the
    # summary tiles stop reporting "Paused: 0" for an academy with paused kids.
    lifecycle_counts: dict[str, int] = Field(default_factory=dict)


class UpdateAdminStudentRequest(BaseModel):
    full_name: str | None = Field(default=None, min_length=1, max_length=120)
    date_of_birth: date | None = None
    # Issue #773: no ``status``. A person's state is derived from their
    # enrollments; hand-editing it is what made the field a lie.
    parent_id: str | None = Field(default=None, min_length=1, max_length=120)
    notes: str | None = Field(default=None, max_length=2000)
    previous_experience: str | None = Field(default=None, max_length=1000)
    medical_notes: str | None = Field(default=None, max_length=1000)
    emergency_contact_name: str | None = Field(default=None, max_length=120)
    emergency_contact_phone: str | None = Field(default=None, max_length=40)
    t_shirt_size: str | None = Field(default=None, max_length=20)
    reason: str = Field(default="admin profile update", min_length=1, max_length=500)


class ChangeAdminStudentParentRequest(BaseModel):
    parent_id: str = Field(min_length=1, max_length=120)
    reason: str = Field(min_length=1, max_length=500)


class AdminStudentParentSummaryView(BaseModel):
    parent_id: str
    display_name: str
    email: EmailStr
    phone: str | None = None


class AdminStudentParentChangeView(BaseModel):
    student_id: str
    parent: AdminStudentParentSummaryView
    previous_parent_id: str | None = None
    warnings: list[str] = []
    impact_counts: dict[str, int] = {}
    rehomed_counts: dict[str, int] = {}


class UpdateAdminUserRequest(BaseModel):
    email: str | None = Field(default=None, max_length=254)
    display_name: str | None = Field(default=None, min_length=1, max_length=120)
    phone: str | None = Field(default=None, max_length=40)
    status: str | None = Field(default=None, max_length=32)
    reason: str = Field(default="admin user update", min_length=1, max_length=500)


class UpdateAdminUserRoleRequest(BaseModel):
    role: Literal["admin", "coach", "assistant_coach", "parent", "owner", "billing", "front_desk"]
    reason: str = Field(default="admin role change", min_length=1, max_length=500)


class CreateAdminUserRequest(BaseModel):
    role: Literal["admin", "coach", "assistant_coach", "parent", "owner", "billing", "front_desk"]
    display_name: str = Field(min_length=1, max_length=120)
    email: str = Field(min_length=1, max_length=254)
    phone: str | None = Field(default=None, max_length=40)
    reason: str = Field(default="manual user creation", min_length=1, max_length=500)


class BulkInviteItem(BaseModel):
    email: str = Field(min_length=1, max_length=254)
    display_name: str = Field(min_length=1, max_length=120)


class BulkInviteRequest(BaseModel):
    users: list[BulkInviteItem] = Field(min_length=1, max_length=100)
    reason: str = Field(default="bulk parent invite", min_length=1, max_length=500)


class BulkInviteResultItem(BaseModel):
    email: str
    status: Literal["created", "skipped", "failed"]
    user_id: str | None = None
    detail: str | None = None


class BulkInviteResponse(BaseModel):
    created: int
    skipped: int
    failed: int
    results: list[BulkInviteResultItem]


class LoginInviteResponse(BaseModel):
    sent_at: datetime


class StudentLoginInviteRequest(BaseModel):
    """UIM12: admin-supplied email to provision a student's own login."""

    email: str = Field(min_length=1, max_length=254)
    display_name: str | None = Field(default=None, max_length=120)
    reason: str = Field(default="student login invite", min_length=1, max_length=500)


# --- Session Type Billing ---


class SessionTypeView(BaseModel):
    session_type_id: str
    name: str
    description: str | None = None
    price_cents: int
    billing_period: Literal["monthly", "per_session"]
    overage_rate_cents: int | None = None
    is_active: bool
    # Pricing page (Settings overhaul PR 11b). "monthly" = 4 classes per
    # weekly slot, 5th date free (today's rule, and every stored plan).
    plan_type: Literal["monthly", "per_session"] = "monthly"
    created_at: datetime
    updated_at: datetime


class SessionTypeList(BaseModel):
    session_types: list[SessionTypeView]


class CreateSessionTypeRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    price_cents: int = Field(ge=0)
    billing_period: Literal["monthly", "per_session"] = "monthly"
    overage_rate_cents: int | None = Field(default=None, ge=0)
    # Only "monthly" for now: "per_session" plans are a later phase.
    plan_type: Literal["monthly"] = "monthly"


class UpdateSessionTypeRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    price_cents: int | None = Field(default=None, ge=0)
    billing_period: Literal["monthly", "per_session"] | None = None
    overage_rate_cents: int | None = Field(default=None, ge=0)
    is_active: bool | None = None
    # Only "monthly" for now: "per_session" plans are a later phase.
    plan_type: Literal["monthly"] | None = None


class StudentBillingEnrollmentView(BaseModel):
    enrollment_id: str
    student_id: str
    parent_id: str
    session_type_id: str
    stripe_subscription_id: str | None = None
    billing_start_date: datetime
    status: Literal["active", "paused", "cancelled", "transferred_out"]
    override_price_cents: int | None = None
    enrolled_at: datetime
    updated_at: datetime


class StudentBillingEnrollmentList(BaseModel):
    enrollments: list[StudentBillingEnrollmentView]


class MoveBillingEnrollmentRequest(BaseModel):
    to_session_type_id: str = Field(min_length=1)
    move_date: datetime
    period_start: datetime
    period_end: datetime
    reason: str | None = Field(default=None, max_length=500)


class SessionTypeProrationView(BaseModel):
    credit_cents: int
    charge_cents: int
    net_cents: int
    remaining_days: int
    total_days: int
    proration_ratio: str
    from_session_type_id: str | None
    to_session_type_id: str
    policy_version: str


class MoveBillingEnrollmentResponse(BaseModel):
    enrollment: StudentBillingEnrollmentView
    proration: SessionTypeProrationView
    stripe_invoice_id: str | None = None


class OverrideStudentPriceRequest(BaseModel):
    override_price_cents: int | None = Field(default=None, ge=0)


# --- Sessions ---


class AdminSessionView(BaseModel):
    session_id: str
    coach_id: str
    coach_name: str | None = None
    # Assistant coaches (role ``assistant_coach``), resolved like coach_name.
    assistant_coach_ids: list[str] = Field(default_factory=list)
    assistant_coach_names: list[str] = Field(default_factory=list)
    title: str
    location: str
    start_at: datetime
    end_at: datetime
    capacity: int
    amount_cents: int | None = None
    status: Literal["scheduled", "cancelled", "completed"]
    #: Seats taken, not-billed children included (they still take a seat).
    enrolled_count: int = 0
    #: How many of ``enrolled_count`` are not billed.
    not_billed_count: int = 0
    waitlist_count: int = 0
    days_of_week: list[str] = Field(default_factory=list)
    start_time: str | None = None
    end_time: str | None = None
    timezone: str | None = None
    # Communication pack (#613)
    whatsapp_group_link: str | None = None
    venue_address: str | None = None
    parking_notes: str | None = None
    what_to_bring: str | None = None
    arrival_minutes_before: int | None = None
    coach_contact_policy: str | None = None
    absence_policy: str | None = None
    # Set only by the all-classes list (``window=all``), on the academy's clock.
    phase: Literal["active", "upcoming", "ended"] | None = None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def unpriced(self) -> bool:
        """S10: no fee was ever set (``None``); a free class (``0``) is priced."""
        return is_unpriced(self.amount_cents)


class AdminSessionList(BaseModel):
    sessions: list[AdminSessionView]


class AdminCoachAttendanceView(BaseModel):
    attendance_id: str
    occurrence_id: str
    coach_id: str
    status: Literal["present", "absent"]
    role: Literal["lead", "assistant"]
    source: Literal["coach_self", "admin"]
    marked_by: str
    marked_at: datetime
    rate_override_minor: int | None = None
    note: str = ""


class AdminSessionOccurrenceView(BaseModel):
    occurrence_id: str
    session_id: str
    start_at: datetime
    end_at: datetime
    status: Literal["scheduled", "cancelled", "completed"]
    # Issue #671: why this date is off, and when it was called off. Both stay
    # None for a live date; a whole-session cancel (#467) sets the reason only.
    cancellation_reason: str | None = None
    cancelled_at: datetime | None = None
    scheduled_coach_id: str
    actual_coach_id: str | None = None
    substitute_coach_id: str | None = None
    attendance_marked_count: int = 0
    attendance_marked_by: list[str] = Field(default_factory=list)
    attendance_last_marked_at: datetime | None = None
    coach_attendance: list[AdminCoachAttendanceView] = Field(default_factory=list)


class AdminSessionOccurrenceList(BaseModel):
    occurrences: list[AdminSessionOccurrenceView]


class UpdateSessionOccurrenceCoachRequest(BaseModel):
    actual_coach_id: str | None = None
    substitute_coach_id: str | None = None
    reason: str


class UpdateOccurrenceCoachAttendanceRequest(BaseModel):
    coach_id: str
    status: Literal["present", "absent"]
    role: Literal["lead", "assistant"] = "lead"
    rate_override_minor: int | None = Field(default=None, ge=0)
    note: str = ""
    override_reason: str | None = None
    """Force the edit through an approved or paid payout period (#821). Honoured
    only for owners; the reason is written to the coach-attendance audit log."""


class CorrectStudentAttendanceRequest(BaseModel):
    status: Literal["present", "absent", "late"]
    #: S25: required. A correction changes the class record families and
    #: reports read; the reason is the audit trail's only explanation.
    reason: str

    @field_validator("reason")
    @classmethod
    def _reason_not_blank(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("a reason is required to correct an attendance mark")
        return cleaned


class VoidStudentAttendanceRequest(BaseModel):
    """Void a recorded mark (#554). A reason is mandatory — the void hides the
    class from every report, so the explanation is the only trace a human
    reading the audit trail later has."""

    reason: str

    @field_validator("reason")
    @classmethod
    def _reason_not_blank(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("a reason is required to void an attendance mark")
        return cleaned


class AdminStudentAttendanceView(BaseModel):
    attendance_id: str
    occurrence_id: str
    session_id: str
    student_id: str
    #: S25: resolved inside the tenant; "Former student" when it no longer is.
    student_name: str | None = None
    # "voided" (#554) is a read-only outcome of the void route; the correct
    # route still only accepts the three real marks.
    status: Literal["present", "absent", "late", "voided"]
    previous_status: Literal["present", "absent", "late", "voided"] | None = None
    corrected_by: str | None = None
    corrected_at: datetime | None = None
    correction_reason: str | None = None
    marked_by: str | None = None
    marked_at: datetime | None = None


class AdminOccurrenceDropoffView(BaseModel):
    """Drop-off breakdown for the class date. Expected = roster (active
    enrollments plus make-up / trial rows); ``checkins`` are every parent
    report with its state, actor names and server timestamps."""

    enabled: bool
    expected_student_ids: list[str]
    expected_count: int
    pending_count: int
    confirmed_count: int
    checkins: list[StaffDropoffCheckinView]


class AdminStudentAttendanceList(BaseModel):
    attendance: list[AdminStudentAttendanceView]
    # None when drop-off check-in is not composed (or the date is unknown).
    dropoff: AdminOccurrenceDropoffView | None = None


def _validated_group_link(value: str | None) -> str | None:
    """422 at the boundary instead of a 400 out of the domain (#613).

    Same policy object as the domain validator on purpose — one scheme
    allowlist, enforced twice. This copy exists only so a bad paste reads as a
    field error on the form rather than a generic API failure.
    """
    try:
        return validate_external_url(value, field_label="WhatsApp group link")
    except InvalidExternalUrl as exc:
        raise ValueError(str(exc)) from exc


class CommunicationPackFields(BaseModel):
    """The optional per-session onboarding facts (#613).

    Shared by the create and edit request models so the two cannot drift; the
    email renders each block only when its field is populated.
    """

    whatsapp_group_link: str | None = Field(default=None, max_length=2048)
    venue_address: str | None = Field(default=None, max_length=500)
    parking_notes: str | None = Field(default=None, max_length=500)
    what_to_bring: str | None = Field(default=None, max_length=500)
    arrival_minutes_before: int | None = Field(default=None, ge=0, le=120)
    coach_contact_policy: str | None = Field(default=None, max_length=500)
    absence_policy: str | None = Field(default=None, max_length=1000)

    @field_validator("whatsapp_group_link")
    @classmethod
    def _check_group_link(cls, value: str | None) -> str | None:
        return _validated_group_link(value)


class CreateSessionRequest(CommunicationPackFields):
    coach_id: str
    title: str
    location: str
    start_at: datetime | None = None
    end_at: datetime | None = None
    capacity: int
    amount_cents: int | None = Field(default=None, ge=0)
    days_of_week: list[str] = Field(default_factory=list)
    start_time: str | None = None
    end_time: str | None = None
    timezone: str | None = None
    assistant_coach_ids: list[str] = Field(default_factory=list)


class EditSessionRequest(CommunicationPackFields):
    coach_id: str | None = None
    title: str | None = None
    location: str | None = None
    start_at: datetime | None = None
    end_at: datetime | None = None
    capacity: int | None = Field(default=None, ge=1)
    amount_cents: int | None = Field(default=None, ge=0)
    days_of_week: list[str] | None = None
    start_time: str | None = None
    end_time: str | None = None
    timezone: str | None = None
    # None = unchanged; [] = clear every assistant.
    assistant_coach_ids: list[str] | None = None
    reason: str | None = None


class WelcomeEmailPreviewView(BaseModel):
    """``GET /admin/sessions/{id}/welcome-email-preview``: the real email, unsent."""

    subject: str
    html: str


class AchNoticeRecipientView(BaseModel):
    parent_id: str
    name: str | None = None
    payment_method: str | None = None


class AchNoticePreviewView(BaseModel):
    """``GET /admin/billing/ach-notice/preview``: the autopay date-change notice,
    rendered and never sent, with the autopay families it is meant for (L8)."""

    subject: str
    html: str
    recipients: list[AchNoticeRecipientView]


class SetSessionAssistantsRequest(BaseModel):
    """Body of ``PUT /admin/sessions/{id}/assistants`` (dedicated editor)."""

    assistant_coach_ids: list[str] = Field(default_factory=list, max_length=20)
    reason: str | None = Field(default=None, max_length=500)


class CancelSessionOccurrenceRequest(BaseModel):
    """Admin "cancel this date" body (#671)."""

    reason: str = Field(min_length=1, max_length=500)
    #: ``False`` records the cancellation without emailing anyone — for a date
    #: the academy has already announced by WhatsApp or in person.
    notify: bool = True


class CancelSessionOccurrenceResponse(BaseModel):
    occurrence: AdminSessionOccurrenceView
    affected_enrollment_ids: list[str] = Field(default_factory=list)
    roster_entries_removed: int = 0
    makeups_reopened: int = 0
    #: Approved trials that were assigned to this date and are pending again (#671).
    trials_reopened: int = 0
    credits_issued: int = 0
    #: #1207: the date's credits in total, and skip reason → families, so the
    #: admin sees "nobody was owed" (a free extra class) as plainly as a credit.
    credit_total_cents: int = 0
    credit_skips: dict[str, int] = Field(default_factory=dict)
    billing_result: str | None = None
    notified: bool = False


class CreditMissedClassRequest(BaseModel):
    """Credit a missed class (#1207): record a PAST date as no class."""

    reason: str = Field(min_length=1, max_length=500)
    #: Preview only: price every family, write nothing.
    dry_run: bool = False


class MissedClassFamilyView(BaseModel):
    enrollment_id: str
    student_id: str | None = None
    student_name: str | None = None
    amount_cents: int = 0
    #: would_credit | already_credited | skipped:<reason>
    outcome: str


class CreditMissedClassResponse(BaseModel):
    occurrence_id: str
    start_at: datetime
    dry_run: bool
    #: Per family on a preview; empty once confirmed (the totals below say it).
    families: list[MissedClassFamilyView] = Field(default_factory=list)
    credits_issued: int = 0
    credit_total_cents: int = 0
    credit_skips: dict[str, int] = Field(default_factory=dict)
    #: The coach's payout covering the date needs a hand fix or a recompute.
    payroll_flag: str | None = None
    #: Preview only: billing never laid out this date; confirming is refused.
    schedule_changed: bool = False
    billing_result: str | None = None
    #: Confirm only: one-time seats (make-ups, trials) the date no longer holds
    #: and the requests reopened so the family can book again (#1209 item 4).
    roster_entries_removed: int = 0
    makeups_reopened: int = 0
    trials_reopened: int = 0


class CloseAcademyDatesRequest(BaseModel):
    """Academy-wide closure: every class from ``start_date`` to ``end_date``
    (academy-local, inclusive) is cancelled in one step."""

    start_date: date
    end_date: date
    reason: str = Field(min_length=1, max_length=500)
    notify: bool = True
    #: Preview only: list the class dates, cancel nothing.
    dry_run: bool = False


class ClosureDateView(BaseModel):
    occurrence_id: str
    session_id: str
    session_title: str | None = None
    start_at: datetime
    status: Literal["cancelled", "would_cancel", "skipped"]
    skip_reason: str | None = None
    credits_issued: int = 0
    billing_warning: str | None = None


class CloseAcademyDatesResponse(BaseModel):
    dates: list[ClosureDateView] = Field(default_factory=list)
    cancelled: int = 0
    skipped: int = 0
    credits_issued: int = 0
    families_affected: int = 0
    families_notified: int = 0
    notice_failed: bool = False
    #: Academy timezone, so the page shows class times as the academy reads them.
    timezone: str


class UpdateOccurrenceReplacementRequest(BaseModel):
    replacement_coach_id: str | None = None
    reason: str | None = None


class AddSessionReplacementRequest(BaseModel):
    date: date
    replacement_coach_id: str
    reason: str | None = None


# --- Enrollments ---


class AdminEnrollmentView(BaseModel):
    enrollment_id: str
    session_id: str
    student_id: str
    student_name: str
    full_name: str
    parent_id: str
    #: Display name of the parent on file, for the departure dialogs' "who gets
    #: emailed" line. None when the parent has no display_name set.
    parent_name: str | None = None
    status: str
    # Issue #675: parent end-of-period cancel pending; still on the roster.
    pending_cancellation_at: datetime | None = None
    enrolled_at: datetime | None = None
    level: str | None = None
    pathway_program_id: str | None = None
    pathway_level_id: str | None = None
    pathway_level_sequence: int | None = None
    pathway_level_name: str | None = None
    pathway_placement_status: str = "unplaced"
    pathway_skills_total: int = 0
    pathway_skills_completed: int = 0
    pathway_skills_ready_for_test: int = 0
    pathway_completion_percentage: int = 0
    pathway_next_action: str = "place_in_level"
    dues_status: Literal["current", "due", "overdue"] = "current"
    #: Attends but is never invoiced (``billing_type`` NoCharge/Waived): on the
    #: roster, out of the "In session" headcount.
    not_billed: bool = False
    #: Latest lifecycle event on this seat (L2 A0-12), so the roster needs no
    #: per-row history request. None when the seat has no events.
    latest_event_type: str | None = None
    latest_event_date: str | None = None
    #: Pay-first roster add (2026-12-08): set while the seat waits on the
    #: first month's invoice; ``status`` then reads ``pending_payment``.
    hold_id: str | None = None
    invoice_id: str | None = None
    amount_cents: int | None = None
    payment_due_by: datetime | None = None


class AdminEnrollmentList(BaseModel):
    enrollments: list[AdminEnrollmentView]


class EditRosterAddRequest(BaseModel):
    session_id: str
    student_id: str
    parent_id: str
    full_name: str
    #: D-10: optional pathway level; omitted means the first level.
    start_level_id: str | None = None
    #: Pay-first (2026-12-08). ``payment_link``: hold the seat 48h and email
    #: the family the prorated first month; active once paid.
    #: ``record_payment``: staff took the money now; recorded, then active.
    #: ``free``: owner only; active now and marked Not billed.
    billing_mode: Literal["payment_link", "record_payment", "free"] = "payment_link"
    payment_method: Literal["cash", "check", "zelle", "venmo", "bank_transfer", "other"] = "cash"
    reference_number: str | None = Field(default=None, max_length=120)
    #: ``record_payment``: the amount staff took, as shown to them. The add
    #: is refused (and the seat freed) when the first month prices otherwise.
    amount_received_cents: int | None = Field(default=None, ge=0)
    free_reason: Literal["owner_child", "coach_child", "scholarship", "other"] = "scholarship"


class PendingSeatView(BaseModel):
    hold_id: str
    session_id: str
    student_id: str
    student_name: str
    parent_id: str
    source: str
    status: str
    invoice_id: str | None = None
    amount_cents: int = 0
    period: str | None = None
    expires_at: datetime
    created_at: datetime


class PendingSeatList(BaseModel):
    pending: list[PendingSeatView]


class TransferEnrollmentRequest(BaseModel):
    target_session_id: str
    effective_date: date
    reason: str | None = None


class CopySessionRequest(BaseModel):
    """A0-8 Copy class. Omitted schedule fields keep the source class's."""

    title: str = Field(min_length=1, max_length=200)
    days_of_week: list[str] | None = None
    start_time: str | None = None
    end_time: str | None = None
    copy_roster: bool = False


class CopiedRosterRowView(BaseModel):
    student_id: str
    full_name: str
    ok: bool
    error_code: str | None = None
    message: str | None = None


class CopySessionResponse(BaseModel):
    session: AdminSessionView
    #: False when an admin (not the owner) copied a priced class: the copy is
    #: unpriced until the owner sets the fee, as with Create.
    price_copied: bool
    roster: list[CopiedRosterRowView]


class BulkTransferEnrollmentsRequest(BaseModel):
    """A0-8: move several roster rows to one class in one request."""

    enrollment_ids: list[str] = Field(min_length=1, max_length=100)
    target_session_id: str
    effective_date: date
    reason: str | None = None


class BulkTransferRowView(BaseModel):
    enrollment_id: str
    ok: bool
    error_code: str | None = None
    message: str | None = None


class BulkTransferEnrollmentsResponse(BaseModel):
    results: list[BulkTransferRowView]
    moved_count: int
    failed_count: int


class OverrideEnrollmentFeeRequest(BaseModel):
    amount_cents: int | None = Field(default=None, ge=0)
    reason: str | None = Field(default=None, max_length=500)


class PauseEnrollmentRequest(BaseModel):
    effective_date: date
    resume_on: date | None = None
    review_on: date | None = None
    reason: str | None = None

    @model_validator(mode="after")
    def _requires_resume_or_review(self) -> PauseEnrollmentRequest:
        if self.resume_on is None and self.review_on is None:
            raise ValueError("resume_on or review_on is required")
        return self


class WithdrawEnrollmentRequest(BaseModel):
    effective_date: date
    outcome: Literal["credit", "refund", "adjustment"] = "credit"
    reason: str = Field(min_length=1, max_length=500)
    #: Issue #775: the structured "why". Optional so an older client (or a
    #: script) can still drop a student with a note alone.
    reason_code: DepartureReasonCode | None = None
    #: Issue #820: the academy's ``no_credit_end_of_period`` departure policy.
    #: When true the drop is SCHEDULED for the end of the academy-local month
    #: instead of taking effect now, and ``effective_date`` is ignored — the
    #: period end is computed server-side so it can never disagree with the
    #: month billing charges for. Default false keeps every existing client
    #: (and the other two policy values) on the immediate path.
    defer_to_period_end: bool = False


class RemoveEnrollmentRequest(BaseModel):
    effective_date: date
    reason: str = Field(min_length=1, max_length=500)


# --- Waitlist ---


class AdminWaitlistEntry(BaseModel):
    waitlist_id: str
    session_id: str
    student_id: str
    parent_id: str
    # #860: the queue rendered `parent_id` verbatim. The read joins the
    # parent's display name; null when the user doc no longer resolves.
    parent_name: str | None = None
    joined_at: datetime
    full_name: str = "(unknown)"
    position: int = 0
    added_at: datetime | None = None
    status: str
    # X2: set while ``status == "offered"`` — the seat is held for this
    # family until then, then the hourly sweep offers it onward.
    offer_expires_at: datetime | None = None
    # X2: False = the class was full of holds; a hold is reclaimed only if
    # this family confirms (no seat is held for them meanwhile).
    offer_holds_seat: bool = True


class AdminWaitlistList(BaseModel):
    entries: list[AdminWaitlistEntry]
    waitlist: list[AdminWaitlistEntry]


class AdminGlobalWaitlistSessionView(BaseModel):
    session_id: str
    title: str
    location: str
    start_at: datetime
    capacity: int
    enrolled_count: int = 0
    waitlist_count: int = 0
    # X2: seats held for a family that has not answered yet.
    offered_count: int = 0
    entries: list[AdminWaitlistEntry]


class AdminGlobalWaitlistList(BaseModel):
    total_waitlisted: int
    total_offered: int = 0
    sessions: list[AdminGlobalWaitlistSessionView]


class AdminPauseRequestView(BaseModel):
    pause_request_id: str
    enrollment_id: str
    parent_id: str
    parent_name: str | None = None
    parent_email: str | None = None
    student_id: str | None = None
    student_name: str | None = None
    session_id: str | None = None
    session_title: str | None = None
    session_location: str | None = None
    session_start_at: datetime | None = None
    session_end_at: datetime | None = None
    period: str
    pause_kind: str = "fixed"
    resume_on: date | None = None
    review_on: date | None = None
    reason: str
    status: str
    created_at: datetime
    decided_at: datetime | None = None
    decided_by: str | None = None


class AdminPauseRequestList(BaseModel):
    requests: list[AdminPauseRequestView]


# --- Billing ---


class AdminPaymentView(BaseModel):
    payment_id: str
    invoice_id: str | None = None
    parent_id: str
    parent_name: str | None = None
    student_id: str | None = None
    student_name: str | None = None
    enrollment_id: str | None = None
    session_id: str | None
    period: str | None = None
    amount_cents: int
    discount_cents: int = 0
    final_amount_cents: int | None = None
    amount_received_cents: int = 0
    paid_amount_cents: int = 0
    balance_due_cents: int | None = None
    overpayment_credit_cents: int = 0
    currency: str
    status: str
    refunded_cents: int
    invoice_number: str | None = None
    payment_method: str | None = None
    stripe_linked: bool = False
    stripe_customer_id: str | None = None
    stripe_checkout_session_id: str | None = None
    stripe_subscription_id: str | None = None
    stripe_invoice_id: str | None = None
    stripe_payment_intent_id: str | None = None
    reconciliation_status: str | None = None
    # Soft-void trail (#619). Present only on voided rows, which the list hides
    # unless `include_voided=true`.
    void_reason: str | None = None
    voided_at: datetime | None = None
    voided_by: str | None = None
    # Stripe dispute (chargeback) on this payment (#980); absent when never disputed.
    dispute_id: str | None = None
    dispute_status: str | None = None
    dispute_reason: str | None = None
    dispute_amount_cents: int | None = None
    dispute_outcome: str | None = None
    disputed_at: datetime | None = None
    created_at: datetime
    paid_at: datetime | None = None


class AdminPaymentList(BaseModel):
    payments: list[AdminPaymentView]
    total: int | None = None
    limit: int | None = None
    offset: int | None = None


class AdminPaymentFeedItem(BaseModel):
    payment_id: str
    parent_id: str
    parent_name: str | None = None
    amount_cents: int
    refunded_cents: int = 0
    currency: str = "usd"
    status: str
    payment_method: str | None = None
    paid_at: datetime


class AdminPaymentFeedResponse(BaseModel):
    payments: list[AdminPaymentFeedItem]


class AdminFamilyLastPaymentRow(BaseModel):
    parent_id: str
    parent_name: str | None = None
    last_paid_at: datetime
    amount_cents: int
    payment_method: str | None = None
    status: str


class AdminFamilyLastPaymentsResponse(BaseModel):
    rows: list[AdminFamilyLastPaymentRow]


class IssueRefundRequest(BaseModel):
    payment_id: str
    amount_cents: int | None = None
    reason: str = "admin_initiated"


class GenerateMonthlyPaymentsRequest(BaseModel):
    period: str | None = None
    month: str | None = Field(default=None, description="Deprecated alias for 'period'")

    @model_validator(mode="after")
    def _coerce_period(self) -> GenerateMonthlyPaymentsRequest:
        if self.period is None:
            if self.month is None:
                raise ValueError("'period' (or deprecated alias 'month') is required")
            self.period = self.month
        return self


class MonthlyGenerationSkippedDetailView(BaseModel):
    enrollment_id: str
    student_id: str
    student_name: str | None = None
    reason_code: str
    source: str
    billing_period: str
    resume_on: str | None = None
    review_on: str | None = None
    expires_on: str | None = None
    needs_review: bool = False
    metadata: dict[str, str] = Field(default_factory=dict)


class GenerateMonthlyPaymentsResponse(BaseModel):
    created: int
    skipped_existing: int = 0
    skipped_no_charge: int = 0
    skipped_autopay: int = 0
    skipped_paused: int = 0
    skipped_reviewed: int = 0
    repaired_orphan_keys: int = 0
    repaired_partial_invoices: int = 0
    failed_repair: int = 0
    skipped_details: list[MonthlyGenerationSkippedDetailView] = Field(default_factory=list)


class MarkPaymentPaidRequest(BaseModel):
    payment_method: Literal["cash", "check", "zelle", "venmo", "bank_transfer", "other"] = "cash"
    amount_received_cents: int | None = Field(default=None, gt=0)
    reference_number: str | None = None
    notes: str = ""
    payment_date: date | None = None


class ReconcileStripeBillingRequest(BaseModel):
    parent_id: str
    enrollment_id: str
    stripe_customer_id: str | None = None
    stripe_checkout_session_id: str
    reason: str = Field(min_length=8)


class ReconcileStripeBillingResponse(BaseModel):
    ok: bool
    mismatch_state: str | None = None
    payment_id: str | None = None
    stripe_customer_id: str | None = None
    stripe_checkout_session_id: str | None = None
    stripe_subscription_id: str | None = None
    stripe_invoice_id: str | None = None
    stripe_payment_intent_id: str | None = None
    audit_id: str


class BillingReconciliationMismatchView(BaseModel):
    code: str
    message: str
    stripe_value: Any | None = None
    local_value: Any | None = None


class BillingManualReviewCandidateView(BaseModel):
    invoice_id: str
    parent_id: str
    student_id: str | None = None
    enrollment_id: str | None = None
    period: str | None = None
    amount_cents: int
    currency: str
    status: str
    reason: str


class BillingReconciliationReportResponse(BaseModel):
    result: str
    stripe_invoice_id: str | None = None
    payment_intent_id: str | None = None
    stripe_customer_id: str | None = None
    local_invoice_id: str | None = None
    ledger_payment_id: str | None = None
    payment_allocation_id: str | None = None
    mismatches: list[BillingReconciliationMismatchView] = Field(default_factory=list)
    manual_review_candidates: list[BillingManualReviewCandidateView] = Field(default_factory=list)
    checked_at: datetime


class BillingWebhookEventView(BaseModel):
    event_id: str
    event_type: str
    status: Literal["received", "processing", "processed", "failed", "quarantined"] | str
    object_id: str | None = None
    object_type: str | None = None
    received_at: datetime | None = None
    last_attempt_at: datetime | None = None
    retry_count: int = 0
    error_message: str | None = None


class BillingWebhookQueueResponse(BaseModel):
    events: list[BillingWebhookEventView]


class ApplyPaymentDiscountRequest(BaseModel):
    discount_cents: int
    reason: str = Field(min_length=1)


class SetTuitionDiscountRequest(BaseModel):
    """Create/replace the active recurring tuition discount for an enrollment (#244)."""

    student_id: str
    category: Literal["owner_child", "coach_child", "scholarship", "sibling", "other"]
    category_label: str | None = None
    kind: Literal["waiver", "percent", "amount_off", "fixed_net"]
    percent_bps: int | None = None
    amount_off_cents: int | None = None
    fixed_net_cents: int | None = None
    effective_start: date
    effective_end: date | None = None
    note: str | None = None

    @model_validator(mode="after")
    def _validate_policy_shape(self) -> SetTuitionDiscountRequest:
        if self.category == "other" and not (self.category_label or "").strip():
            raise ValueError("category_label is required when category is 'other'")
        if self.kind == "percent":
            if self.percent_bps is None or not (0 < self.percent_bps <= 10000):
                raise ValueError("percent_bps must be in (0, 10000]")
        if self.kind == "amount_off" and (
            self.amount_off_cents is None or self.amount_off_cents < 0
        ):
            raise ValueError("amount_off_cents must be >= 0")
        if self.kind == "fixed_net" and (self.fixed_net_cents is None or self.fixed_net_cents < 0):
            raise ValueError("fixed_net_cents must be >= 0")
        if self.effective_end is not None and self.effective_end < self.effective_start:
            raise ValueError("effective_end must be >= effective_start")
        return self


class AdminEnrollmentQuoteRequest(BaseModel):
    student_id: str | None = None
    session_id: str
    start_date: str | None = None


class AdminEnrollmentQuoteResponse(BaseModel):
    snapshot_id: str
    quote_expires_at: datetime | None = None
    amount_due_cents: int
    monthly_price_cents: int
    billing_period: str
    total_eligible_classes_this_month: int
    billable_remaining_classes_this_month: int
    formula: str
    included_occurrence_ids: list[str]
    excluded_occurrences: dict[str, str]
    policy_version: str
    settings_version: str
    schedule_signature: str | None = None


class WithdrawalCreditPreviewRequest(BaseModel):
    withdrawal_date: datetime


class WithdrawalCreditPreviewResponse(BaseModel):
    credit_amount_cents: int
    display_amount: str
    total_classes: int
    unused_classes: int
    formula: str
    message: str
    no_credit_reason: str | None = None


# --- Invoices ---


class InvoiceLineDto(BaseModel):
    line_id: str | None = None
    invoice_id: str | None = None
    line_type: str | None = None
    description: str
    quantity: int | None = None
    unit_amount_cents: int | None = None
    amount_cents: int
    source_type: str | None = None
    source_id: str | None = None


class InvoiceDto(BaseModel):
    invoice_number: str = ""
    period: str
    lines: list[InvoiceLineDto] = []
    total_cents: int = 0
    paid_cents: int = 0
    balance_cents: int = 0
    status: str = "open"


class InvoicesResponse(BaseModel):
    invoices: list[InvoiceDto]


class InvoiceAllocationDto(BaseModel):
    payment_id: str
    amount_cents: int


class InvoiceCreditUsageDto(BaseModel):
    credit_id: str
    amount_cents: int


class InvoiceDetailResponse(BaseModel):
    invoice_id: str | None = None
    invoice_number: str
    period: str
    lines: list[InvoiceLineDto]
    subtotal_cents: int | None = None
    discount_cents: int | None = None
    total_cents: int | None = None
    balance_due_cents: int | None = None
    due_amount_cents: int
    paid_amount_cents: int
    status: str
    allocations: list[InvoiceAllocationDto] = []
    credit_usage: list[InvoiceCreditUsageDto] = []
    invoice_pdf_artifact_id: str | None = None
    receipt_artifact_id: str | None = None
    # delivery axis (separate from financial status)
    delivery_status: str = "not_sent"
    sent_at: datetime | None = None
    last_sent_at: datetime | None = None
    # Resend provider message id for the most recent successful send; lets the
    # admin panel deep-link to the Resend delivery record.
    email_provider_message_id: str | None = None


class SendInvoiceResponse(BaseModel):
    invoice_id: str
    delivery_status: str
    sent_at: datetime | None = None
    last_sent_at: datetime | None = None
    checkout_url: str | None = None
    #: Set when the pay link was attempted and failed (Stripe error, or the
    #: academy's connected account cannot receive charges). When set, no parent
    #: email was sent and delivery_status is "delivery_failed" (issue #426).
    checkout_failure_code: str | None = None


class ChargeAutopayRequest(BaseModel):
    """Optional body for an admin-initiated charge.

    ``reason`` is what the admin typed into the confirmation dialog; it travels
    with the charge so the family timeline can say why the card was run.
    """

    reason: str | None = None
    # Client-supplied so a retried submit is the same charge, not a second one.
    request_id: str | None = None


class ChargeAutopayResponse(BaseModel):
    invoice_id: str
    success: bool
    status: str
    balance_due_cents: int
    requires_action: bool = False
    decline_code: str | None = None


class GenerateInvoiceArtifactRequest(BaseModel):
    artifact_type: Literal["invoice_pdf", "receipt"]


class GenerateInvoiceArtifactResponse(BaseModel):
    artifact_id: str
    artifact_type: Literal["invoice_pdf", "receipt"]
    status: Literal["generated"]


# --- Finance (# FINANCE) ---


class GeneratePayoutPeriodRequest(BaseModel):
    coach_id: str
    period_start: datetime
    period_end: datetime


class PayoutPeriodWriteRequest(BaseModel):
    """Optional body of approve and recompute."""

    expected_version: int | None = Field(default=None, ge=0)
    """The period ``version`` the screen showed; a stale one is a 409."""


class MarkPayoutPeriodPaidRequest(BaseModel):
    method: Literal["bank_transfer", "cash", "check", "other"]
    paid_at: datetime
    amount_cents: int = Field(ge=0)
    reference: str | None = None
    expected_version: int | None = Field(default=None, ge=0)
    """The period ``version`` the screen showed; a stale one is a 409."""


class AdminPayoutPeriodLineView(BaseModel):
    occurrence_id: str
    coach_id: str
    basis: Literal["scheduled", "substitute", "actual", "assistant"]
    minutes: str
    amount_cents: int
    currency: str
    rate_id: str
    percent_bps: int | None = None
    expected_revenue_cents: int | None = None
    original_amount_cents: int | None = None
    adjustment_reason: str | None = None
    occurred_at: datetime | None = None
    session_title: str | None = None


class AdminUnpaidOccurrenceView(BaseModel):
    """An occurrence in the window that produced no pay line.

    Covers coach-marked-absent occurrences, occurrences reassigned to a
    replacement coach, and occurrences whose pay could not be computed
    (e.g. session price missing for a percent rate). Rendered alongside the
    paid lines so the period reads as a complete session log.
    """

    occurrence_id: str
    occurred_at: datetime | None = None
    session_id: str | None = None
    session_title: str | None = None
    reason: Literal[
        "no_rate_configured",
        "rate_gap",
        "missing_session_price_for_percent_revenue",
        "missing_invoiced_tuition_for_percent_revenue",
        "percent_rate_on_assistant",
        "attendance_override",
        "replaced_by_actual_coach",
        "unknown_unpaid_reason",
        "missing_rate",
        "missing_percent",
    ] = "unknown_unpaid_reason"
    detail: str | None = None
    unresolved: bool = True
    severity: Literal["blocking", "warning"] | None = None
    message: str | None = None
    coach_id: str | None = None
    repair_action: str | None = None
    attributed_coach_id: str | None = None
    """For ``replaced_by_actual_coach``, the coach paid instead of this one."""


class AdminPayoutWarningView(BaseModel):
    occurrence_id: str
    reason: Literal[
        "missing_session_price_for_percent_revenue",
        "missing_invoiced_tuition_for_percent_revenue",
        "percent_rate_on_assistant",
        "missing_rate",
        "missing_percent",
    ]
    severity: Literal["blocking", "warning"]
    message: str
    occurred_at: datetime | None = None
    session_id: str | None = None
    session_title: str | None = None
    coach_id: str
    repair_action: str


class AdminPayoutPeriodView(BaseModel):
    period_id: str
    version: int
    """Bumped by every write; send it back as ``expected_version``."""
    coach_id: str
    period_start: datetime
    period_end: datetime
    status: Literal["draft", "approved", "paid"]
    currency: str
    total_amount_cents: int
    lines: list[AdminPayoutPeriodLineView]
    unpaid_occurrence_ids: list[str]
    unpaid_occurrences: list[AdminUnpaidOccurrenceView] = Field(default_factory=list)
    payout_warnings: list[AdminPayoutWarningView] = Field(default_factory=list)
    revenue_basis: Literal["expected", "invoiced"] = "expected"
    """What percent lines are a percent of; ``expected`` is a legacy draft."""
    generated_at: datetime
    approved_at: datetime | None = None
    paid_at: datetime | None = None
    paid_method: str | None = None
    paid_amount_cents: int | None = None
    paid_reference: str | None = None
    paid_amount_differs: bool = False
    """The recorded payment is not the period total (mark-paid stores any amount)."""


class AdminPayoutPayslipView(BaseModel):
    printable: bool = True
    period: AdminPayoutPeriodView
    lines: list[AdminPayoutPeriodLineView]


class AdminMonthlyPayrollRow(BaseModel):
    coach_id: str
    coach_name: str | None = None
    session_count: int
    total_amount_cents: int
    currency: str
    status: str  # not_generated|draft|approved|paid
    period_id: str | None = None
    unresolved_unpaid_count: int = 0
    warning_count: int = 0
    warning_status: Literal["clear", "unresolved"] = "clear"
    #: False for an active coach who taught nothing this month (D-04): listed
    #: muted so the owner sees them, never offered Generate.
    generatable: bool = True


class AdminMonthlyPayrollView(BaseModel):
    month: str
    period_start: datetime
    period_end: datetime
    rows: list[AdminMonthlyPayrollRow]
    total_amount_cents: int


class BulkPayrollResultView(BaseModel):
    month: str
    generated: int = 0
    skipped: int = 0
    recomputed: int = 0


class ReopenPayoutPeriodRequest(BaseModel):
    reason: str = Field(min_length=1)
    acknowledge_paid_clawback: bool = False
    """Required to reopen a period already marked paid (#787): the money is
    out, so reopening it means clawing the payment back or netting it off a
    later period. Ignored for an approved (unpaid) period."""
    expected_version: int | None = Field(default=None, ge=0)
    """The period ``version`` the screen showed; a stale one is a 409."""


class OverridePayoutLineRequest(BaseModel):
    amount_cents: int | None = Field(default=None, ge=0)
    """New amount for the line; ``None`` clears an existing override."""
    reason: str = Field(min_length=1)
    expected_version: int | None = Field(default=None, ge=0)
    """The period ``version`` the screen showed; a stale one is a 409."""


class PayoutAuditEntryView(BaseModel):
    audit_id: str
    period_id: str
    occurrence_id: str | None = None
    action: Literal[
        "generated",
        "recomputed",
        "reopened",
        "approved",
        "marked_paid",
        "line_overridden",
        "line_override_cleared",
    ]
    actor_id: str
    at: datetime
    reason: str | None = None
    before: dict[str, Any] | None = None
    after: dict[str, Any] | None = None


class PayoutAuditTrailView(BaseModel):
    entries: list[PayoutAuditEntryView]


class AdminCoachPayRateView(BaseModel):
    rate_id: str
    coach_id: str
    billing_unit: Literal["per_session", "per_hour", "percent_of_revenue"]
    amount_cents: int
    percent: float | None = None
    currency: str
    effective_from: datetime
    effective_until: datetime | None = None
    status: Literal["active", "superseded"]


class AdminCoachPayRateList(BaseModel):
    rates: list[AdminCoachPayRateView]
    diagnostics: dict[str, Any] = Field(default_factory=dict)


class SetCoachPayRateRequest(BaseModel):
    billing_unit: Literal["per_session", "per_hour", "percent_of_revenue"]
    amount_cents: int | None = Field(default=None, ge=0)
    percent: float | None = Field(default=None, ge=0, le=100)
    currency: str = Field(default="USD", min_length=3, max_length=3)
    effective_from: datetime | None = None

    @model_validator(mode="after")
    def _normalize_effective_from(self) -> SetCoachPayRateRequest:
        if self.effective_from is not None and self.effective_from.tzinfo is None:
            self.effective_from = self.effective_from.replace(tzinfo=UTC)
        elif self.effective_from is not None:
            self.effective_from = self.effective_from.astimezone(UTC)
        return self


class RepairCoachPayRateWindowRequest(BaseModel):
    billing_unit: Literal["per_session", "per_hour", "percent_of_revenue"]
    amount_cents: int | None = Field(default=None, ge=0)
    percent: float | None = Field(default=None, ge=0, le=100)
    currency: str = Field(default="USD", min_length=3, max_length=3)
    effective_from: datetime
    effective_until: datetime
    reason: str = Field(min_length=1, max_length=1000)

    @model_validator(mode="before")
    @classmethod
    def _date_only_to_datetime(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        normalized = dict(data)
        for key in ("effective_from", "effective_until"):
            value = normalized.get(key)
            if isinstance(value, str) and len(value) == 10:
                normalized[key] = f"{value}T00:00:00+00:00"
        return normalized

    @model_validator(mode="after")
    def _normalize_effective_window(self) -> RepairCoachPayRateWindowRequest:
        for key in ("effective_from", "effective_until"):
            value = getattr(self, key)
            if value.tzinfo is None:
                setattr(self, key, value.replace(tzinfo=UTC))
            else:
                setattr(self, key, value.astimezone(UTC))
        return self


class AdminExpenseView(BaseModel):  # FINANCE
    expense_id: str
    category: str
    amount_cents: int
    note: str
    incurred_on: datetime


class AdminExpenseList(BaseModel):  # FINANCE
    expenses: list[AdminExpenseView]


class RecordExpenseRequest(BaseModel):  # FINANCE
    category: Literal["rent", "equipment", "salary", "marketing", "other"]
    amount_cents: int
    note: str = ""
    incurred_on: datetime | None = None


class EditExpenseRequest(BaseModel):  # FINANCE
    category: Literal["rent", "equipment", "salary", "marketing", "other"] | None = None
    amount_cents: int | None = Field(default=None, ge=0)
    note: str | None = None
    incurred_on: datetime | None = None
    reason: str | None = None


class DeleteExpenseRequest(BaseModel):  # FINANCE
    reason: str


class AdminRevenueResponse(BaseModel):  # FINANCE
    by_month: dict[str, int]


class AdminTuitionDiscountCategorySummary(BaseModel):
    category: str
    discount_cents: int


class AdminTuitionDiscountSummaryResponse(BaseModel):
    period: str
    gross_tuition_cents: int
    discount_cents: int
    net_tuition_cents: int
    by_category: list[AdminTuitionDiscountCategorySummary]


class AdminAuditLogView(BaseModel):
    audit_id: str
    actor_id: str | None = None
    # Resolved at read time by joining `users` + this academy's memberships
    # (#468). Optional so a row whose actor no longer exists still renders.
    actor_type: str | None = None
    actor_role: str | None = None
    actor_name: str | None = None
    action: str
    # S39: plain words for `action`, and which trail the row came from
    # (audit_logs, billing_audit_log, payout_audit_log, coach_rate_audit_log).
    action_label: str | None = None
    source: str | None = None
    entity_type: str | None = None
    entity_id: str | None = None
    created_at: datetime


class AdminAuditLogList(BaseModel):
    logs: list[AdminAuditLogView]
    # Pass back as `cursor` for the next, older page; None when there is none.
    next_cursor: str | None = None


class SendDuesRemindersResponse(BaseModel):
    sent: int
    blocked: bool
    reason: str | None
    selected_parent_ids: list[str] = []
    generated_invoice_artifacts: int = 0


class SendDuesRemindersRequest(BaseModel):
    parent_ids: list[str] | None = None


# --- Comms ---


class AdminMessageView(BaseModel):
    message_id: str
    kind: str
    sender_id: str
    recipient_id: str | None
    body: str
    created_at: datetime
    sent_at: datetime
    is_broadcast: bool
    scope_type: str | None = None
    scope_label: str | None = None
    #: S67: a coach's cover request carries its class date, for "Find cover".
    scope_id: str | None = None
    recipient_count: int | None = None
    delivery_status: str | None = None
    #: The other party in a DM, from the reading admin's point of view (#864).
    #: ``recipient_id`` is the admin on everything a family sends in, so it is
    #: the wrong key to group a conversation by; this is the right one. ``None``
    #: on an announcement, which has no counterparty.
    counterparty_id: str | None = None
    #: ``False`` only for a DM someone else sent this admin that they have not
    #: opened yet. Broadcasts and the admin's own sends are never unread, so
    #: the default is the safe one for any view that does not compute it.
    is_read: bool = True
    #: Who on staff wrote a reply in an academy-inbox thread (D-18), since any
    #: admin can answer. ``None`` on everything else.
    author_display_name: str | None = None


class AdminMessageList(BaseModel):
    messages: list[AdminMessageView]


class AdminMarkMessageReadResponse(BaseModel):
    status: Literal["ok"] = "ok"


AdminWaiverStatus = Literal["signed", "pending", "expiring", "outdated"]
AdminWaiverTemplateStatus = Literal["draft", "active", "superseded", "retired"]


class AdminWaiverSummaryView(BaseModel):
    signed_current: int
    pending_signature: int
    expiring_30d: int
    outdated_version: int
    active_students: int = 0
    adoption_rate: float | None = None


class AdminWaiverDocumentView(BaseModel):
    waiver_id: str
    title: str
    version: str
    description: str | None = None
    effective_at: datetime | None = None
    last_edited_at: datetime | None = None
    signed_count: int | None = None
    total_count: int | None = None
    adoption_rate: float | None = None


class AdminWaiverStudentView(BaseModel):
    waiver_id: str
    signature_id: str | None = None
    student_id: str
    student_name: str
    parent_id: str
    parent_name: str | None = None
    parent_email: str | None = None
    status: AdminWaiverStatus
    template_id: str | None = None
    version: str | None = None
    signed_at: datetime | None = None
    method: str | None = None
    expires_at: datetime | None = None
    artifact_status: str = "unavailable"
    share_status: str = "unavailable"


class AdminWaiverLineageView(BaseModel):
    """One live waiver: its own counts and the students it applies to."""

    lineage_key: str
    waiver: AdminWaiverDocumentView
    # Who must sign it (an unassigned live waiver applies to nobody).
    required: bool = False
    scope: Literal["all", "programs"] = "all"
    program_ids: list[str] = []
    summary: AdminWaiverSummaryView
    waivers: list[AdminWaiverStudentView] = []


class AdminWaiverList(BaseModel):
    # ``summary``, ``current_waiver`` and ``waivers`` are the primary waiver's
    # (the first of ``lineages``), so a single-waiver academy reads as before.
    summary: AdminWaiverSummaryView
    current_waiver: AdminWaiverDocumentView | None = None
    waivers: list[AdminWaiverStudentView] = []
    # One entry per live waiver; only students it applies to are counted.
    lineages: list[AdminWaiverLineageView] = []


class AdminWaiverTemplateCreateRequest(BaseModel):
    title: str
    body: str | None = None
    content: str | None = None
    # Draft a new version of this waiver instead of a new waiver.
    based_on_waiver_template_id: str | None = None


class AdminWaiverAssignRequest(BaseModel):
    required: bool
    scope: Literal["all", "programs"] = "all"
    program_ids: list[str] = []
    # How long a signature lasts: omit both for "never expires".
    renew_every_months: int | None = None
    valid_until: date | None = None


class AdminWaiverProgramView(BaseModel):
    program_id: str
    name: str
    # An archived program a waiver is still assigned to: listed so the admin
    # can take it off, never offered as a new choice.
    archived: bool = False


class AdminWaiverTemplateManagementView(BaseModel):
    waiver_template_id: str
    title: str
    body: str
    status: AdminWaiverTemplateStatus
    version: str | None = None
    content_hash: str | None = None
    effective_at: datetime | None = None
    published_at: datetime | None = None
    assigned_to_registration: bool = False
    assigned_at: datetime | None = None
    updated_at: datetime
    # One key per waiver, shared by all its versions.
    lineage_key: str | None = None
    # Who must sign: not required, all families, or the listed programs.
    required: bool = False
    scope: Literal["all", "programs"] = "all"
    program_ids: list[str] = []
    renew_every_months: int | None = None
    valid_until: date | None = None


class AdminWaiverTemplateManagementList(BaseModel):
    templates: list[AdminWaiverTemplateManagementView] = []
    # The academy's programs, for the Assign control and "Required for" labels.
    programs: list[AdminWaiverProgramView] = []


class AdminStudentWaiverRowView(BaseModel):
    waiver_template_id: str
    lineage_key: str
    title: str
    version: str | None = None
    status: Literal["signed", "older_version", "expired", "unsigned"]
    signed_version: str | None = None
    signed_at: datetime | None = None
    signature_id: str | None = None


class AdminStudentWaiverStatusView(BaseModel):
    student_id: str
    waivers: list[AdminStudentWaiverRowView] = []


class AdminWaiverTemplateDetailView(BaseModel):
    waiver_id: str
    title: str
    version: str
    status: AdminWaiverTemplateStatus = "active"
    body: str | None = None
    content_hash: str | None = None
    effective_at: datetime | None = None
    assigned_to_registration: bool = False
    assigned_at: datetime | None = None
    artifact_status: str
    share_status: str
    gap_note: str


class AdminUnsignedWaiverView(BaseModel):
    waiver_template_id: str
    title: str
    version: str | None = None


class AdminRegistrationRowView(BaseModel):
    application_id: str
    status: str
    parent_email: str
    parent_name: str | None = None
    student_name: str | None = None
    selected_session_id: str | None = None
    # Issue #891: the class the family asked for, on the list row itself.
    session_title: str | None = None
    waiver_required: bool = False
    waiver_satisfied: bool = False
    # Required waivers not yet signed: a warning to staff, never a block.
    unsigned_waivers: list[AdminUnsignedWaiverView] = []
    zero_quote_period: str | None = None
    # Issue #776: when the waitlist/decline email actually reached the family.
    family_notified_at: datetime | None = None
    updated_at: datetime


class AdminRegistrationListView(BaseModel):
    registrations: list[AdminRegistrationRowView] = []


class AdminRegistrationDetailView(AdminRegistrationRowView):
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


class AdminRegistrationApproveRequest(BaseModel):
    session_id: str | None = None
    waiver_override_reason: str | None = None
    #: D-10: optional pathway level; omitted means the first level.
    start_level_id: str | None = None


class AdminRegistrationWaitlistRequest(BaseModel):
    session_id: str | None = None
    reason: str | None = None


class AdminRegistrationRejectRequest(BaseModel):
    reason: str = Field(min_length=1)


class AdminWaiverSignatureDetailView(BaseModel):
    signature_id: str
    student_name: str
    parent_name: str | None = None
    parent_email: str | None = None
    signed_at: datetime
    signer_name: str | None = None
    signer_email: str | None = None
    waiver_title: str | None = None
    waiver_version: str | None = None
    template_reference: str | None = None
    content_hash: str | None = None
    artifact_reference: str | None = None
    share_link_reference: str | None = None
    artifact_status: str
    share_status: str
    gap_note: str


AdminAttentionSeverity = Literal["high", "medium", "low"]
AdminAttentionKind = Literal[
    # Issue #776: an application waiting for a decision. Listed first because
    # the family has usually already paid by the time it lands here.
    "pending_registrations",
    "overdue_dues",
    # Issue #774: the two autopay signals that previously only ever
    # reached the parent — a decline mid-ladder, and a ladder that gave up.
    "autopay_failure",
    "dunning_exhaustion",
    "autopay_stuck",
    # L1: a bank return or dispute the ledger could not reverse on its own.
    "bank_return_review",
    "pause_requests",
    "scheduled_resume_blocked",
    "scheduled_action_failed",
    "billing_deferrals",
    "waivers",
    "session_pressure",
    # A past class date with students on the roster and no marks at all.
    "missing_attendance",
    "unpriced_classes",
    # S34: enrollments the monthly run would invoice that have no invoice yet.
    "unbilled_students",
    # S67: a coach said they can't make a class date that has no cover yet.
    "cover_requests",
    # S67: academy-inbox threads whose newest message is from a family or coach.
    "messages_waiting",
]


class AdminAttentionItemView(BaseModel):
    attention_id: str
    kind: AdminAttentionKind
    title: str
    detail: str
    severity: AdminAttentionSeverity
    href: str
    count: int = 1


class AdminAttentionUnavailableView(BaseModel):
    """An attention source that could not be read: unknown, not "nothing"."""

    source: str
    label: str


class AdminAttentionList(BaseModel):
    items: list[AdminAttentionItemView]
    unavailable: list[AdminAttentionUnavailableView] = []


class BroadcastRequest(BaseModel):
    body: str
    scope_type: str = "academy"
    scope_label: str | None = None

    @field_validator("scope_type")
    @classmethod
    def _reject_session_scope(cls, value: str) -> str:
        """A session announcement cannot be minted through the broadcast endpoint.

        ``scope_type`` is free-form here, so ``"session"`` was already
        storable — and since #614 a session-scoped announcement is only visible
        to viewers whose session ids include its ``scope_id``. A broadcast has
        no ``scope_id``, so such a document would be visible to *nobody*: an
        academy-wide announcement silently delivered to no one. Session
        announcements have their own endpoints.
        """
        if value.strip().lower() == "session":
            raise ValueError(
                "session-scoped announcements are posted via "
                "/admin/sessions/{session_id}/announcements"
            )
        return value


class SessionAnnouncementPostRequest(BaseModel):
    body: str = Field(min_length=1, max_length=MAX_ANNOUNCEMENT_BODY)
    #: Urgent also emails the session roster immediately (TRANSACTIONAL).
    urgent: bool = False

    @field_validator("body")
    @classmethod
    def _non_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("announcement body must not be blank")
        return stripped


class SessionAnnouncementView(BaseModel):
    message_id: str
    session_id: str
    body: str
    urgency: Literal["routine", "urgent"]
    author_id: str
    author_display_name: str | None = None
    author_persona: Literal["admin", "coach", "parent"]
    created_at: datetime
    #: Whether THIS viewer may delete it. Computed server-side (admin: always;
    #: coach: only their own posts) so the client never has to re-derive an
    #: authorization rule the API is the authority on.
    can_delete: bool = False


class SessionAnnouncementList(BaseModel):
    announcements: list[SessionAnnouncementView]


class SessionAnnouncementPostResponse(BaseModel):
    announcement: SessionAnnouncementView
    #: ``skipped`` (routine), ``sent``, ``no_recipients`` or ``failed``. A
    #: ``failed`` fan-out still means the announcement was posted.
    email_status: Literal["skipped", "sent", "no_recipients", "failed"]
    sent_count: int = 0
    failed_count: int = 0


class DMRequest(BaseModel):
    recipient_id: str
    body: str


# --- Settings ---


class AdminAcademyView(BaseModel):
    academy_id: str
    display_name: str
    timezone: str | None = None
    contact_email: str | None = None
    contact_phone: str | None = None
    hours_text: str | None = None
    address: str | None = None
    logo_url: str | None = None
    brand_color: str | None = None
    currency: str = "USD"
    email_sender_name: str | None = None
    email_reply_to: str | None = None
    # Read-only (#1014): the reply-to a send uses, from the same resolver.
    effective_reply_to: str | None = None
    effective_reply_to_source: Literal["reply_to", "support_email"] | None = None
    # Settings overhaul Phase 4 PR 13. ``support_email`` is the parents' contact
    # (default reply-to, public footer); ``terms_url``/``refund_policy_url`` are
    # https links; ``privacy_notice_url`` is a view of the SAME value stored at
    # ``public_page.privacy_notice_url`` (never a second copy).
    support_email: str | None = None
    terms_url: str | None = None
    refund_policy_url: str | None = None
    privacy_notice_url: str | None = None
    # Read-only here: set per academy by the platform (derived from the slug
    # at creation, locked after the first numbered invoice). Settings overhaul
    # Phase 1 PR 2. Deliberately absent from UpdateAdminAcademyRequest.
    invoice_prefix: str | None = None
    # Read-only: the calling code a bare national phone number gets in a
    # WhatsApp link, derived from the academy's country (unset -> "1").
    phone_country_code: str = "1"
    # Read-only here: platform-set at bootstrap. No academy edits its own
    # sport today. Absent from UpdateAdminAcademyRequest by design.
    sport: str = "badminton"
    # Class defaults (Settings overhaul Phase 3 PR 9). Admin-editable, filled
    # at read time: an academy doc with none of these stored reads as 10 /
    # 45 / empty, so BLNO sees exactly today's create-class defaults.
    default_class_size: int = 10
    default_class_length_minutes: int = 45
    default_venue_address: str | None = None
    default_parking_note: str | None = None
    default_what_to_bring: str | None = None
    default_arrival_minutes_before: int | None = None
    default_coach_contact_policy: str | None = None


class AdminAcademyMediaView(BaseModel):
    """Result of ``POST /admin/academy/media``: the stored image's public URL.

    A logo is saved by the caller through ``PATCH /admin/academy``; a hero,
    gallery or coach photo through ``PATCH /admin/academy/public-page``
    (single writers). ``url`` is always set; ``logo_url`` only for a logo."""

    logo_url: str | None = None
    url: str
    purpose: str = "logo"


class UpdateAdminAcademyRequest(BaseModel):
    display_name: str | None = None
    timezone: str | None = None
    contact_email: str | None = None
    contact_phone: str | None = None
    hours_text: str | None = None
    address: str | None = None
    logo_url: str | None = None
    brand_color: str | None = None
    # Currency is locked to USD (owner decision, Settings overhaul Phase 1
    # PR 3): omitted or "USD" is accepted and a no-op, anything else is a 422.
    # This never rewrites stored data for academies with a different value.
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    #: Display name on outbound email (``"<name>" <SENDER_EMAIL>``). The From
    #: address itself is platform-owned and cannot be set here (L9a).
    email_sender_name: str | None = None
    email_reply_to: str | None = None
    # Settings overhaul Phase 4 PR 13. Blank clears each one.
    support_email: str | None = None
    terms_url: str | None = None
    refund_policy_url: str | None = None
    privacy_notice_url: str | None = None
    # Class defaults (Settings overhaul Phase 3 PR 9). Admin-editable (not
    # owner-gated: these change what a class starts from, not what it
    # charges or where money lands).
    default_class_size: int | None = Field(default=None, ge=1, le=200)
    default_class_length_minutes: int | None = Field(default=None, ge=1, le=600)
    default_venue_address: str | None = Field(default=None, max_length=500)
    default_parking_note: str | None = Field(default=None, max_length=500)
    default_what_to_bring: str | None = Field(default=None, max_length=500)
    default_arrival_minutes_before: int | None = Field(default=None, ge=0, le=180)
    default_coach_contact_policy: str | None = Field(default=None, max_length=500)

    @field_validator("currency")
    @classmethod
    def _check_currency(cls, value: str | None) -> str | None:
        if value is not None and value.upper() != "USD":
            raise ValueError("Currency is locked to USD.")
        return value

    @field_validator("logo_url")
    @classmethod
    def _check_logo_url(cls, value: str | None) -> str | None:
        # Blank clears the logo. Anything else must be an absolute https URL:
        # emails only render https images, and a plain-http image would be
        # blocked as mixed content on the parent app and public page.
        if value is None or not value.strip():
            return value
        text = value.strip()
        parsed = urlsplit(text)
        if parsed.scheme != "https" or not parsed.netloc or len(text) > 2048:
            raise ValueError("Logo link must start with https://")
        return text

    @field_validator("brand_color")
    @classmethod
    def _check_brand_color(cls, value: str | None) -> str | None:
        # Blank clears the override; Class defaults' "Brand" card validates
        # as hex before this ever reaches Settings overhaul (Phase 3 PR 9).
        if value is None or not value.strip():
            return value
        if not _HEX_COLOR_RE.match(value.strip()):
            raise ValueError("Brand colour must be a hex value like #2563EB.")
        return value.strip()

    @field_validator("email_sender_name")
    @classmethod
    def _check_sender_name(cls, value: str | None) -> str | None:
        # Blank clears the override; the validator raises ValueError (422).
        return validate_sender_name(value)

    @field_validator("email_reply_to")
    @classmethod
    def _check_reply_to(cls, value: str | None) -> str | None:
        return validate_reply_to(value)

    @field_validator("support_email")
    @classmethod
    def _check_support_email(cls, value: str | None) -> str | None:
        return validate_support_email(value)

    @field_validator("terms_url")
    @classmethod
    def _check_terms_url(cls, value: str | None) -> str | None:
        return validate_https_url(value, field_label="terms of service link")

    @field_validator("refund_policy_url")
    @classmethod
    def _check_refund_url(cls, value: str | None) -> str | None:
        return validate_https_url(value, field_label="refund policy link")

    @field_validator("privacy_notice_url")
    @classmethod
    def _check_privacy_url(cls, value: str | None) -> str | None:
        # Same rule as the Public page setting it replaces (http or https).
        try:
            return validate_external_url(value, field_label="privacy notice link")
        except InvalidExternalUrl as exc:
            raise ValueError(exc.message) from exc


class AdminFeesView(BaseModel):
    late_fee_cents: int | None = None
    grace_days: int | None = None


class UpdateAdminFeesRequest(BaseModel):
    late_fee_cents: int | None = None
    grace_days: int | None = None


class AdminNotificationsView(BaseModel):
    daily_digest_to_admin: bool = False
    coach_digest_enabled: bool = False
    coach_digest_hour: int = 6
    parent_digest_enabled: bool = False
    parent_digest_hour: int = 6
    win_back_enabled: bool = True
    trial_nudges_enabled: bool = True


class UpdateAdminNotificationsRequest(BaseModel):
    daily_digest_to_admin: bool | None = None
    coach_digest_enabled: bool | None = None
    coach_digest_hour: int | None = Field(default=None, ge=0, le=23)
    parent_digest_enabled: bool | None = None
    parent_digest_hour: int | None = Field(default=None, ge=0, le=23)
    win_back_enabled: bool | None = None
    trial_nudges_enabled: bool | None = None


class CoachDigestTestSendRequest(BaseModel):
    # Target a specific coach by user_id, or omit/"self" to send to the admin.
    coach_id: str | None = None
    # Date to build the teaching-plan digest for. Omitted uses scheduler-local today.
    on_date: date | None = None


class CoachDigestTestSendResponse(BaseModel):
    status: Literal["sent", "skipped_empty", "failed"]
    coach_id: str
    email: str | None = None
    detail: str | None = None


class CoachDigestLogEntryView(BaseModel):
    digest_id: str
    coach_id: str
    coach_email: str | None = None
    digest_date: str
    status: str
    kind: str
    sent_at: str | None = None
    failed_reason: str | None = None
    created_at: datetime | None = None


class CoachDigestLogView(BaseModel):
    entries: list[CoachDigestLogEntryView]


class AdminGatewayView(BaseModel):
    stripe_connected: bool
    stripe_account_id_masked: str | None = None
    manual_methods: list[str]


class AdminGatewayConnectLinkView(BaseModel):
    url: str


class AdminRefundRow(BaseModel):
    refund_at: str | None = None
    invoice_id: str | None = None
    invoice_number: str | None = None
    payment_id: str | None = None
    parent_id: str | None = None
    student_id: str | None = None
    amount_cents: int = 0
    reason: str | None = None
    actor_id: str | None = None


class AdminCreditRow(BaseModel):
    credit_id: str
    created_at: str | None = None
    parent_id: str | None = None
    student_id: str | None = None
    invoice_id: str | None = None
    type: str | None = None
    status: str | None = None
    amount_cents: int = 0
    remaining_amount_cents: int = 0
    reason: str | None = None


class AdminRefundsReportResponse(BaseModel):
    period: str
    total_refunded_cents: int = 0
    refund_count: int = 0
    refunds: list[AdminRefundRow] = Field(default_factory=list)
    total_credit_cents: int = 0
    credit_count: int = 0
    credits: list[AdminCreditRow] = Field(default_factory=list)


class AdminRevenueCategoryRow(BaseModel):
    category: str
    category_label: str | None = None
    amount_cents: int = 0


class AdminRevenueByCategoryResponse(BaseModel):
    period: str
    total_allocated_cents: int = 0
    unapplied_cents: int = 0
    rows: list[AdminRevenueCategoryRow] = Field(default_factory=list)


class AdminDepositSlipMethodRow(BaseModel):
    method: str
    amount_cents: int = 0
    count: int = 0


class AdminDepositSlipDayRow(BaseModel):
    date: str
    total_cents: int = 0
    count: int = 0
    methods: list[AdminDepositSlipMethodRow] = Field(default_factory=list)


class AdminDepositSlipResponse(BaseModel):
    period: str
    total_cents: int = 0
    count: int = 0
    days: list[AdminDepositSlipDayRow] = Field(default_factory=list)


class AdminReportsAttendanceSummary(BaseModel):
    present_count: int = 0
    recorded_count: int = 0
    attendance_rate: float | None = None
    empty: bool = True


class AdminReportsSessionsSummary(BaseModel):
    #: Class dates held plus still to come (cancelled ones left out).
    scheduled_count: int = 0
    completed_count: int = 0
    cancelled_count: int = 0
    #: Active enrollments; ``paying_seats`` leaves out the not-billed ones.
    enrolled_seats: int = 0
    paying_seats: int = 0
    capacity: int = 0
    capacity_utilization: float | None = None
    waitlist_count: int = 0
    empty: bool = True


class AdminReportsExpenseCategory(BaseModel):
    category: str
    amount_cents: int
    count: int


class AdminReportsExpensesSummary(BaseModel):
    total_cents: int = 0
    by_category: list[AdminReportsExpenseCategory] = []


class AdminReportsAgingFamily(BaseModel):
    family_id: str
    family_name: str | None = None
    amount_cents: int


class AdminReportsCollectionsAgingBucket(BaseModel):
    label: str
    amount_cents: int
    family_count: int
    families: list[AdminReportsAgingFamily] = []


class AdminReportsCollectionsRisk(BaseModel):
    overdue_family_count: int = 0
    overdue_cents: int = 0
    failed_payment_count: int = 0
    partial_payment_count: int = 0
    aging_buckets: list[AdminReportsCollectionsAgingBucket] = []


class AdminReportsProfitAndLoss(BaseModel):
    revenue_cents: int = 0
    coach_payroll_cents: int | None = None
    rent_cents: int = 0
    misc_expenses_cents: int = 0
    net_profit_cents: int | None = None
    profit_margin: float | None = None


class AdminReportsPayrollSummary(BaseModel):
    estimated_cents: int | None = None
    approved_cents: int | None = None
    paid_cents: int | None = None
    unpaid_cents: int | None = None
    blocked_by: str | None = None


class AdminReportsDashboardResponse(BaseModel):
    period: str
    cash_collected_cents: int = 0
    billed_cents: int = 0
    collection_rate: float | None = None
    outstanding_dues_cents: int = 0
    attendance: AdminReportsAttendanceSummary = Field(default_factory=AdminReportsAttendanceSummary)
    sessions: AdminReportsSessionsSummary = Field(default_factory=AdminReportsSessionsSummary)
    expenses: AdminReportsExpensesSummary = Field(default_factory=AdminReportsExpensesSummary)
    collections_risk: AdminReportsCollectionsRisk = Field(
        default_factory=AdminReportsCollectionsRisk
    )
    profit_and_loss: AdminReportsProfitAndLoss = Field(default_factory=AdminReportsProfitAndLoss)
    payroll: AdminReportsPayrollSummary = Field(default_factory=AdminReportsPayrollSummary)
    empty_states: list[str] = []


class AdminProjectedIncomeSessionRow(BaseModel):
    session_id: str
    title: str = ""
    monthly_fee_cents: int = 0
    #: Paying enrollments (the ones this income comes from).
    enrollment_count: int = 0
    #: Every active enrollment, paying or not billed.
    enrolled_count: int = 0
    expected_cents: int = 0


class AdminProjectedIncomeResponse(BaseModel):
    period: str
    total_cents: int = 0
    autopay_cents: int = 0
    manual_cents: int = 0
    enrollment_count: int = 0
    autopay_enrollment_count: int = 0
    manual_enrollment_count: int = 0
    #: Active enrollments left out because they are not billed.
    not_billed_enrollment_count: int = 0
    by_session: list[AdminProjectedIncomeSessionRow] = []
    empty: bool = True


# --- Analytics ---


class EnrollmentFunnelResponse(BaseModel):
    leads: int
    applied: int
    assessed: int
    confirmed: int
    dropped: int
    total_applications: int
    conversion_rate: float
    period: str | None = None


class AttendancePeriodPointView(BaseModel):
    period: str
    scheduled_count: int
    completed_count: int
    no_show_count: int
    cancelled_count: int = 0
    completion_rate: float


class AttendanceTrendsResponse(BaseModel):
    periods: list[AttendancePeriodPointView]
    overall_completion_rate: float


class CoachUtilizationPointView(BaseModel):
    coach_id: str
    period: str
    hours: float
    payout_minor: int
    utilization_rate: float
    compliance_within_24h_rate: float | None = None


class CoachUtilizationResponse(BaseModel):
    coaches: list[CoachUtilizationPointView]
    periods: list[str]
    total_payout_minor: int


# --- Enrollment Events ---


class EnrollmentEventDto(BaseModel):
    event_id: str
    event_type: str
    effective_date: str
    reason: str | None = None
    billing_policy: str | None = None
    billing_result: str | None = None
    credit_id: str | None = None
    refund_id: str | None = None
    metadata: dict[str, str] = Field(default_factory=dict)


class EnrollmentEventsResponse(BaseModel):
    enrollment_id: str
    events: list[EnrollmentEventDto]
    next_cursor: str | None = None


# --- Email Campaigns ---


class SendCampaignAudience(BaseModel):
    type: Literal["academy", "session"]
    role: Literal["parent", "coach"] = "parent"
    session_id: str | None = None
    # #1030: several sessions in one campaign; one copy per address across them.
    session_ids: list[str] | None = Field(default=None, max_length=50)


class SendCampaignRequest(BaseModel):
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=50000)
    audience: SendCampaignAudience
    # Optional client-generated idempotency key. When omitted the backend
    # derives one from the campaign content, so an identical retried POST
    # never re-emails the audience (#512).
    idempotency_key: str | None = Field(default=None, min_length=8, max_length=128)
    # #1031: the fingerprint from the preview the admin confirmed. A send whose
    # audience now resolves differently is refused with 409 audience_changed.
    expected_audience_fingerprint: str | None = Field(default=None, max_length=128)


class CampaignPreviewRequest(BaseModel):
    audience: SendCampaignAudience


class CampaignPreviewRecipient(BaseModel):
    display_name: str | None = None
    email: str
    is_family_contact: bool = False


class CampaignPreviewExclusion(BaseModel):
    display_name: str | None = None
    email: str | None = None
    # missing_email | duplicate_address | suppressed | unsubscribed
    reason: str
    is_family_contact: bool = False


class CampaignPreviewResponse(BaseModel):
    """Resolved audience before a send (#1029): unique addresses, and the
    families and opted-in contacts they belong to. Never an enrollment count."""

    recipient_count: int
    family_count: int
    contact_count: int
    recipients: list[CampaignPreviewRecipient] = Field(default_factory=list)
    exclusions: list[CampaignPreviewExclusion] = Field(default_factory=list)
    audience_fingerprint: str = ""


class SendCampaignResponse(BaseModel):
    campaign_id: str
    total_recipients: int
    sent_count: int
    failed_count: int
    # True when this request matched an already-sent campaign via its
    # idempotency key and no new email was sent.
    deduplicated: bool = False
    # True when the send went to the background queue: the counts are zero
    # and the emails go out over the next few minutes.
    queued: bool = False


class AdminSignedWaiverCopyView(BaseModel):
    """The printable signed copy: the exact text plus the audit trail."""

    waiver_signature_id: str
    student_name: str
    title: str | None = None
    version: str | None = None
    body: str
    content_hash: str | None = None
    signed_at: datetime | None = None
    signer_name: str
    signer_email: str | None = None
    consent_text: str | None = None
    ip_address: str | None = None
    user_agent: str | None = None
    initials: dict[str, str] = {}
    signing_path: Literal["adult", "minor"] | None = None
