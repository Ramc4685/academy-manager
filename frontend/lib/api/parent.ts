import type { PersonLifecycle } from "@/lib/format/lifecycle-copy";
import type { ParentEmailPreferences } from "@/lib/parent/notification-preferences";

import { apiFetch } from "./client";
import type { SkillStatus } from "./curriculum";
import type { components } from "./generated/v2";

export interface ParentProfile {
  first_name: string;
  last_name: string;
  email?: string | null;
  phone: string;
  /** A referral code carried from the academy page (L9 C2). */
  referral_code?: string;
}

export interface ChildProfile {
  first_name: string;
  last_name: string;
  date_of_birth: string;
  skill_level: "beginner" | "intermediate" | "advanced" | "";
  emergency_contact_name?: string;
  emergency_contact_phone?: string;
  medical_notes?: string;
}

export interface OnboardingApplication {
  application_id: string;
  status:
    | "DRAFT"
    | "CHECKOUT_PENDING"
    | "CHECKOUT_EXPIRED"
    | "PENDING_APPROVAL"
    | "CAPACITY_FAILED_REFUNDING"
    | "REFUNDED"
    | "CAPACITY_FAILED_REFUND_FAILED"
    | "ABANDONED";
  parent_profile: ParentProfile;
  child_profile: ChildProfile;
  selected_session_id: string | null;
  waiver_accepted: boolean;
  /** True when a waiver is assigned to a program: the stepper asks for the class first. */
  waiver_class_first?: boolean;
  /** S47: false when there is no waiver to sign yet; the stepper skips the step. */
  waiver_to_sign?: boolean;
  expires_at: string;
}

export interface ParentPayment {
  payment_id: string;
  amount_cents: number;
  currency: string;
  status: string;
  refunded_cents: number;
  created_at: string;
  session_id: string | null;
  stripe_invoice_id?: string | null;
  stripe_payment_intent_id?: string | null;
  invoice_id?: string | null;
  invoice_period?: string | null;
  /** S57: children the payment covered; empty when unallocated. */
  student_names?: string[];
  /** S57: "Paid in cash" etc., written by the backend; null while not settled. */
  method_label?: string | null;
}

export interface ParentCredit {
  credit_id: string;
  type: string;
  status: string;
  amount_cents: number;
  remaining_amount_cents: number;
  currency: string;
  reason: string;
  expires_at?: string | null;
}

export interface ParentCreditBalance {
  balance_cents: number;
  credits: ParentCredit[];
}

export interface ParentAvailableSession {
  session_id: string;
  title: string;
  location: string;
  start_at: string;
  end_at: string;
  /**
   * IANA zone the class runs in. `start_at`/`end_at` are UTC instants, so they
   * MUST be rendered in this zone (fall back to the academy timezone when
   * null) — never in the viewer's browser zone.
   */
  timezone: string | null;
  capacity: number;
  enrolled_count: number;
  available_seats: number;
  amount_cents: number;
}

export interface EnrollmentQuote {
  snapshot_id: string;
  quote_expires_at?: string | null;
  amount_due_cents: number;
  monthly_price_cents: number;
  billing_period: string;
  total_eligible_classes_this_month: number;
  billable_remaining_classes_this_month: number;
  formula: string;
  message: string;
  next_billing_amount_cents: number;
  next_billing_message: string;
}

export interface ParentChild {
  student_id: string;
  full_name: string;
  /** Issue #773: the derived lifecycle; replaces the dead `status` field. */
  lifecycle: PersonLifecycle;
  /** ISO calendar date the state points at (resume, return, end); may be null. */
  lifecycle_as_of?: string | null;
  active_session_count: number;
  /** Issue #740: enrollments on hold — counted apart from the active ones. */
  held_session_count?: number;
  attended_count: number;
  absent_count: number;
}

export interface ParentEnrollment {
  enrollment_id: string;
  student_id: string;
  student_name: string;
  session_id: string;
  session_title: string;
  status: string;
  /** Issue #675: set while a parent's end-of-period cancel is pending; the enrollment stays active until then. */
  pending_cancellation_at?: string | null;
  /** Issue #740: ISO calendar date a hold is expected to end; null unless status is "held". */
  hold_return_on?: string | null;
  /** Issue #775: a terminal row kept for history — never a seat and never money. */
  departed?: boolean;
  /** Instant the enrollment ended; null when the row was never dated. */
  left_on?: string | null;
  /** Free-text reason recorded when the child left, when there is one. */
  departure_reason?: string | null;
  payment_mode: string | null;
  /** @deprecated Not populated by the v2 BFF; autopay state lives in autopay_enrollment_status. Do not read. */
  subscription_status: string | null;
  autopay_enrollment_status?: string | null;
  last_attempt_outcome?: string | null;
  last_attempt_at?: string | null;
  last_failure_code?: string | null;
  autopay_payment_method_type?: string | null;
  autopay_payment_method_label?: string | null;
  autopay_payment_method_last4?: string | null;
  autopay_setup_status?: string | null;
  /** Whether "Set up autopay" can work; anything but "available" is a refusal autopay start would return. Absent = available. */
  autopay_offer?: "available" | "free_class" | "manual_payments" | "not_active" | "unavailable";
}

export interface ParentInvoice {
  invoice_id: string;
  period: string;
  status: string;
  total_cents: number;
  balance_due_cents: number;
  currency: string;
  due_date: string;
  pdf_url: string | null;
  created_at: string;
  /** Enrollment covered by this invoice; null/absent for legacy or non-enrollment invoices. */
  enrollment_id?: string | null;
  /** Why a "void" invoice was voided (e.g. "enrollment_cancelled"); null for every other status. */
  void_reason?: string | null;
  /** e.g. "DEMO-202611-0001"; null for invoices made before numbering. */
  invoice_number?: string | null;
  /** S57: who and what the invoice is for, and how it was last paid. */
  student_name?: string | null;
  class_name?: string | null;
  paid_on?: string | null;
  method_label?: string | null;
  has_receipt?: boolean;
}

/** S57: GET /parent/money-summary. Every figure is computed by the backend. */
export interface ParentMoneyLine {
  kind: "child" | "discount" | "paid";
  student_id?: string | null;
  label: string;
  detail?: string | null;
  amount_cents: number;
}

export interface ParentMoneySummary {
  currency: string;
  amount_due_cents: number;
  due_date: string | null;
  overdue: boolean;
  days_overdue: number;
  multiple_due_dates: boolean;
  can_pay_online: boolean;
  lines: ParentMoneyLine[];
  periods: { period: string; label: string; billed_cents: number; paid_cents: number; due_cents: number }[];
  last_payment: { amount_cents: number; paid_on: string | null; method_label: string } | null;
}

/** S58: GET /parent/invoices/{id}/receipt — only for the family's own paid invoice. */
export interface ParentReceipt {
  academy: { name: string; address?: string | null; phone?: string | null; email?: string | null; logo_url?: string | null };
  invoice_id: string;
  invoice_number?: string | null;
  period_label: string;
  payer_name?: string | null;
  student_name?: string | null;
  lines: { label: string; amount_cents: number }[];
  total_cents: number;
  currency: string;
  payments: { paid_on: string | null; method: string; amount_cents: number }[];
  balance_cents: number;
  refunded_cents?: number;
  paid_in_full_on: string | null;
}

export interface ParentInvoiceLine {
  description: string;
  label?: string | null;
  quantity: number;
  unit_amount_cents: number;
  amount_cents: number;
}

export interface ParentInvoiceDetail extends ParentInvoice {
  lines: ParentInvoiceLine[];
}

export interface ParentAttendanceRecord {
  attendance_id: string;
  student_id: string;
  student_name: string;
  session_id: string;
  session_title: string;
  /** "voided" (#554) means the academy annulled the mark after the fact. */
  status: string;
  /** What a voided mark used to say, so the change is visible, not silent. */
  previous_status?: string | null;
  marked_at: string;
  coach_name: string | null;
}

export interface ParentProgressNote {
  note_id: string;
  student_id: string;
  student_name: string;
  session_id: string | null;
  session_title: string | null;
  coach_id: string | null;
  coach_name: string | null;
  body: string;
  created_at: string;
}

/** GET /parent/students/{id}/progress-journey — the "how far along" view. */
export interface ParentJourneyMilestone {
  kind: "skills_passed" | "levels_completed";
  count: number;
  reached_at: string;
}

// Older cached journey responses can predate the required/optional breakdown.
interface JourneySkillCounts {
  required_passed?: number;
  required_total?: number;
  optional_passed?: number;
  optional_total?: number;
}

export interface ParentProgressJourney {
  student_id: string;
  program_id: string;
  levels: (JourneySkillCounts & {
    level_id: string;
    name: string;
    number: number;
    state: "done" | "current" | "upcoming";
    color?: string | null;
  })[];
  current_level: (JourneySkillCounts & {
    level_id: string;
    name: string;
    number: number;
    skills_done: number;
    skills_total: number;
    skills_remaining: number;
    has_next_level: boolean;
    /** Omitted (null) when recent passes are too few to estimate honestly. */
    pace_weeks: number | null;
    color?: string | null;
  }) | null;
  skills: {
    skill_id: string;
    name: string;
    state: "got_it" | "working_on_it" | "coming_up";
  }[];
  recent_wins: {
    kind: "skill" | "certificate";
    at: string;
    title: string;
    cert_id: string | null;
    cert_number: string | null;
    /** The coach's optional one-line note to the parent on this win. */
    coach_note?: string | null;
  }[];
  /** Milestones reached (academy setting, Settings > Curriculum); empty when off. */
  milestones?: ParentJourneyMilestone[];
  focus_skill_id: string | null;
  focus_skill_name: string | null;
  /** Finished the last level: every level is done and current_level is null. */
  pathway_complete: boolean;
  practice_drill: {
    skill_id: string;
    skill_name: string | null;
    kind: "YOUTUBE";
    title: string;
    url: string;
  } | null;
}

export interface ParentScheduleEntry {
  occurrence_id: string;
  session_id: string;
  session_title: string;
  location: string | null;
  start_at: string;
  end_at: string;
  status: string;
  coach_name: string | null;
  /**
   * #1038: "regular" for a standing enrollment, "makeup" / "trial" for a
   * one-time approved attendance. Optional for responses that predate it.
   */
  source?: ParentScheduleSource;
  /** Why a cancelled date is off ("Gym not available"); null for a class. */
  cancellation_reason?: string | null;
  /** The child already has an absence notice for this date. Absent on older responses. */
  absence_reported?: boolean;
  /** S43: this parent filed the notice, so Undo is offered until class starts. */
  absence_undoable?: boolean;
  /** Drop-off check-in for this date; null when the academy has the feature off. */
  checkin?: DropoffCheckinView | null;
  /** Server-computed: the "I've arrived" button may be shown right now. */
  can_report_arrival?: boolean;
  /** That absence's makeup state (only when reported). */
  absence_makeup?: AbsenceMakeupView | null;
}

export type DropoffCheckinView = components["schemas"]["DropoffCheckinView"];

/**
 * Tell staff the child has been dropped off for this class date. Idempotent on
 * the server (a repeat tap returns the same row), so a manual Retry is safe.
 * Never queued offline: a stale arrival sent later would be wrong.
 */
export function reportArrival(studentId: string, occurrenceId: string): Promise<DropoffCheckinView> {
  return apiFetch(
    `/parent/children/${encodeURIComponent(studentId)}/occurrences/${encodeURIComponent(occurrenceId)}/arrival`,
    { method: "POST" },
  );
}

export type ParentScheduleSource = "regular" | "makeup" | "trial";

/**
 * #1038: the class an approved make-up / trial puts the child in, resolved
 * by the backend (never just a raw occurrence id). `start_at`/`end_at` are
 * UTC instants; render them in `timezone` (the academy's IANA zone).
 */
export interface AssignedClassView {
  occurrence_id: string;
  session_id: string;
  session_title: string;
  location: string | null;
  start_at: string;
  end_at: string;
  timezone: string | null;
  status: string;
}

export interface ParentScheduleResponse {
  entries: ParentScheduleEntry[];
  total: number;
  limit: number;
  offset: number;
}

export interface ParentPauseRequest {
  pause_request_id: string;
  parent_id: string;
  enrollment_id: string;
  period: string;
  pause_kind: "fixed" | "indefinite";
  resume_on: string | null;
  review_on: string | null;
  reason: string | null;
  status: "pending" | "approved" | "declined";
  created_at: string;
  decided_at: string | null;
  decided_by: string | null;
}

export interface RegistrationWaiverItem {
  waiver_template_id: string;
  title: string | null;
  version: string;
  body: string;
}

export interface RegistrationWaiver {
  configured: boolean;
  version: string | null;
  body: string | null;
  /** Every waiver to sign for the chosen class; the flat fields above are the first. */
  waivers?: RegistrationWaiverItem[];
  /** The statement beside the consent checkbox; stored with the acceptance. */
  consent_text?: string;
  /** True when a waiver is assigned to a program: ask for the class first. */
  class_first?: boolean;
}

export function getRegistrationWaiver(sessionId?: string | null): Promise<RegistrationWaiver> {
  const query = sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : "";
  return apiFetch(`/parent/onboarding/waiver${query}`, { method: "GET" });
}

/** Resumes `applicationId` ("Finish registration") or the latest application. */
export function startOnboarding(applicationId?: string | null): Promise<OnboardingApplication> {
  return apiFetch("/parent/onboarding/start", {
    method: "POST",
    body: JSON.stringify(applicationId ? { application_id: applicationId } : {}),
  });
}

/**
 * S02: a registration that is not finished or not yet confirmed.
 * `finish` goes back into the wizard; `waiting` is the academy's turn.
 */
export interface ParentRegistration {
  application_id: string;
  child_first_name: string;
  session_id: string | null;
  session_title: string | null;
  schedule_label: string | null;
  status: string;
  state: "finish" | "paying" | "waiting" | "waitlisted" | "declined";
  submitted_at: string;
}

export function listParentRegistrations(): Promise<{ registrations: ParentRegistration[] }> {
  return apiFetch("/parent/registrations", { method: "GET" });
}

export function patchOnboarding(
  application_id: string,
  patch: {
    parent_profile?: Partial<ParentProfile>;
    child_profile?: Partial<ChildProfile>;
    selected_session_id?: string;
    accept_waiver?: boolean;
    /** Required with accept_waiver: the typed full legal name and consent box. */
    signer_name?: string;
    consent?: boolean;
    /** waiver_template_id -> {section key: initials} for sections marked [initials]. */
    initials?: Record<string, Record<string, string>>;
  },
): Promise<OnboardingApplication> {
  return apiFetch(`/parent/onboarding/${application_id}`, {
    method: "PATCH",
    body: JSON.stringify(patch),
  });
}

export function getOnboardingStatus(
  application_id: string,
): Promise<OnboardingApplication> {
  return apiFetch(`/parent/onboarding/${application_id}/status`, {
    method: "GET",
  });
}

export function startCheckout(payload: {
  application_id: string;
  success_url: string;
  cancel_url: string;
  /**
   * The quote snapshot the review step displayed. Checkout consumes and
   * charges exactly this one, so the parent pays the figure they read
   * instead of a re-quote taken at click time (#731).
   */
  snapshot_id?: string;
}): Promise<{ payment_id: string; redirect_url: string }> {
  return apiFetch("/parent/checkout/start", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

// The billing start is the server's clock, not the caller's: checkout charges
// the snapshot this quote mints (#731), so there is deliberately no start_date
// a parent could use to price their own first month down.
export function quoteEnrollment(payload: {
  student_id?: string | null;
  session_id: string;
}): Promise<EnrollmentQuote> {
  return apiFetch("/parent/enrollments/quote", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function startAutopay(payload: {
  enrollment_id: string;
  success_url: string;
  cancel_url: string;
}): Promise<{ subscription_id: string; checkout_session_id: string; redirect_url: string }> {
  return apiFetch("/parent/autopay/start", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function openBillingPortal(payload: {
  return_url: string;
}): Promise<{ redirect_url: string }> {
  return apiFetch("/parent/billing/portal", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function getCheckoutStatus(checkoutSessionId: string): Promise<{
  checkout_session_id: string;
  payment_id: string | null;
  /** "processing" == Stripe took the money, our webhook has not landed yet. */
  status: string;
  parent_id: string;
  /** Invoices this checkout is settling (issue #635). */
  invoice_ids?: string[];
}> {
  return apiFetch(`/parent/checkout/status/${checkoutSessionId}`, {
    method: "GET",
  });
}

export function listAvailableParentSessions(): Promise<{
  sessions: ParentAvailableSession[];
}> {
  return apiFetch("/parent/sessions/available", { method: "GET" });
}

export function listParentPayments(): Promise<{ payments: ParentPayment[] }> {
  return apiFetch("/parent/payments", { method: "GET" });
}

export function listParentInvoices(): Promise<{ invoices: ParentInvoice[] }> {
  return apiFetch("/parent/invoices", { method: "GET" });
}

export function getParentMoneySummary(): Promise<ParentMoneySummary> {
  return apiFetch("/parent/money-summary", { method: "GET" });
}

export function getParentReceipt(invoiceId: string): Promise<ParentReceipt> {
  return apiFetch(`/parent/invoices/${encodeURIComponent(invoiceId)}/receipt`, { method: "GET" });
}

export function getParentInvoice(invoiceId: string): Promise<ParentInvoiceDetail> {
  return apiFetch(`/parent/invoices/${encodeURIComponent(invoiceId)}`, { method: "GET" });
}

export function startParentInvoicePayment(
  invoiceId: string,
  payload: {
    success_url: string;
    cancel_url: string;
    /** When true, the payment also saves the method and enrolls the covered enrollment in autopay. */
    enroll_autopay: boolean;
    /** Also pay the same student's other open invoices (the bundle a balance invoice email quoted). */
    bundle_student_balance?: boolean;
  },
): Promise<{ invoice_id: string; redirect_url: string }> {
  return apiFetch(`/parent/invoices/${encodeURIComponent(invoiceId)}/pay`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function startParentBalancePayment(payload: {
  success_url: string;
  cancel_url: string;
  /** When true, the payment also saves the method and enrolls all covered enrollments in autopay. */
  enroll_autopay: boolean;
}): Promise<{ redirect_url: string }> {
  return apiFetch("/parent/invoices/pay-balance", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function listParentCredits(): Promise<ParentCreditBalance> {
  return apiFetch("/parent/credits", { method: "GET" });
}

export function listParentChildren(): Promise<{ children: ParentChild[] }> {
  return apiFetch("/parent/children", { method: "GET" });
}

export function listParentEnrollments(): Promise<{
  enrollments: ParentEnrollment[];
  /** The Stripe billing portal can open for this parent. */
  billing_portal_available?: boolean;
}> {
  return apiFetch("/parent/enrollments", { method: "GET" });
}

export function listParentAttendance(): Promise<{
  records: ParentAttendanceRecord[];
}> {
  return apiFetch("/parent/attendance", { method: "GET" });
}

export function listParentProgress(): Promise<{ notes: ParentProgressNote[] }> {
  return apiFetch("/parent/progress", { method: "GET" });
}

/** One child's coach notes; the server scopes to the parent's own children. */
export function listParentChildProgress(
  studentId: string,
): Promise<{ notes: ParentProgressNote[] }> {
  return apiFetch(`/parent/progress?student_id=${encodeURIComponent(studentId)}&limit=200`, {
    method: "GET",
  });
}

export interface ParentSkillNoteView {
  note_id: string;
  skill_name: string;
  body: string;
  shared_at: string;
}

/** Skill notes a coach shared with this family (D-15). */
export function listParentChildSkillNotes(
  studentId: string,
): Promise<{ notes: ParentSkillNoteView[] }> {
  return apiFetch(`/parent/students/${encodeURIComponent(studentId)}/coach-notes`, {
    method: "GET",
  });
}

export function getParentProgressJourney(
  studentId: string,
): Promise<ParentProgressJourney> {
  return apiFetch<ParentProgressJourney>(
    `/parent/students/${encodeURIComponent(studentId)}/progress-journey`,
    { method: "GET" },
  );
}

export function listParentPauseRequests(): Promise<{
  requests: ParentPauseRequest[];
}> {
  return apiFetch("/parent/pause-requests", { method: "GET" });
}

export function getChildSchedule(
  studentId: string,
  range?: { from: string; to: string },
): Promise<ParentScheduleResponse> {
  const query = range
    ? `?${new URLSearchParams({ from: range.from, to: range.to, limit: "200" })}`
    : "";
  return apiFetch(
    `/parent/children/${encodeURIComponent(studentId)}/schedule${query}`,
    { method: "GET" },
  );
}

/** The parent's private phone-calendar subscription link (404 when off). */
export function getCalendarFeedLink(): Promise<{ url: string }> {
  return apiFetch("/parent/calendar-feed", { method: "GET" });
}

/** A new link; every older one stops working. */
export function resetCalendarFeedLink(): Promise<{ url: string }> {
  return apiFetch("/parent/calendar-feed/reset", { method: "POST" });
}

export interface ParentSelfServiceSwitches {
  can_report_absence: boolean;
  can_request_makeup: boolean;
  can_request_pause: boolean;
  can_request_cancel: boolean;
  can_claim_waitlist_offer: boolean;
  // Reflects the Public page "Accept free trial requests" toggle, not a
  // duplicate switch — see backend/v2/interfaces/parent/views.py.
  can_request_trial: boolean;
  dropoff_checkin_enabled?: boolean;
}

export const DEFAULT_PARENT_SELF_SERVICE_SWITCHES: ParentSelfServiceSwitches = {
  can_report_absence: true,
  can_request_makeup: true,
  can_request_pause: true,
  can_request_cancel: true,
  can_claim_waitlist_offer: true,
  can_request_trial: true,
};

export interface ParentAcademy {
  display_name: string;
  timezone: string | null;
  contact_email: string | null;
  contact_phone: string | null;
  hours_text: string | null;
  address: string | null;
  logo_url: string | null;
  brand_color: string | null;
  self_service?: ParentSelfServiceSwitches;
  // Owner-edited plain text for manual payers; null/empty = nothing shown.
  payment_instructions?: string | null;
  /**
   * Last month ("YYYY-MM") whose class dates the academy published as final.
   * null = the academy does not publish, so no "not confirmed" banner.
   */
  schedule_published_through?: string | null;
}

export function getParentAcademy(): Promise<ParentAcademy> {
  return apiFetch("/parent/academy", { method: "GET" });
}

export function createParentPauseRequest(payload: {
  enrollment_id: string;
  period?: string;
  pause_kind: "fixed" | "indefinite";
  resume_on?: string | null;
  review_on?: string | null;
  reason?: string;
}): Promise<ParentPauseRequest> {
  return apiFetch("/parent/pause-requests", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

// --- Waivers ---

export type ParentWaiverStatus =
  | "signed"
  | "pending"
  | "outdated"
  | "not_required";

export interface ParentWaiverStudentView {
  student_id: string;
  student_name: string;
  status: ParentWaiverStatus;
  signed_at: string | null;
  waiver_version: string | null;
  /** The signature behind a signed status; opens the signed copy. */
  waiver_signature_id?: string | null;
  /** Adult or parent/guardian release, from the child's date of birth. */
  signing_path?: "adult" | "minor" | null;
  /** The waiver has age sections and this child has no date of birth yet. */
  date_of_birth_missing?: boolean;
}

export interface ParentWaiverItemView {
  waiver_template_id: string;
  title: string | null;
  version: string | null;
  body: string | null;
  students: ParentWaiverStudentView[];
}

export interface ParentWaiverCurrentView {
  required: boolean;
  waiver_template_id: string | null;
  title: string | null;
  version: string | null;
  body: string | null;
  students: ParentWaiverStudentView[];
  /** Every waiver this parent's children must sign; the flat fields above are the first. */
  waivers?: ParentWaiverItemView[];
  /** The statement beside the consent checkbox; stored on every signature. */
  consent_text: string;
}

export function getParentCurrentWaiver(): Promise<ParentWaiverCurrentView> {
  return apiFetch("/parent/waivers/current", { method: "GET" });
}

export function acceptParentWaiver(payload: {
  signer_name: string;
  consent: boolean;
  /** Sign for these children only; omit to sign for every child who needs it. */
  student_ids?: string[];
  /** waiver_template_id -> {section key: initials} for sections marked [initials]. */
  initials?: Record<string, Record<string, string>>;
}): Promise<ParentWaiverCurrentView> {
  return apiFetch("/parent/waivers/accept", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

// --- Per-child AI/video consent (Phase 3 E1): stored, authorizes nothing yet ---

export type AiVideoConsentRow = components["schemas"]["AiVideoConsentRow"];
export type ParentAiVideoConsentView = components["schemas"]["ParentAiVideoConsentView"];

export function getParentAiVideoConsent(): Promise<ParentAiVideoConsentView> {
  return apiFetch("/parent/waivers/ai-video-consent", { method: "GET" });
}

export function grantParentAiVideoConsent(
  studentId: string,
  textVersion: string,
): Promise<ParentAiVideoConsentView> {
  return apiFetch(`/parent/waivers/ai-video-consent/${encodeURIComponent(studentId)}/grant`, {
    method: "POST",
    body: JSON.stringify({ text_version: textVersion, consent: true }),
  });
}

export function revokeParentAiVideoConsent(studentId: string): Promise<ParentAiVideoConsentView> {
  return apiFetch(`/parent/waivers/ai-video-consent/${encodeURIComponent(studentId)}/revoke`, {
    method: "POST",
  });
}

/** A signed waiver as a document: the exact text plus its audit trail. */
export interface SignedWaiverCopy {
  waiver_signature_id: string;
  student_name: string;
  title: string | null;
  version: string | null;
  body: string;
  content_hash: string | null;
  signed_at: string | null;
  signer_name: string;
  signer_email: string | null;
  consent_text: string | null;
  ip_address: string | null;
  user_agent: string | null;
  initials?: Record<string, string>;
  signing_path?: "adult" | "minor" | null;
}

export function getParentSignedWaiver(waiverSignatureId: string): Promise<SignedWaiverCopy> {
  return apiFetch(`/parent/waivers/signatures/${encodeURIComponent(waiverSignatureId)}`, {
    method: "GET",
  });
}

// --- Self-service requests (absences, makeups, trials, self-cancel) ---

export interface AbsenceNoticeView {
  notice_id: string;
  student_id: string;
  occurrence_id: string;
  session_id: string;
  submitted_by: string;
  submitted_at: string;
  notice_window_met: boolean;
  missed_class?: AssignedClassView | null;
  /** Where this absence stands with makeups; null when it couldn't be resolved. */
  makeup?: AbsenceMakeupView | null;
}

/**
 * Server-derived makeup state of a reported absence. "requested" is a pending
 * request awaiting the academy. The client only displays it.
 */
export type AbsenceMakeupState = "reported" | "eligible" | "requested" | "booked" | "expired";

export interface AbsenceMakeupView {
  state: AbsenceMakeupState;
  /** eligible: last day to request a makeup. */
  expires_at?: string | null;
  /** reported: why a past class can't be made up. */
  reason?: string | null;
  /** booked: the makeup class. */
  booked_class?: AssignedClassView | null;
}

export function listParentAbsences(): Promise<{ notices: AbsenceNoticeView[] }> {
  return apiFetch("/parent/absences", { method: "GET" });
}

export function submitAbsenceNotice(payload: {
  student_id: string;
  occurrence_id: string;
}): Promise<AbsenceNoticeView> {
  return apiFetch("/parent/absences", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

/** S43: undo a reported absence; the server refuses once the class has started. */
export function withdrawAbsenceNotice(payload: {
  student_id: string;
  occurrence_id: string;
}): Promise<void> {
  return apiFetch(
    `/parent/absences/${encodeURIComponent(payload.student_id)}/${encodeURIComponent(payload.occurrence_id)}`,
    { method: "DELETE" },
  );
}

export interface MakeupRequestView {
  request_id: string;
  student_id: string;
  missed_occurrence_id: string;
  requested_target_occurrence_id: string | null;
  status: string;
  expires_at: string;
  denial_reason: string | null;
  decided_by: string | null;
  decided_at: string | null;
  approved_target_occurrence_id: string | null;
  created_at: string;
  /** #1038: set only while the approval stands. */
  assigned_class?: AssignedClassView | null;
}

export function listParentMakeups(): Promise<{ makeups: MakeupRequestView[] }> {
  return apiFetch("/parent/makeups", { method: "GET" });
}

export function submitMakeupRequest(payload: {
  student_id: string;
  missed_occurrence_id: string;
  requested_target_occurrence_id?: string | null;
}): Promise<MakeupRequestView> {
  return apiFetch("/parent/makeups", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export interface MakeupTargetView {
  occurrence_id: string;
  session_id: string;
  title: string;
  start_at: string;
  end_at: string;
  open_slots: number;
}

export function listEligibleMakeupTargets(params: {
  student_id: string;
  missed_occurrence_id: string;
}): Promise<{ targets: MakeupTargetView[] }> {
  const query = new URLSearchParams({
    student_id: params.student_id,
    missed_occurrence_id: params.missed_occurrence_id,
  });
  return apiFetch(`/parent/makeups/eligible-targets?${query.toString()}`, {
    method: "GET",
  });
}

/**
 * #1037/#1041: one missed class one child can still request a makeup for,
 * as the server's own eligibility rules see it. Siblings in the same class
 * share an occurrence, so a row is keyed by student AND occurrence.
 */
export interface MakeupCandidateView {
  student_id: string;
  student_name: string;
  occurrence_id: string;
  session_id: string;
  class_title: string;
  start_at: string;
  end_at: string;
  has_notice: boolean;
  expires_at: string;
}

/** #1041: a class the parent flagged that can't be made up, and why. */
export interface IneligibleMakeupView {
  student_id: string;
  student_name: string;
  occurrence_id: string;
  class_title: string;
  start_at: string;
  reason: string;
}

export interface MakeupCandidatesResponse {
  candidates: MakeupCandidateView[];
  makeups_enabled: boolean;
  requires_notice: boolean;
  ineligible: IneligibleMakeupView[];
}

export function listMakeupCandidates(): Promise<MakeupCandidatesResponse> {
  return apiFetch("/parent/makeups/candidates", { method: "GET" });
}

export type TrialRequestStudentRef = "prospective" | "existing_student";

export interface TrialRequestView {
  request_id: string;
  student_ref: string;
  student_id: string | null;
  prospective_child_name: string | null;
  prospective_child_dob: string | null;
  requested_session_id: string;
  preferred_start: string;
  preferred_end: string;
  status: string;
  assigned_occurrence_id: string | null;
  linked_application_id: string | null;
  denial_reason: string | null;
  decided_by: string | null;
  decided_at: string | null;
  created_at: string;
  /** #1038: set only while the approval stands (also for prospective children). */
  assigned_class?: AssignedClassView | null;
}

export function listParentTrialRequests(): Promise<{ trials: TrialRequestView[] }> {
  return apiFetch("/parent/trial-requests", { method: "GET" });
}

// --- Waitlist offers (#828, X2) ---
//
// A freed seat is held for the family for a few days and they are emailed;
// the email lands on /parent/requests, which lists these and confirms or
// declines. `offer_expires_at` is set while `status === "offered"`.

export type ParentWaitlistStatus = "waiting" | "offered" | "expired";

export interface ParentWaitlistEntry {
  waitlist_id: string;
  session_id: string;
  session_title: string;
  schedule_label: string | null;
  location: string | null;
  student_id: string;
  student_name: string;
  status: ParentWaitlistStatus;
  joined_at: string;
  offer_expires_at: string | null;
}

export function listParentWaitlist(): Promise<{ entries: ParentWaitlistEntry[] }> {
  return apiFetch("/parent/waitlist", { method: "GET" });
}

export function confirmWaitlistOffer(waitlistId: string): Promise<{
  waitlist_id: string;
  enrollment_id: string;
  /** Pay first: set when the seat is held until this invoice is paid. */
  invoice_id?: string | null;
  payment_due_by?: string | null;
}> {
  return apiFetch(`/parent/waitlist/${encodeURIComponent(waitlistId)}/confirm`, {
    method: "POST",
  });
}

export function declineWaitlistOffer(
  waitlistId: string,
): Promise<{ waitlist_id: string; status: "removed" }> {
  return apiFetch(`/parent/waitlist/${encodeURIComponent(waitlistId)}/decline`, {
    method: "POST",
  });
}

export function submitTrialRequest(payload: {
  student_ref: TrialRequestStudentRef;
  requested_session_id: string;
  preferred_start: string;
  preferred_end: string;
  student_id?: string | null;
  prospective_child_name?: string | null;
  prospective_child_dob?: string | null;
}): Promise<TrialRequestView> {
  return apiFetch("/parent/trial-requests", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export interface CancellationPreview {
  allowed: boolean;
  notice_met: boolean;
  fee_cents: number;
  effective_timing: string;
  policy: Record<string, unknown>;
  blocked_reason: string | null;
  /** Issue #675: when the cancel takes effect (now, or the academy-local month end). */
  effective_at?: string | null;
}

export function getCancellationPreview(
  enrollmentId: string,
): Promise<CancellationPreview> {
  return apiFetch(
    `/parent/enrollments/${encodeURIComponent(enrollmentId)}/cancellation-preview`,
    { method: "GET" },
  );
}

export interface SelfCancelResult {
  enrollment_id: string;
  /** "cancelled" (immediate) or "pending_cancellation" (end of period, issue #675). */
  status: string;
  fee_cents: number;
  effective_timing: string;
  cancelled_at: string;
  pending_cancellation_at?: string | null;
}

export function selfCancelEnrollment(
  enrollmentId: string,
  payload: { reason: string },
): Promise<SelfCancelResult> {
  return apiFetch(
    `/parent/enrollments/${encodeURIComponent(enrollmentId)}/self-cancel`,
    {
      method: "POST",
      body: JSON.stringify(payload),
    },
  );
}

// --- Self-service profile (issue #380) ---

export interface ProfileGaps {
  parent: string[];
  children: Record<string, string[]>;
  is_complete: boolean;
}

export interface ParentSelfChild {
  student_id: string;
  full_name: string;
  date_of_birth: string | null;
  emergency_contact_name: string | null;
  emergency_contact_phone: string | null;
  medical_notes: string | null;
  no_medical_conditions: boolean;
}

export interface ParentSelfProfile {
  user_id: string;
  display_name: string;
  email: string;
  email_confirmed: boolean;
  phone: string | null;
  children: ParentSelfChild[];
  gaps: ProfileGaps;
}

export function getParentProfile(): Promise<ParentSelfProfile> {
  return apiFetch("/parent/profile", { method: "GET" });
}

export function updateParentProfile(payload: {
  display_name?: string;
  phone?: string;
}): Promise<ParentSelfProfile> {
  return apiFetch("/parent/profile", {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function confirmParentEmail(): Promise<ParentSelfProfile> {
  return apiFetch("/parent/profile/confirm-email", { method: "POST" });
}

/**
 * Email opt-outs for the signed-in parent (#778). The PUT body forbids
 * unknown keys server-side, so send exactly the three flags back — never the
 * whole response object.
 */
export function getParentEmailPreferences(): Promise<ParentEmailPreferences> {
  return apiFetch("/parent/email-preferences", { method: "GET" });
}

export function updateParentEmailPreferences(
  payload: ParentEmailPreferences,
): Promise<ParentEmailPreferences> {
  return apiFetch("/parent/email-preferences", {
    method: "PUT",
    body: JSON.stringify({
      campaigns_opted_out: payload.campaigns_opted_out,
      digests_opted_out: payload.digests_opted_out,
      notifications_opted_out: payload.notifications_opted_out ?? false,
    }),
  });
}

export function updateParentChild(
  studentId: string,
  payload: {
    date_of_birth?: string;
    emergency_contact_name?: string;
    emergency_contact_phone?: string;
    medical_notes?: string;
    no_medical_conditions?: boolean;
  },
): Promise<ParentSelfProfile> {
  return apiFetch(`/parent/children/${encodeURIComponent(studentId)}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

/** The parent's referral code and rewards (L9 C2); ``enabled: false`` while the academy has it off. */
export type ParentReferral = components["schemas"]["ParentReferralResponse"];

export function getParentReferral(): Promise<ParentReferral> {
  return apiFetch<ParentReferral>("/parent/referral", { method: "GET" });
}
