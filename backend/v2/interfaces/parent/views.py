"""Parent BFF view DTOs.

Parent-shaped — never includes academy-wide payment lists, coach payouts,
or admin-only fields. Per docs/security-matrix.md.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from backend.v2.contexts.enrollment.application.use_cases.person_lifecycle import (
    PersonLifecycle,
)
from backend.v2.contexts.onboarding.application.use_cases.parent_student_waivers import (
    ESIGN_CONSENT_TEXT,
)
from backend.v2.interfaces.dropoff_views import DropoffCheckinView
from backend.v2.interfaces.parent.absence_makeup import AbsenceMakeupView
from backend.v2.shared.comms import MAX_ACADEMY_MESSAGE_BODY

# --- Onboarding ---


class ParentProfileView(BaseModel):
    first_name: str = ""
    last_name: str = ""
    email: str | None = None
    phone: str = ""
    heard_from: str = Field(default="", max_length=80, pattern=r"^[A-Za-z0-9_.-]*$")
    #: L9 C2: the referral code the family arrived with (same token rule).
    referral_code: str = Field(default="", max_length=80, pattern=r"^[A-Za-z0-9_.-]*$")


class ChildProfileView(BaseModel):
    first_name: str = ""
    last_name: str = ""
    date_of_birth: str = ""
    skill_level: Literal["beginner", "intermediate", "advanced", ""] = ""
    # Optional on the DTO — the wizard autosaves partial drafts per step.
    # Completeness is enforced at checkout, not here. Issue #380.
    emergency_contact_name: str = ""
    emergency_contact_phone: str = ""
    medical_notes: str = ""

    @field_validator("date_of_birth")
    @classmethod
    def validate_date_of_birth(cls, value: str) -> str:
        if value == "":
            return value
        try:
            date.fromisoformat(value)
        except ValueError as exc:
            raise ValueError("date_of_birth must be a valid ISO date") from exc
        return value


class WaiverView(BaseModel):
    version: str
    text: str


class ApplicationView(BaseModel):
    application_id: str
    status: str
    parent_profile: ParentProfileView
    child_profile: ChildProfileView
    selected_session_id: str | None
    waiver_accepted: bool
    # True when some live waiver is assigned to a program: the stepper then
    # asks for the class before the waiver. False for a single-waiver academy.
    waiver_class_first: bool = False
    # S47: False when there is no required waiver to sign (none published, or
    # only the starter placeholder); the stepper then skips the waiver step.
    waiver_to_sign: bool = True
    expires_at: datetime


class StartApplicationRequest(BaseModel):
    #: S02: resume this application ("Finish registration") instead of the latest.
    application_id: str | None = Field(default=None, max_length=64)


class ParentRegistrationView(BaseModel):
    """One registration that is not finished or not yet confirmed (S02).

    ``state``: ``finish`` (back into the wizard), ``waiting`` (the academy
    confirms), ``waitlisted`` or ``declined``.
    """

    application_id: str
    child_first_name: str
    session_id: str | None = None
    session_title: str | None = None
    schedule_label: str | None = None
    status: str
    state: Literal["finish", "paying", "waiting", "waitlisted", "declined"]
    submitted_at: datetime


class ParentRegistrationList(BaseModel):
    registrations: list[ParentRegistrationView]


# Request-only twins of the two profile views. The views also serialise stored
# applications back to the parent, so bounding them could turn a read of an
# older draft into a 500; the limits apply to what a parent can newly submit.
class ParentProfileInput(ParentProfileView):
    first_name: str = Field(default="", max_length=200)
    last_name: str = Field(default="", max_length=200)
    email: str | None = Field(default=None, max_length=320)
    phone: str = Field(default="", max_length=64)


class ChildProfileInput(ChildProfileView):
    first_name: str = Field(default="", max_length=200)
    last_name: str = Field(default="", max_length=200)
    date_of_birth: str = Field(default="", max_length=32)
    emergency_contact_name: str = Field(default="", max_length=200)
    emergency_contact_phone: str = Field(default="", max_length=64)
    medical_notes: str = Field(default="", max_length=4000)


class PatchApplicationRequest(BaseModel):
    parent_profile: ParentProfileInput | None = None
    child_profile: ChildProfileInput | None = None
    selected_session_id: str | None = Field(default=None, max_length=64)
    accept_waiver: bool = False
    # Required with ``accept_waiver``: typed full name and the consent box.
    signer_name: str | None = Field(default=None, max_length=120)
    consent: bool = False
    # waiver id -> {section key: initials} for sections marked [initials].
    initials: (
        dict[
            Annotated[str, StringConstraints(max_length=64)],
            dict[
                Annotated[str, StringConstraints(max_length=64)],
                Annotated[str, StringConstraints(max_length=16)],
            ],
        ]
        | None
    ) = Field(default=None, max_length=20)

    @field_validator("initials")
    @classmethod
    def _bounded_initials(
        cls, value: dict[str, dict[str, str]] | None
    ) -> dict[str, dict[str, str]] | None:
        if value is not None and any(len(sections) > 50 for sections in value.values()):
            raise ValueError("too many initialled sections")
        return value


class RegistrationWaiverItemView(BaseModel):
    waiver_template_id: str
    title: str | None = None
    version: str
    body: str


class RegistrationWaiverView(BaseModel):
    """Active registration waiver for the parent onboarding stepper."""

    configured: bool
    version: str | None = None
    body: str | None = None
    # Every waiver to sign for the chosen class. The three fields above are the
    # first (primary) one, so a single-waiver academy reads exactly as before.
    waivers: list[RegistrationWaiverItemView] = []
    # True when some live waiver is assigned to a program: the stepper then
    # asks for the class before the waiver.
    class_first: bool = False
    # The statement beside the consent checkbox; stored with the acceptance.
    consent_text: str = ESIGN_CONSENT_TEXT


# --- Checkout ---


class StartCheckoutRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    application_id: str
    success_url: str
    cancel_url: str
    #: The snapshot the review step displayed. Checkout consumes and charges
    #: exactly this quote when it is still consumable, instead of re-quoting
    #: and charging an amount the parent never saw (#731). Optional so an
    #: older cached bundle still checks out.
    snapshot_id: str | None = None


class StartCheckoutResponse(BaseModel):
    payment_id: str
    redirect_url: str


class StartAutopayRequest(BaseModel):
    enrollment_id: str
    success_url: str
    cancel_url: str


class StartAutopayResponse(BaseModel):
    subscription_id: str
    checkout_session_id: str
    redirect_url: str


class BillingPortalRequest(BaseModel):
    return_url: str


class BillingPortalResponse(BaseModel):
    redirect_url: str


class StartInvoicePaymentRequest(BaseModel):
    success_url: str
    cancel_url: str
    # Opt into autopay for the covered enrollment(s) as part of this payment.
    # Defaults False so requests from older clients stay one-time-only.
    enroll_autopay: bool = False
    # Pay this invoice plus the same student's other open invoices, the bundle
    # a balance-bundled invoice email quoted.
    bundle_student_balance: bool = False


class StartInvoicePaymentResponse(BaseModel):
    invoice_id: str
    redirect_url: str


class StartBalancePaymentRequest(BaseModel):
    success_url: str
    cancel_url: str
    # Opt into autopay for the covered enrollment(s) as part of this payment.
    # Defaults False so requests from older clients stay one-time-only.
    enroll_autopay: bool = False


class StartBalancePaymentResponse(BaseModel):
    redirect_url: str


class CheckoutStatusResponse(BaseModel):
    checkout_session_id: str
    payment_id: str | None = None
    status: str
    parent_id: str
    #: Invoices this checkout is settling (issue #635) — used to badge those
    #: rows "Processing" while the Stripe webhook is still queued.
    invoice_ids: list[str] = Field(default_factory=list)


class EnrollmentQuoteRequest(BaseModel):
    #: No ``start_date``: the billing start is the server's clock, never the
    #: caller's. Checkout charges the snapshot this quote mints (#731), so a
    #: client-chosen start date would let a parent exclude most of the month's
    #: classes from their own price. An older bundle that still posts the
    #: field is simply ignored (pydantic drops unknown keys). Admins keep a
    #: start date on their own, trusted quote endpoint.
    student_id: str | None = None
    session_id: str


class EnrollmentQuoteResponse(BaseModel):
    snapshot_id: str
    quote_expires_at: datetime | None = None
    amount_due_cents: int
    monthly_price_cents: int
    billing_period: str
    total_eligible_classes_this_month: int
    billable_remaining_classes_this_month: int
    formula: str
    message: str
    next_billing_amount_cents: int
    next_billing_message: str


# --- Payments ---


class ParentPaymentView(BaseModel):
    payment_id: str
    amount_cents: int
    currency: str
    status: str
    refunded_cents: int
    created_at: datetime
    session_id: str | None
    stripe_invoice_id: str | None = None
    stripe_payment_intent_id: str | None = None
    # Ledger linkage (via payment_allocations) so the UI can label what the
    # payment paid for; None for legacy/unallocated payments.
    invoice_id: str | None = None
    invoice_period: str | None = None
    # S57: which children the payment covered and how it was paid, in words.
    student_names: list[str] = Field(default_factory=list)
    method_label: str | None = None


class ParentPaymentHistoryResponse(BaseModel):
    payments: list[ParentPaymentView]


class ParentCreditView(BaseModel):
    credit_id: str
    type: str
    status: str
    amount_cents: int
    remaining_amount_cents: int
    currency: str
    reason: str
    expires_at: datetime | None = None


class ParentCreditBalanceResponse(BaseModel):
    balance_cents: int
    credits: list[ParentCreditView]


# --- Invoices ---


class ParentInvoiceView(BaseModel):
    invoice_id: str
    period: str
    status: str
    total_cents: int
    balance_due_cents: int
    currency: str
    due_date: date
    pdf_url: str | None = None
    created_at: datetime
    # Enrollment covered by this invoice so the UI can decide autopay opt-in
    # visibility; None for legacy/unlinked invoices.
    enrollment_id: str | None = None
    # Why a "void" invoice was voided (issue #651), e.g. "enrollment_cancelled";
    # None for every other status.
    void_reason: str | None = None
    #: e.g. ``DEMO-202611-0001``; None for invoices made before numbering.
    invoice_number: str | None = None
    # S57: who and what the invoice is for, and how it was last paid.
    student_name: str | None = None
    class_name: str | None = None
    paid_on: date | None = None
    method_label: str | None = None
    has_receipt: bool = False


class ParentInvoicesResponse(BaseModel):
    invoices: list[ParentInvoiceView]


class ParentInvoiceLineView(BaseModel):
    description: str
    label: str | None = None
    quantity: int
    unit_amount_cents: int
    amount_cents: int


class ParentInvoiceDetailView(ParentInvoiceView):
    lines: list[ParentInvoiceLineView]


# --- Children / attendance / progress ---


class ParentChildView(BaseModel):
    student_id: str
    full_name: str
    # Issue #773: the DERIVED lifecycle, not the dead ``students.status``
    # field the portal used to print. A paused or held child read "active"
    # here for as long as the field had not been hand-edited.
    lifecycle: PersonLifecycle = "never_enrolled"
    #: Resume / return / end date for the state above; None when it has none.
    lifecycle_as_of: date | None = None
    active_session_count: int
    # Issue #740: held enrollments are counted apart from active ones so the
    # card can say "on hold" instead of silently showing one class fewer.
    held_session_count: int = 0
    attended_count: int
    absent_count: int


class ParentEnrollmentView(BaseModel):
    enrollment_id: str
    student_id: str
    student_name: str
    session_id: str
    session_title: str
    status: str
    # Issue #675: a parent's end-of-period cancel is pending; the enrollment
    # stays active (roster, schedule, seat) until this instant.
    pending_cancellation_at: datetime | None = None
    # Issue #740: ISO calendar date the hold is expected to end; None unless
    # the row is held. A date, not an instant — it must not shift by zone.
    hold_return_on: str | None = None
    # Issue #775: a terminal row carried alongside the live ones so a departed
    # child's card shows the class that ended instead of nothing. These three
    # MUST stay declared: the model would otherwise drop them on the floor
    # (pydantic's default extra="ignore") and the portal could never render
    # the departed state the composition takes the trouble to build.
    departed: bool = False
    #: Instant the enrollment ended (withdrawal or removal); None when undated.
    left_on: datetime | None = None
    #: Free-text reason the family or the academy recorded, when there is one.
    departure_reason: str | None = None
    payment_mode: str | None = None
    subscription_status: str | None = None
    autopay_enrollment_status: str | None = None
    last_attempt_outcome: str | None = None
    last_attempt_at: datetime | None = None
    last_failure_code: str | None = None
    autopay_payment_method_type: str | None = None
    autopay_payment_method_label: str | None = None
    autopay_payment_method_last4: str | None = None
    autopay_setup_status: str | None = None
    #: Whether "Set up autopay" can work here: ``free_class`` ($0 fee),
    #: ``manual_payments`` (the academy takes no online payments),
    #: ``unavailable`` (its Stripe account can't charge right now) and
    #: ``not_active`` are the refusals autopay start would return.
    autopay_offer: Literal[
        "available", "free_class", "manual_payments", "not_active", "unavailable"
    ] = "available"


class ParentEnrollmentsResponse(BaseModel):
    enrollments: list[ParentEnrollmentView]
    #: The Stripe billing portal can open (the parent has a Stripe customer).
    billing_portal_available: bool = False


class PauseRequestView(BaseModel):
    pause_request_id: str
    enrollment_id: str
    parent_id: str
    period: str
    pause_kind: str = "fixed"
    resume_on: date | None = None
    review_on: date | None = None
    reason: str
    status: str
    created_at: datetime
    decided_at: datetime | None = None
    decided_by: str | None = None


class PauseRequestsResponse(BaseModel):
    requests: list[PauseRequestView]


class CreatePauseRequest(BaseModel):
    enrollment_id: str
    period: str = ""
    pause_kind: str = "fixed"
    resume_on: date | None = None
    review_on: date | None = None
    reason: str = ""


class ParentChildrenResponse(BaseModel):
    children: list[ParentChildView]


class ParentAttendanceRecordView(BaseModel):
    attendance_id: str
    student_id: str
    student_name: str
    session_id: str
    session_title: str
    status: str
    # "voided" (#554) means the academy annulled the mark; ``previous_status``
    # is what it used to say, so the parent sees that a record changed rather
    # than a row silently vanishing from their history.
    previous_status: str | None = None
    marked_at: datetime
    coach_name: str | None = None


class ParentAttendanceResponse(BaseModel):
    records: list[ParentAttendanceRecordView]
    total: int
    limit: int
    offset: int


class ParentProgressNoteView(BaseModel):
    note_id: str
    student_id: str
    student_name: str
    session_id: str | None = None
    session_title: str | None = None
    coach_id: str | None = None
    coach_name: str | None = None
    body: str
    created_at: datetime


class ParentProgressResponse(BaseModel):
    notes: list[ParentProgressNoteView]
    total: int
    limit: int
    offset: int


# --- Waivers ---


class ParentWaiverStudentView(BaseModel):
    student_id: str
    student_name: str
    status: Literal["signed", "pending", "outdated", "not_required"]
    signed_at: datetime | None = None
    waiver_version: str | None = None
    waiver_signature_id: str | None = None
    # Set when the waiver has adult and minor sections.
    signing_path: Literal["adult", "minor"] | None = None
    date_of_birth_missing: bool = False


class ParentWaiverItemView(BaseModel):
    waiver_template_id: str
    title: str | None = None
    version: str | None = None
    body: str | None = None
    students: list[ParentWaiverStudentView] = []


class ParentWaiverCurrentView(BaseModel):
    required: bool
    # The first waiver, kept flat for clients that predate several waivers.
    waiver_template_id: str | None = None
    title: str | None = None
    version: str | None = None
    body: str | None = None
    students: list[ParentWaiverStudentView] = []
    # Every waiver this parent's children must sign, one entry each.
    waivers: list[ParentWaiverItemView] = []
    # The statement next to the consent checkbox; stored on each signature.
    consent_text: str = ESIGN_CONSENT_TEXT


class ParentSignedWaiverView(BaseModel):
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


class ParentWaiverAcceptRequest(BaseModel):
    signer_name: str | None = None
    # The e-signature consent checkbox; signing is refused without it.
    consent: bool = False
    # Sign for these children only; ``None`` signs for every child who needs it.
    student_ids: list[str] | None = None
    # waiver_template_id -> {section key: initials} for sections marked [initials].
    initials: dict[str, dict[str, str]] | None = None


# --- Child schedule ---


class ParentScheduleEntryView(BaseModel):
    occurrence_id: str
    session_id: str
    session_title: str
    location: str | None = None
    start_at: datetime
    end_at: datetime
    status: str
    coach_name: str | None = None
    # "regular" (standing enrollment) or "makeup" / "trial" for a one-time
    # approved attendance (issue #1038).
    source: Literal["regular", "makeup", "trial"] = "regular"
    cancellation_reason: str | None = None
    # The child already has an absence notice for this date.
    absence_reported: bool = False
    # S43: this parent filed it, so Undo is offered (until class starts).
    absence_undoable: bool = False
    # Drop-off check-in state; None when the academy has the feature off.
    checkin: DropoffCheckinView | None = None
    # Server-computed: show "I've arrived" now.
    can_report_arrival: bool = False
    # That absence's makeup state; only set when absence_reported.
    absence_makeup: AbsenceMakeupView | None = None


class ParentScheduleResponse(BaseModel):
    entries: list[ParentScheduleEntryView]
    total: int
    limit: int
    offset: int


# --- Billing Enrollments ---


class EnrollChildRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    student_id: str
    session_type_id: str
    success_url: str
    cancel_url: str


class BillingEnrollmentResponse(BaseModel):
    enrollment_id: str
    student_id: str
    parent_id: str
    session_type_id: str
    status: str
    redirect_url: str | None = None
    stripe_subscription_id: str | None = None
    billing_start_date: datetime
    enrolled_at: datetime


class CancelBillingEnrollmentResponse(BaseModel):
    enrollment_id: str
    status: str


# --- Sessions ---


class ParentAvailableSessionView(BaseModel):
    session_id: str
    title: str
    location: str
    start_at: datetime
    end_at: datetime
    # IANA zone the class is scheduled in; clients must render start_at/end_at
    # in this zone, not the viewer's browser zone. Null => fall back to the
    # academy timezone from GET /parent/academy.
    timezone: str | None = None
    capacity: int
    enrolled_count: int
    available_seats: int
    amount_cents: int


class ParentAvailableSessionsResponse(BaseModel):
    sessions: list[ParentAvailableSessionView]


# --- Academy info ---


class ParentSelfServiceSwitchesView(BaseModel):
    """What parents can do in the app (Settings overhaul Phase 1 Lane C).
    All default True = today's behaviour. ``can_request_trial`` reflects the
    Public page "Accept free trial requests" toggle rather than a duplicate
    switch on the self-service policy."""

    can_report_absence: bool = True
    can_request_makeup: bool = True
    can_request_pause: bool = True
    can_request_cancel: bool = True
    can_claim_waitlist_offer: bool = True
    can_request_trial: bool = True
    #: Drop-off check-in is opt-in per academy, so it defaults to False.
    dropoff_checkin_enabled: bool = False


class ParentAcademyView(BaseModel):
    display_name: str
    timezone: str | None = None
    contact_email: str | None = None
    contact_phone: str | None = None
    hours_text: str | None = None
    address: str | None = None
    logo_url: str | None = None
    brand_color: str | None = None
    self_service: ParentSelfServiceSwitchesView = Field(
        default_factory=ParentSelfServiceSwitchesView
    )
    #: Owner-edited plain text for manual payers (Settings overhaul Phase 1
    #: Lane C item 5). None/empty = nothing shown.
    payment_instructions: str | None = None
    #: Last published month ("YYYY-MM"); None = the academy never publishes,
    #: so no "not confirmed yet" banner is shown.
    schedule_published_through: str | None = None


# ---------------------------------------------------------------------------
# Messages inbox (UIM13)
# ---------------------------------------------------------------------------


class ParentMessageView(BaseModel):
    message_id: str
    kind: Literal["dm", "announcement"]
    sender_persona: Literal["admin", "coach", "parent"]
    body: str
    created_at: datetime
    read: bool
    #: The session title for a session announcement (#614). Not cosmetic: a
    #: family with three children in three classes cannot tell WHICH class was
    #: cancelled without it. The field has existed on ``Message`` all along and
    #: was simply dropped at this boundary.
    scope_label: str | None = None
    urgency: Literal["routine", "urgent"] = "routine"
    author_display_name: str | None = None
    #: True on what this parent sent to the academy (D-18), so the client
    #: never compares ids to place a bubble.
    mine: bool = False


class ParentSendMessageRequest(BaseModel):
    body: str

    @field_validator("body")
    @classmethod
    def _trimmed_and_capped(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Write a message first.")
        if len(v) > MAX_ACADEMY_MESSAGE_BODY:
            raise ValueError(f"Messages can be up to {MAX_ACADEMY_MESSAGE_BODY} characters.")
        return v


class ParentMessagesResponse(BaseModel):
    messages: list[ParentMessageView]


class ParentMarkMessageReadResponse(BaseModel):
    status: Literal["ok"] = "ok"


# --- Self-service profile (issue #380) ---


class ParentProfileGapsView(BaseModel):
    """Required fields still missing, keyed the same way the frontend labels them."""

    parent: list[str] = []
    children: dict[str, list[str]] = {}
    is_complete: bool


class ParentSelfChildView(BaseModel):
    student_id: str
    full_name: str
    date_of_birth: str | None = None
    emergency_contact_name: str | None = None
    emergency_contact_phone: str | None = None
    medical_notes: str | None = None
    # True when the parent has ticked "no known conditions or allergies" —
    # distinct from medical_notes being None, which means "never answered".
    no_medical_conditions: bool = False


class ParentSelfProfileResponse(BaseModel):
    user_id: str
    display_name: str
    email: str
    email_confirmed: bool
    phone: str | None = None
    children: list[ParentSelfChildView]
    gaps: ParentProfileGapsView


class UpdateParentProfileRequest(BaseModel):
    """Parent editing their own name/phone. Email is deliberately absent — it
    is the Firebase login identifier and is confirmed, not edited, here."""

    model_config = ConfigDict(extra="forbid")

    display_name: str | None = Field(default=None, min_length=1, max_length=120)
    phone: str | None = Field(default=None, max_length=40)


_MIN_BIRTH_YEAR_SPAN = 100


class UpdateParentChildRequest(BaseModel):
    """Parent editing their own child. Field allow-list is enforced by
    ``extra="forbid"`` — status, parent_id, level, etc. are never accepted
    from a parent, no matter what the payload contains."""

    model_config = ConfigDict(extra="forbid")

    date_of_birth: date | None = None
    emergency_contact_name: str | None = Field(default=None, max_length=120)
    emergency_contact_phone: str | None = Field(default=None, max_length=40)
    medical_notes: str | None = Field(default=None, max_length=1000)
    no_medical_conditions: bool = False

    @field_validator("date_of_birth")
    @classmethod
    def validate_date_of_birth(cls, value: date | None) -> date | None:
        if value is None:
            return value
        today = date.today()
        if value > today:
            raise ValueError("date_of_birth cannot be in the future")
        earliest = today.replace(year=today.year - _MIN_BIRTH_YEAR_SPAN)
        if value < earliest:
            raise ValueError("date_of_birth is implausibly far in the past")
        return value


# --- Home aggregate (kid-first Home, slice 4) ---


class ParentHomeNextSessionView(BaseModel):
    """The child's next upcoming occurrence.

    S45: ``coach_name`` is who coaches that date (substitute, else actual,
    else scheduled coach), and the family-info fields come from the class as
    stored (address falls back to the academy's).
    """

    occurrence_id: str
    session_id: str
    session_title: str
    location: str | None = None
    start_at: datetime
    end_at: datetime
    coach_name: str | None = None
    # "regular" (standing enrollment) or "makeup" / "trial" for a one-time
    # approved attendance (issue #1038).
    source: Literal["regular", "makeup", "trial"] = "regular"
    #: S17: the family already reported this class as an absence.
    absence_reported: bool = False
    venue_address: str | None = None
    parking_notes: str | None = None
    what_to_bring: str | None = None
    arrival_minutes_before: int | None = None


class ParentHomeAttendanceView(BaseModel):
    """Marked attendance for the current academy-local month.

    ``total`` counts every marked record, not scheduled sessions — an
    unmarked session is in neither number, so the card never shows a fake 0%.
    """

    present: int = 0
    total: int = 0


class ParentHomeMilestoneView(BaseModel):
    #: ``skill`` is a PASSED skill (a milestone); ``working_on`` is in progress (S18).
    kind: Literal["note", "skill", "working_on"]
    label: str
    at: datetime


class ParentHomeChildView(BaseModel):
    student_id: str
    full_name: str
    next_session: ParentHomeNextSessionView | None = None
    attendance_this_month: ParentHomeAttendanceView
    latest_milestone: ParentHomeMilestoneView | None = None
    #: S45: never marked present or late yet, so Home shows "Before your first class".
    first_class_pending: bool = False


class ParentHomeBalanceView(BaseModel):
    """Family-level money summary — invoices are not reliably attributable to
    one child, so this is never split per card."""

    amount_due_cents: int = 0
    currency: str = "usd"
    due_date: date | None = None
    open_invoice_count: int = 0
    payment_failed: bool = False


class ParentHomeResponse(BaseModel):
    children: list[ParentHomeChildView]
    balance: ParentHomeBalanceView
    month_label: str
    timezone: str


class WaitlistOfferConfirmation(BaseModel):
    """What the parent gets back after claiming a held seat (#828)."""

    waitlist_id: str
    enrollment_id: str


class ParentWaitlistEntryView(BaseModel):
    """One of the family's own waitlist rows (X2).

    ``offer_expires_at`` is set while ``status == "offered"``: the seat is
    held until then. ``expired`` rows stay listed for two weeks so a late
    click on the offer email explains itself.
    """

    waitlist_id: str
    session_id: str
    session_title: str
    schedule_label: str | None = None
    location: str | None = None
    student_id: str
    student_name: str
    status: Literal["waiting", "offered", "expired"]
    joined_at: datetime
    offer_expires_at: datetime | None = None


class ParentWaitlistList(BaseModel):
    entries: list[ParentWaitlistEntryView]


class WaitlistOfferDecline(BaseModel):
    waitlist_id: str
    status: Literal["removed"] = "removed"
