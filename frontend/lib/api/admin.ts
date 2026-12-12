/**
 * Typed admin BFF client.
 *
 * Wraps all /api/v2/admin/* endpoints. Types are hand-declared until
 * the openapi-typescript generator produces lib/api/generated/v2.d.ts.
 */

import type { AiVideoConsentRow, SignedWaiverCopy } from "@/lib/api/parent";
import type {
  BillingRulesView,
  UpdateBillingRulesRequest,
} from "@/lib/billing-rules-form";
import type { DepartureReasonCode } from "@/lib/admin/departure-reasons";
import type { PersonLifecycle } from "@/lib/format/lifecycle-copy";
import type { ManualPaymentMethod } from "@/lib/payment-methods";

import { apiFetch } from "./client";
import type { components } from "./generated/v2";

// ---------------------------------------------------------------------------
// Domain types
// ---------------------------------------------------------------------------

export interface AdminSessionView {
  session_id: string;
  coach_id: string;
  coach_name: string | null;
  /**
   * Per-session assistant coaches (`assistant_coach` role). They get the coach
   * shell scoped to this session — attendance, skills, notes — and are never
   * paid by payroll. `assistant_coach_names` is resolved like `coach_name`.
   */
  assistant_coach_ids: string[];
  assistant_coach_names: string[];
  title: string;
  location: string;
  start_at: string; // ISO 8601
  end_at: string; // ISO 8601
  days_of_week: string[];
  start_time: string | null;
  end_time: string | null;
  timezone: string | null;
  capacity: number;
  amount_cents?: number | null;
  /** S10: no fee was ever set (null); a free class (0) is priced. Server-derived. */
  unpriced?: boolean;
  status: "scheduled" | "cancelled" | "completed";
  enrolled_count: number;
  /** Of enrolled_count: children never invoiced (they still take a seat). */
  not_billed_count?: number;
  waitlist_count: number;
  // Communication pack (#613) — optional per-session onboarding facts.
  whatsapp_group_link?: string | null;
  venue_address?: string | null;
  parking_notes?: string | null;
  what_to_bring?: string | null;
  arrival_minutes_before?: number | null;
  coach_contact_policy?: string | null;
  absence_policy?: string | null;
  /** Set only by the all-classes list (`window=all`), on the academy's clock. */
  phase?: "active" | "upcoming" | "ended" | null;
}

export interface AdminSessionList {
  sessions: AdminSessionView[];
}

export interface AdminSessionOccurrenceView {
  occurrence_id: string;
  session_id: string;
  start_at: string;
  end_at: string;
  status: "scheduled" | "cancelled" | "completed";
  /** Why this date is off (#671); a live date carries null. */
  cancellation_reason: string | null;
  cancelled_at: string | null;
  scheduled_coach_id: string;
  actual_coach_id: string | null;
  substitute_coach_id: string | null;
  attendance_marked_count: number;
  attendance_marked_by: string[];
  attendance_last_marked_at: string | null;
  coach_attendance: AdminCoachAttendanceView[];
}

export interface AdminSessionOccurrenceList {
  occurrences: AdminSessionOccurrenceView[];
}

export interface AdminCoachAttendanceView {
  attendance_id: string;
  occurrence_id: string;
  coach_id: string;
  status: "present" | "absent";
  role: "lead" | "assistant";
  source: "coach_self" | "admin";
  marked_by: string;
  marked_at: string;
  rate_override_minor: number | null;
  note: string;
}

/** One student's recorded mark for one dated occurrence (#517, #554). */
export interface AdminStudentAttendanceView {
  attendance_id: string;
  occurrence_id: string;
  session_id: string;
  /** S25: resolved server-side inside the tenant; "Former student" when gone. */
  student_name?: string | null;
  student_id: string;
  /** "voided" is an admin annulment: the row stays, but counts as unmarked. */
  status: "present" | "absent" | "late" | "voided";
  previous_status: "present" | "absent" | "late" | "voided" | null;
  corrected_by: string | null;
  corrected_at: string | null;
  correction_reason: string | null;
  marked_by: string | null;
  marked_at: string | null;
}

export interface AdminStudentAttendanceList {
  attendance: AdminStudentAttendanceView[];
  /** Drop-off check-in breakdown; null when the academy has the feature off. */
  dropoff?: AdminOccurrenceDropoffView | null;
}

export type AdminOccurrenceDropoffView = components["schemas"]["AdminOccurrenceDropoffView"];
export type StaffDropoffCheckinView = components["schemas"]["StaffDropoffCheckinView"];

export interface UpdateSessionOccurrenceCoachRequest {
  actual_coach_id?: string | null;
  substitute_coach_id?: string | null;
  reason: string;
}

export interface UpdateOccurrenceReplacementRequest {
  replacement_coach_id?: string | null;
  reason?: string | null;
}

export interface AddSessionReplacementRequest {
  date: string;
  replacement_coach_id: string;
  reason?: string | null;
}

export interface UpdateOccurrenceCoachAttendanceRequest {
  coach_id: string;
  status: "present" | "absent";
  role: "lead" | "assistant";
  rate_override_minor?: number | null;
  note?: string;
}

export interface CreateSessionRequest {
  coach_id: string;
  assistant_coach_ids?: string[];
  title: string;
  location: string;
  start_at?: string | null;
  end_at?: string | null;
  days_of_week?: string[];
  start_time?: string | null;
  end_time?: string | null;
  timezone?: string | null;
  capacity: number;
  amount_cents?: number | null;
  whatsapp_group_link?: string | null;
  venue_address?: string | null;
  parking_notes?: string | null;
  what_to_bring?: string | null;
  arrival_minutes_before?: number | null;
  coach_contact_policy?: string | null;
  absence_policy?: string | null;
}

export interface EditSessionRequest {
  coach_id?: string;
  /** Omit (or undefined) to leave unchanged; `[]` clears every assistant. */
  assistant_coach_ids?: string[] | null;
  title?: string;
  location?: string;
  start_at?: string | null;
  end_at?: string | null;
  days_of_week?: string[];
  start_time?: string | null;
  end_time?: string | null;
  timezone?: string | null;
  capacity?: number;
  amount_cents?: number | null;
  whatsapp_group_link?: string | null;
  venue_address?: string | null;
  parking_notes?: string | null;
  what_to_bring?: string | null;
  arrival_minutes_before?: number | null;
  coach_contact_policy?: string | null;
  absence_policy?: string | null;
  reason?: string;
}

// Issue #699 (vocabulary migration): "withdrawn"/"cancelled" are the legacy
// spellings of "dropped"/"deleted"; "held"/"reclaim_pending" are issue #697's
// hold states. Both spellings of each renamed status are accepted for the
// dual-read era — see backend/v2/contexts/enrollment/domain/models.py
// canonical_status(). "paused" -> "held" is NOT a rename (see that file's
// docstring); both remain distinct statuses.
export type EnrollmentStatus =
  | "active"
  | "paused"
  | "held"
  | "reclaim_pending"
  | "cancelled"
  | "deleted"
  | "withdrawn"
  | "dropped";

export interface AdminEnrollmentView {
  enrollment_id: string;
  /** Never invoiced; on the roster but out of the headcount. */
  not_billed?: boolean;
  session_id: string;
  student_id: string;
  parent_id: string;
  /** Parent's display name, for naming who gets emailed. Null when unset. */
  parent_name: string | null;
  full_name: string;
  status: EnrollmentStatus;
  /** Issue #675: parent end-of-period cancel pending; still on the roster until then. */
  pending_cancellation_at?: string | null;
  enrolled_at: string | null;
  level?: string | null;
  pathway_program_id?: string | null;
  pathway_level_id?: string | null;
  pathway_level_sequence?: number | null;
  pathway_level_name?: string | null;
  pathway_placement_status?: string;
  pathway_skills_total?: number;
  pathway_skills_completed?: number;
  pathway_skills_ready_for_test?: number;
  pathway_completion_percentage?: number;
  pathway_next_action?: string;
  dues_status?: "current" | "due" | "overdue";
  /** Latest lifecycle event on the seat (L2 A0-12); null when none. */
  latest_event_type?: string | null;
  latest_event_date?: string | null;
}

export interface AdminEnrollmentList {
  enrollments: AdminEnrollmentView[];
}

/**
 * Pay first (2026-12-08). `payment_link` (default): hold the seat 48h and email
 * the prorated first month. `record_payment`: staff took the money now.
 * `free`: owner only; seated now and marked Not billed.
 */
export type RosterAddBillingMode = "payment_link" | "record_payment" | "free";

export type ManualPaymentMethodValue = "cash" | "check" | "zelle" | "venmo" | "bank_transfer" | "other";

export interface CreateEnrollmentRequest {
  session_id: string;
  student_id: string;
  parent_id: string;
  full_name: string;
  /** D-10: omitted places a new child on the first pathway level. */
  start_level_id?: string;
  billing_mode?: RosterAddBillingMode;
  payment_method?: ManualPaymentMethodValue;
  reference_number?: string | null;
  /** record_payment: the amount staff took; refused if the first month differs. */
  amount_received_cents?: number | null;
}

export interface RosterAddResult extends Omit<AdminEnrollmentView, "status"> {
  /** `pending_payment` while the seat waits on the first month's invoice. */
  status: EnrollmentStatus | "pending_payment";
  hold_id?: string | null;
  invoice_id?: string | null;
  amount_cents?: number | null;
  payment_due_by?: string | null;
}

export interface TransferEnrollmentRequest {
  target_session_id: string;
  effective_date: string;
  reason?: string;
}

/** Issue #697: a hold keeps the seat; `return_on` is required by the backend. */
export interface HoldEnrollmentRequest {
  return_on: string;
  reason?: string | null;
}

export interface ReturnFromHoldRequest {
  reason?: string | null;
}

export interface WithdrawEnrollmentRequest {
  effective_date: string;
  outcome?: "credit" | "refund" | "adjustment";
  reason: string;
  /** Issue #775: the closed-vocabulary departure reason, beside the note. */
  reason_code?: DepartureReasonCode;
  /**
   * Issue #820: schedule the drop for the academy-local period end instead of
   * performing it now (the `no_credit_end_of_period` departure policy). The
   * backend ignores `effective_date` when this is set.
   */
  defer_to_period_end?: boolean;
}

export interface RemoveEnrollmentRequest {
  effective_date: string;
  reason: string;
}

/**
 * X2: `offered` = a seat is being held for this family until
 * `offer_expires_at`; `expired` = they did not answer in time.
 */
export type WaitlistStatus = "waiting" | "offered" | "expired" | "skipped" | "promoted" | "removed";

export interface AdminWaitlistEntry {
  waitlist_id: string;
  session_id: string;
  student_id: string;
  parent_id: string;
  /** #860: the parent's display name, so the row never prints `parent_id`. */
  parent_name?: string | null;
  full_name: string;
  status: WaitlistStatus;
  /** 0 for an `offered` row: it has left the queue and is holding a seat. */
  position: number;
  added_at: string;
  /** Set while `status === "offered"`: when the held seat moves on. */
  offer_expires_at?: string | null;
  /**
   * X2: false = the class was full of holds, so no seat is held for this
   * offer; a held family's seat is reclaimed only if this family confirms.
   */
  offer_holds_seat?: boolean;
}

export interface AdminWaitlistList {
  waitlist: AdminWaitlistEntry[];
}

export interface AdminGlobalWaitlistSession {
  session_id: string;
  title: string;
  location: string;
  start_at: string;
  capacity: number;
  enrolled_count: number;
  waitlist_count: number;
  /** X2: seats held for families that have not answered yet. */
  offered_count?: number;
  entries: AdminWaitlistEntry[];
}

export interface AdminGlobalWaitlistList {
  total_waitlisted: number;
  total_offered?: number;
  sessions: AdminGlobalWaitlistSession[];
}

export interface PromoteWaitlistResponse {
  promoted_waitlist_id: string;
}

export type PaymentStatus =
  | "succeeded"
  | "paid"
  | "pending"
  | "refunded"
  | "partially_refunded"
  | "failed"
  | "expired"
  | "waived"
  | "voided";

export type AdminPaymentStatus = PaymentStatus | "partially_paid";

export interface AdminPaymentView {
  payment_id: string;
  invoice_id?: string | null;
  parent_id: string;
  parent_name?: string | null;
  student_id: string | null;
  student_name: string | null;
  enrollment_id: string | null;
  session_id: string | null;
  period: string | null;
  amount_cents: number;
  discount_cents: number;
  final_amount_cents: number | null;
  amount_received_cents: number;
  paid_amount_cents: number;
  balance_due_cents: number | null;
  overpayment_credit_cents: number;
  currency: string;
  status: AdminPaymentStatus;
  refunded_cents: number;
  invoice_number: string | null;
  payment_method: string | null;
  stripe_linked: boolean;
  stripe_customer_id?: string | null;
  stripe_checkout_session_id?: string | null;
  stripe_subscription_id?: string | null;
  stripe_invoice_id?: string | null;
  stripe_payment_intent_id?: string | null;
  reconciliation_status?: string | null;
  /** Soft-void trail (#619); present only on rows the "show voided" filter reveals. */
  void_reason?: string | null;
  voided_at?: string | null;
  voided_by?: string | null;
  /** Stripe dispute (chargeback) on this payment (#980); absent when never disputed. */
  dispute_id?: string | null;
  dispute_status?: string | null;
  dispute_reason?: string | null;
  dispute_amount_cents?: number | null;
  dispute_outcome?: string | null;
  disputed_at?: string | null;
  created_at: string;
  paid_at?: string | null;
}

export interface AdminPaymentList {
  payments: AdminPaymentView[];
  total?: number | null;
  limit?: number | null;
  offset?: number | null;
}

export interface AdminPaymentListFilters {
  date_from?: string;
  date_to?: string;
  status?: string;
  method?: string;
  q?: string;
  limit?: number;
  offset?: number;
  /** Voided payments are hidden unless this is true (#619). */
  include_voided?: boolean;
}

export interface AdminPaymentFeedItem {
  payment_id: string;
  parent_id: string;
  parent_name: string | null;
  amount_cents: number;
  refunded_cents: number;
  currency: string;
  status: string;
  payment_method: string | null;
  paid_at: string;
}

export interface AdminPaymentFeedResponse {
  payments: AdminPaymentFeedItem[];
}

// ---- Payments buckets (GET /admin/payments/collections) -------------------

export type CollectionsBucketKey =
  | "failed_autopay"
  | "past_due"
  | "awaiting"
  | "autopay_scheduled"
  | "paused"
  | "paid";

export type CollectionsAction =
  | "send_reminder"
  | "record_payment"
  | "message"
  | "skip_month"
  | "resume"
  /** A link, not a mutation — Past due and Awaiting payment rows only. */
  | "whatsapp";

export interface AdminCollectionsFamily {
  parent_id: string;
  parent_name: string | null;
  parent_email: string | null;
  /** Invoice the bucket rule fired on: the target for Skip this month / Record payment. */
  action_invoice_id?: string | null;
  students: { student_id: string; name: string; session_title: string | null }[];
  invoices: {
    invoice_id: string;
    invoice_number: string | null;
    student_id?: string | null;
    allocated_payment_cents?: number;
    period: string;
    status: string;
    total_cents: number;
    balance_due_cents: number;
    due_date: string;
    delivery_status: string;
  }[];
  balance_cents: number;
  leftover_balance_cents: number;
  autopay: {
    status: string;
    card_last4: string | null;
    charge_on: string | null;
    notice_sent_at: string | null;
  } | null;
  failure: {
    reason: string | null;
    attempt_count: number;
    max_attempts: number;
    next_retry_on: string | null;
    disabled: boolean;
  } | null;
  pause: {
    enrollment_id: string;
    resume_on: string | null;
    review_on: string | null;
    session_title: string | null;
    student_name: string;
  } | null;
  paid: { amount_cents: number; method: string | null; paid_at: string | null } | null;
  last_reminder_at: string | null;
  /**
   * Pre-filled `wa.me` link carrying the dues reminder text. Present on Past
   * due and Awaiting payment rows whose family has a dialable phone; the
   * `whatsapp` action is only listed when this is non-null.
   */
  whatsapp_url?: string | null;
  actions: CollectionsAction[];
}

export interface AdminCollectionsBucket {
  key: CollectionsBucketKey;
  count: number;
  total_cents: number;
  families: AdminCollectionsFamily[];
}

export interface AdminCollectionsView {
  period: string;
  generated_at: string;
  timezone: string;
  totals: {
    owed_cents: number;
    autopay_scheduled_cents: number;
    autopay_scheduled_count: number;
    needs_action_count: number;
    collected_cents: number;
  };
  buckets: AdminCollectionsBucket[];
}

export interface AdminFamilyLastPaymentRow {
  parent_id: string;
  parent_name: string | null;
  last_paid_at: string;
  amount_cents: number;
  payment_method: string | null;
  status: string;
}

export interface AdminFamilyLastPaymentsResponse {
  rows: AdminFamilyLastPaymentRow[];
}

export interface RefundRequest {
  payment_id: string;
  amount_cents?: number;
  reason: string;
}

export interface RefundResponse {
  payment_id: string;
  stripe_refund_id: string;
  refunded_cents: number;
  total_refunded_cents: number;
}

export interface GenerateMonthlyPaymentsRequest {
  period: string;
}

export interface GenerateMonthlyPaymentsResponse {
  created: number;
  skipped_existing: number;
  skipped_no_charge: number;
  skipped_autopay: number;
  skipped_paused: number;
  repaired_orphan_keys: number;
  repaired_partial_invoices: number;
  failed_repair: number;
  skipped_details: MonthlyGenerationSkippedDetail[];
}

export interface MonthlyGenerationSkippedDetail {
  enrollment_id: string;
  student_id: string;
  student_name: string | null;
  reason_code: string;
  source: string;
  billing_period: string;
  resume_on: string | null;
  review_on: string | null;
  expires_on: string | null;
  needs_review: boolean;
  metadata: Record<string, string>;
}

export interface MarkPaymentPaidRequest {
  payment_method: ManualPaymentMethod;
  amount_received_cents?: number;
  reference_number?: string;
  notes?: string;
  /** ISO date (YYYY-MM-DD) the money was actually received. */
  payment_date?: string;
}

export interface ApplyPaymentDiscountRequest {
  discount_cents: number;
  reason: string;
}

export interface ReconcileStripeBillingRequest {
  parent_id: string;
  enrollment_id: string;
  stripe_customer_id?: string | null;
  stripe_checkout_session_id: string;
  reason: string;
}

export interface ReconcileStripeBillingResponse {
  ok: boolean;
  mismatch_state: string | null;
  payment_id: string | null;
  stripe_customer_id: string | null;
  stripe_checkout_session_id: string | null;
  stripe_subscription_id: string | null;
  stripe_invoice_id: string | null;
  stripe_payment_intent_id: string | null;
  audit_id: string | null;
}

export interface BillingReconciliationMismatch {
  code: string;
  message: string;
  stripe_value?: unknown;
  local_value?: unknown;
}

export interface BillingManualReviewCandidate {
  invoice_id: string;
  parent_id: string;
  student_id: string | null;
  enrollment_id: string | null;
  period: string | null;
  amount_cents: number;
  currency: string;
  status: string;
  reason: string;
}

export interface BillingReconciliationReport {
  result: string;
  stripe_invoice_id: string | null;
  payment_intent_id: string | null;
  stripe_customer_id: string | null;
  local_invoice_id: string | null;
  ledger_payment_id: string | null;
  payment_allocation_id: string | null;
  mismatches: BillingReconciliationMismatch[];
  manual_review_candidates: BillingManualReviewCandidate[];
  checked_at: string;
}

export interface BillingWebhookEvent {
  event_id: string;
  event_type: string;
  status: string;
  object_id: string | null;
  object_type: string | null;
  received_at: string | null;
  last_attempt_at: string | null;
  retry_count: number;
  error_message: string | null;
}

export interface BillingWebhookQueue {
  events: BillingWebhookEvent[];
}

export interface AdminBillingProductView {
  product_id: string;
  name: string;
  default_unit_amount_cents: number;
  line_type: string;
  active: boolean;
  created_at: string;
  updated_at: string;
}

export interface AdminBillingProductList {
  products: AdminBillingProductView[];
}

export interface CreateBillingProductRequest {
  name: string;
  default_unit_amount_cents: number;
  line_type: string;
}

export interface UpdateBillingProductRequest {
  name?: string;
  default_unit_amount_cents?: number;
  line_type?: string;
  active?: boolean;
}

export interface InvoiceLineView {
  line_id?: string | null;
  invoice_id?: string | null;
  line_type?: string | null;
  description: string;
  quantity?: number | null;
  unit_amount_cents?: number | null;
  amount_cents: number;
  source_type?: string | null;
  source_id?: string | null;
}

export interface InvoiceLineMutationResponse extends InvoiceLineView {
  line_id: string;
  invoice_id: string;
  line_type: string;
  quantity: number;
  unit_amount_cents: number;
  invoice_total_cents: number;
  invoice_balance_due_cents: number;
  invoice_status: string;
}

export interface InvoiceAllocationView {
  payment_id: string;
  amount_cents: number;
}

export interface InvoiceCreditUsageView {
  credit_id: string;
  amount_cents: number;
}

export interface AdminInvoiceDetail {
  invoice_id?: string;
  invoice_number: string;
  period: string;
  lines: InvoiceLineView[];
  total_cents?: number;
  subtotal_cents?: number;
  discount_cents?: number;
  balance_due_cents?: number;
  due_amount_cents: number;
  paid_amount_cents: number;
  status: string;
  delivery_status: "not_sent" | "sent" | "delivery_failed" | string;
  sent_at: string | null;
  last_sent_at: string | null;
  // Resend provider message id for the latest successful send; used to
  // deep-link to the Resend delivery record from the invoice panel.
  email_provider_message_id?: string | null;
  allocations: InvoiceAllocationView[];
  credit_usage: InvoiceCreditUsageView[];
  invoice_pdf_artifact_id: string | null;
  receipt_artifact_id: string | null;
}

export interface AdminLedgerInvoiceView {
  invoice_id: string;
  academy_id: string;
  parent_id: string;
  student_id: string | null;
  enrollment_id: string | null;
  period: string;
  status: "draft" | "open" | "partially_paid" | "paid" | "void" | string;
  subtotal_cents: number;
  discount_cents: number;
  total_cents: number;
  balance_due_cents: number;
  currency: string;
  due_date: string;
  pdf_artifact_id: string | null;
  delivery_status: "not_sent" | "sent" | "delivery_failed" | string;
  sent_at: string | null;
  last_sent_at: string | null;
  finalized_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface CreateStudentInvoiceRequest {
  parent_id: string;
  period: string;
  due_date: string;
  enrollment_id?: string | null;
  /** One id per dialog submit: a retry lands on the first draft (#727). */
  request_id?: string;
}

export interface BillEnrollmentPeriodRequest {
  period: string;
  due_date: string;
}

export interface AddInvoiceLineRequest {
  product_id?: string | null;
  description: string;
  line_type: string;
  quantity?: number;
  unit_amount_cents: number;
}

export interface ApplyInvoiceAdjustmentRequest {
  description: string;
  amount_cents: number;
  reason: string;
}

export interface SendInvoiceResponse {
  invoice_id: string;
  delivery_status: "not_sent" | "sent" | "delivery_failed" | string;
  sent_at: string | null;
  last_sent_at: string | null;
  checkout_url: string | null;
  /**
   * Set when the pay link was attempted and FAILED, in which case no parent
   * email was sent. Absent/null means either the link was minted, or the
   * academy simply has no online payments set up (a normal email still went
   * out). See backend issue #426.
   */
  checkout_failure_code?:
    | "checkout_creation_failed"
    | "connected_account_not_ready"
    | "connected_accounts_not_configured"
    | string
    | null;
}

export interface ChargeAutopayResponse {
  invoice_id: string;
  success: boolean;
  status: string;
  balance_due_cents: number;
  requires_action: boolean;
  decline_code: string | null;
}

export interface RecordManualPaymentRequest {
  amount_cents: number;
  payment_method?: string;
  reference_number?: string | null;
  notes?: string;
}

export interface RecordManualPaymentResponse {
  invoice_id: string;
  payment_id: string;
  invoice_status: string;
  balance_due_cents: number;
  /** Part of the payment that settled the family's other open invoices. */
  previous_balance_applied_cents?: number;
  overpayment_credit_cents?: number;
}

export interface InvoiceRefundRequest {
  amount_cents?: number;
  reason: string;
}

export interface InvoiceRefundResponse {
  invoice_id: string;
  payment_id: string;
  stripe_refund_id: string;
  refunded_cents: number;
  total_refunded_cents: number;
}

export interface VoidInvoiceResponse {
  ok: boolean;
}

export interface VoidInvoiceRequest {
  reason: string;
}

export interface GenerateInvoiceArtifactResponse {
  artifact_id: string;
  artifact_type: "invoice_pdf" | "receipt";
  status: "generated";
}

export interface AdminEnrollmentQuote {
  snapshot_id: string;
  quote_expires_at?: string | null;
  amount_due_cents: number;
  monthly_price_cents: number;
  billing_period: string;
  total_eligible_classes_this_month: number;
  billable_remaining_classes_this_month: number;
  formula: string;
  included_occurrence_ids: string[];
  excluded_occurrences: Record<string, string>;
  policy_version: string;
  settings_version: string;
  schedule_signature: string | null;
}

export interface WithdrawalCreditPreviewResponse {
  credit_amount_cents: number;
  display_amount: string;
  total_classes: number;
  unused_classes: number;
  formula: string;
  message: string;
  no_credit_reason?: string | null;
}

export type CoachPayBillingUnit = "per_session" | "per_hour" | "percent_of_revenue";
export type CoachRateTimelineIssueType =
  | "gap"
  | "overlap"
  | "duplicate_effective_from"
  | "duplicate_active_rows"
  | "multiple_open_ended_rows"
  | "invalid_window"
  | "malformed_history";

export interface AdminCoachPayRateView {
  rate_id: string;
  coach_id: string;
  billing_unit: CoachPayBillingUnit;
  amount_cents: number;
  percent: number | null;
  currency: string;
  effective_from: string;
  effective_until: string | null;
  status: "active" | "superseded";
}

export interface AdminCoachPayRateTimelineIssue {
  issue_type: CoachRateTimelineIssueType;
  message: string;
  rate_ids: string[];
  starts_at: string | null;
  ends_at: string | null;
}

export interface AdminCoachPayRateTimelineDiagnostics {
  coach_id: string;
  has_blocking_issues: boolean;
  issues: AdminCoachPayRateTimelineIssue[];
}

export interface AdminCoachPayRateList {
  rates: AdminCoachPayRateView[];
  diagnostics?: AdminCoachPayRateTimelineDiagnostics;
}

export interface SetCoachPayRateRequest {
  billing_unit: CoachPayBillingUnit;
  amount_cents?: number;
  percent?: number | null;
  currency?: string;
  effective_from?: string | null;
}

export interface RepairCoachPayRateWindowRequest {
  billing_unit: CoachPayBillingUnit;
  amount_cents?: number;
  percent?: number | null;
  currency?: string;
  effective_from: string;
  effective_until: string;
  reason: string;
}

export interface AdminExpenseView {
  expense_id: string;
  category: string;
  amount_cents: number;
  note: string;
  incurred_on: string;
}

export interface AdminExpenseList {
  expenses: AdminExpenseView[];
}

export interface CreateExpenseRequest {
  category: "rent" | "equipment" | "salary" | "marketing" | "other";
  amount_cents: number;
  note?: string;
  incurred_on?: string;
}

export interface EditExpenseRequest {
  category?: CreateExpenseRequest["category"];
  amount_cents?: number;
  note?: string;
  incurred_on?: string;
  reason?: string;
}

export interface AdminRevenueResponse {
  by_month: Record<string, number>; // "YYYY-MM": cents
}

export interface AdminReportsAttendanceSummary {
  present_count: number;
  recorded_count: number;
  attendance_rate: number | null;
  empty: boolean;
}

export interface AdminReportsSessionsSummary {
  scheduled_count: number;
  completed_count: number;
  cancelled_count: number;
  /** Active enrollments; paying_seats leaves out the not-billed ones. */
  enrolled_seats: number;
  paying_seats: number;
  capacity: number;
  capacity_utilization: number | null;
  waitlist_count: number;
  empty: boolean;
}

export interface AdminReportsExpenseCategory {
  category: string;
  amount_cents: number;
  count: number;
}

export interface AdminReportsExpensesSummary {
  total_cents: number;
  by_category: AdminReportsExpenseCategory[];
}

export interface AdminReportsAgingFamily {
  family_id: string;
  family_name: string | null;
  amount_cents: number;
}

export interface AdminReportsCollectionsAgingBucket {
  label: string;
  amount_cents: number;
  family_count: number;
  families: AdminReportsAgingFamily[];
}

export interface AdminReportsCollectionsRisk {
  overdue_family_count: number;
  overdue_cents: number;
  failed_payment_count: number;
  partial_payment_count: number;
  aging_buckets: AdminReportsCollectionsAgingBucket[];
}

export interface AdminReportsProfitAndLoss {
  revenue_cents: number;
  coach_payroll_cents: number | null;
  rent_cents: number;
  misc_expenses_cents: number;
  net_profit_cents: number | null;
  profit_margin: number | null;
}

export interface AdminReportsPayrollSummary {
  estimated_cents: number | null;
  approved_cents: number | null;
  paid_cents: number | null;
  unpaid_cents: number | null;
  blocked_by: string | null;
}

export interface AdminReportsDashboardResponse {
  period: string;
  cash_collected_cents: number;
  billed_cents: number;
  collection_rate: number | null;
  outstanding_dues_cents: number;
  attendance: AdminReportsAttendanceSummary;
  sessions: AdminReportsSessionsSummary;
  expenses: AdminReportsExpensesSummary;
  collections_risk: AdminReportsCollectionsRisk;
  profit_and_loss: AdminReportsProfitAndLoss;
  payroll: AdminReportsPayrollSummary;
  empty_states: string[];
}

export interface AdminSessionEconomicsSummary {
  expected_revenue_cents: number;
  paid_cents: number;
  unpaid_cents: number;
  coach_payroll_cents: number;
  rent_cents: number;
  other_expenses_cents: number;
  /** "needs_payroll" until the month's coach payroll is final; profit is null then. */
  payroll_status: "complete" | "needs_payroll";
  payroll_blocked_by: string | null;
  expected_profit_cents: number | null;
  profit_margin: number | null;
}

export interface AdminSessionEconomicsRow {
  session_id: string;
  title: string;
  coach_name: string | null;
  active_enrollment_count: number;
  not_billed_enrollment_count?: number;
  paid_student_count: number;
  unpaid_student_count: number;
  monthly_fee_cents: number;
  payable_occurrence_count: number;
  expected_revenue_per_occurrence_cents: number;
  expected_revenue_cents: number;
  paid_cents: number;
  unpaid_cents: number;
  coach_payroll_cents: number;
  rent_cents: number;
  other_expenses_cents: number;
  payroll_status: "complete" | "needs_payroll";
  expected_profit_cents: number | null;
  profit_margin: number | null;
}

export interface AdminSessionEconomicsResponse {
  period: string;
  summary: AdminSessionEconomicsSummary;
  sessions: AdminSessionEconomicsRow[];
  empty_states: string[];
}

export interface AdminMessageView {
  message_id: string;
  kind: "dm" | "announcement" | string;
  sender_id: string;
  recipient_id: string | null; // null for broadcast
  body: string;
  created_at?: string;
  sent_at: string;
  is_broadcast: boolean;
  scope_type?: string | null;
  scope_label?: string | null;
  /** S67: the class date a coach's cover request (`scope_type: "cover_request"`) is about. */
  scope_id?: string | null;
  recipient_count?: number | null;
  delivery_status?: string | null;
  /**
   * #864: the family on the other side of a DM, from the reading admin's
   * point of view. `recipient_id` is the admin themselves on everything a
   * family sends in, so it is the wrong key to group a thread by.
   */
  counterparty_id?: string | null;
  /** #864: false only for an incoming DM this admin has not opened yet. */
  is_read?: boolean;
  /** D-18: the staff member who wrote a reply in a family's academy thread. */
  author_display_name?: string | null;
}

export interface AdminMessageList {
  messages: AdminMessageView[];
}

export type AdminWaiverStatus = "signed" | "pending" | "expiring" | "outdated";

export interface AdminWaiverSummary {
  signed_current: number;
  pending_signature: number;
  expiring_30d: number;
  outdated_version: number;
  active_students?: number;
  adoption_rate?: number | null;
}

export interface AdminCurrentWaiverView {
  waiver_id: string;
  title: string;
  version: string;
  description?: string | null;
  effective_at?: string | null;
  last_edited_at?: string | null;
  signed_count?: number | null;
  total_count?: number | null;
  adoption_rate?: number | null;
}

export interface AdminWaiverStudentRow {
  waiver_id: string;
  signature_id?: string | null;
  student_id: string;
  student_name: string;
  parent_id: string;
  parent_name: string | null;
  parent_email: string | null;
  status: AdminWaiverStatus;
  template_id?: string | null;
  version: string | null;
  signed_at: string | null;
  method: string | null;
  expires_at: string | null;
  artifact_status?: string | null;
  share_status?: string | null;
}

/** One live waiver with its own counts, over only the students it applies to. */
export interface AdminWaiverLineage {
  lineage_key: string;
  waiver: AdminCurrentWaiverView;
  required?: boolean;
  scope?: AdminWaiverScope;
  program_ids?: string[];
  summary: AdminWaiverSummary;
  waivers: AdminWaiverStudentRow[];
}

export interface AdminWaiverList {
  /** The primary waiver's summary; `lineages` carries every live waiver. */
  summary: AdminWaiverSummary;
  current_waiver?: AdminCurrentWaiverView | null;
  waivers: AdminWaiverStudentRow[];
  lineages?: AdminWaiverLineage[];
}

export type AdminWaiverTemplateStatus = "draft" | "active" | "superseded" | "retired";

export interface AdminWaiverTemplateManagementView {
  waiver_template_id: string;
  title: string;
  body: string;
  status: AdminWaiverTemplateStatus;
  version: string | null;
  content_hash: string | null;
  effective_at: string | null;
  published_at: string | null;
  assigned_to_registration: boolean;
  assigned_at: string | null;
  updated_at: string;
  /** One key per waiver, shared by all its versions. */
  lineage_key?: string | null;
  /** Who must sign it: not required, all families, or the listed programs. */
  required?: boolean;
  scope?: AdminWaiverScope;
  program_ids?: string[];
  renew_every_months?: number | null;
  valid_until?: string | null;
}

export type AdminWaiverScope = "all" | "programs";

export interface AdminWaiverProgram {
  program_id: string;
  name: string;
  /** Archived but still assigned to a live waiver: listed so it can be removed. */
  archived?: boolean;
}

export interface AdminWaiverTemplateManagementList {
  templates: AdminWaiverTemplateManagementView[];
  /** The academy's programs, for the Assign control and the "Required for" label. */
  programs?: AdminWaiverProgram[];
}

export interface AdminWaiverTemplateCreateRequest {
  title: string;
  body: string;
  /** Draft a new version of this waiver instead of a new waiver. */
  based_on_waiver_template_id?: string | null;
}

export interface AdminWaiverAssignRequest {
  required: boolean;
  scope: AdminWaiverScope;
  program_ids: string[];
  /** A signature must be renewed this many months after signing (1-60). */
  renew_every_months?: number | null;
  /** Every signature lapses after this date (YYYY-MM-DD). Not with renew_every_months. */
  valid_until?: string | null;
}

export type AdminStudentWaiverState = "signed" | "older_version" | "expired" | "unsigned";

export interface AdminStudentWaiverRow {
  waiver_template_id: string;
  lineage_key: string;
  title: string;
  version: string | null;
  status: AdminStudentWaiverState;
  signed_version: string | null;
  signed_at: string | null;
  signature_id: string | null;
}

export interface AdminStudentWaiverStatus {
  student_id: string;
  waivers: AdminStudentWaiverRow[];
}

export interface AdminWaiverTemplateDetail {
  waiver_id: string;
  title: string;
  version: string;
  status: AdminWaiverTemplateStatus;
  body: string | null;
  content_hash: string | null;
  effective_at: string | null;
  assigned_to_registration: boolean;
  assigned_at: string | null;
  artifact_status: string;
  share_status: string;
  gap_note: string;
}

export interface AdminWaiverSignatureDetail {
  signature_id: string;
  student_name: string;
  parent_name: string | null;
  parent_email: string | null;
  signed_at: string;
  signer_name: string | null;
  signer_email: string | null;
  waiver_title: string | null;
  waiver_version: string | null;
  template_reference: string | null;
  content_hash: string | null;
  artifact_reference: string | null;
  share_link_reference: string | null;
  artifact_status: string;
  share_status: string;
  gap_note: string;
}

export interface AdminUnsignedWaiver {
  waiver_template_id: string;
  title: string;
  version: string | null;
}

export interface AdminRegistrationRow {
  application_id: string;
  status: string;
  parent_email: string;
  parent_name: string | null;
  student_name: string | null;
  selected_session_id: string | null;
  /** Issue #891: the class this family asked for, on the list row itself. */
  session_title: string | null;
  waiver_required: boolean;
  waiver_satisfied: boolean;
  /** Required waivers not yet signed: a warning for staff, never a block. */
  unsigned_waivers?: AdminUnsignedWaiver[];
  zero_quote_period: string | null;
  /** Issue #776: when the waitlist/decline email actually reached the family. */
  family_notified_at: string | null;
  updated_at: string;
}

export interface AdminRegistrationList {
  registrations: AdminRegistrationRow[];
}

export interface AdminRegistrationDetail extends AdminRegistrationRow {
  parent_user_id: string;
  child_first_name: string;
  child_last_name: string;
  child_skill_level: string;
  payment_id: string | null;
  student_id: string | null;
  enrollment_id: string | null;
  waitlist_id: string | null;
  session_title: string | null;
  session_capacity: number | null;
  waiver_template_id: string | null;
  waiver_title: string | null;
  waiver_version: string | null;
}

export type AdminAttentionSeverity = "high" | "medium" | "low";
export type AdminAttentionKind =
  | "pending_registrations"
  | "overdue_dues"
  | "autopay_failure"
  | "dunning_exhaustion"
  | "autopay_stuck"
  | "bank_return_review"
  | "pause_requests"
  | "scheduled_resume_blocked"
  | "scheduled_action_failed"
  | "billing_deferrals"
  | "waivers"
  | "session_pressure"
  | "missing_attendance"
  | "unpriced_classes";

export interface AdminAttentionItem {
  attention_id: string;
  kind: AdminAttentionKind;
  title: string;
  detail: string;
  severity: AdminAttentionSeverity;
  href: string;
  count: number;
}

export interface AdminAttentionList {
  items: AdminAttentionItem[];
  /** Sources that failed to load: unknown, not "nothing waiting" (L2 A0-5). */
  unavailable?: { source: string; label: string }[];
}

export interface BroadcastRequest {
  body: string;
  scope_type?: string;
  scope_label?: string | null;
}

export interface DmRequest {
  recipient_id: string;
  body: string;
}

/**
 * Roles an academy admin surface can grant. `owner` is the money-governance
 * scope; `billing` and `front_desk` are the staff money tiers (#553). Granting
 * or revoking `admin`/`owner`/`billing`/`front_desk` is itself owner-only (the
 * BFF 403s anyone else), so the pages offer those options only to owners.
 */
export type AdminUserRole =
  | "admin"
  | "coach"
  | "assistant_coach"
  | "parent"
  | "owner"
  | "billing"
  | "front_desk";

export interface AdminUserView {
  user_id: string;
  email: string;
  display_name: string;
  /** Primary role (`roles[0]`). Use `roles` to know every role the user holds. */
  role: AdminUserRole;
  status: string;
  phone?: string | null;
  /** Every role held, primary first. Optional until every caller's fixture carries it. */
  roles?: AdminUserRole[];
}

export interface AdminUserDetail extends AdminUserView {
  roles: AdminUserRole[];
  linked_student_count: number;
  session_count: number;
  login_invite_sent_at?: string | null;
}

/**
 * Outcome of the automatic login invite that follows an email edit (#436).
 * Changing the email clears Firebase's `email_verified`, which blocks
 * password login until the user completes a fresh set-password link.
 */
export interface LoginInviteOutcome {
  status: "not_needed" | "sent" | "failed";
  sent_at?: string | null;
  error?: string | null;
}

export interface AdminUserUpdated extends AdminUserDetail {
  login_invite?: LoginInviteOutcome | null;
}

export interface AdminUserList {
  users: AdminUserView[];
}

export interface AdminStudentView {
  student_id: string;
  full_name: string;
  parent_id: string;
  parent_name: string | null;
  parent_email: string | null;
  /** Issue #773: the derived person lifecycle; replaces the dead `status`. */
  lifecycle: PersonLifecycle;
  /** Resume / return / end / last-seen date for that state, as an ISO date. */
  lifecycle_as_of?: string | null;
  /** Active enrollment documents; can exceed active_session_total. */
  active_session_count: number;
  /**
   * Distinct active sessions, and their names capped server-side (issue #104).
   * The total always agrees with the names, so the count beyond what is listed
   * is `active_session_total - active_session_names.length`. Older responses
   * omit both, so treat them as possibly undefined.
   */
  active_session_total?: number;
  active_session_names?: string[];
  last_seen_at: string | null;
  attendance_rate: number | null;
  dues_status: "current" | "due" | "overdue";
}

export interface AdminStudentList {
  students: AdminStudentView[];
  next_cursor: string | null;
  /**
   * Issue #773: one count per lifecycle across the WHOLE directory. The
   * summary tiles used to count the loaded page, so "Paused" read 0 for an
   * academy with paused students.
   */
  lifecycle_counts?: Record<string, number>;
}

export interface ChangeAdminStudentParentRequest {
  parent_id: string;
  reason: string;
}

export interface AdminStudentParentSummaryView {
  parent_id: string;
  display_name: string;
  email: string;
  phone: string | null;
}

export interface AdminStudentParentChangeView {
  student_id: string;
  parent: AdminStudentParentSummaryView;
  previous_parent_id: string | null;
  warnings: string[];
  /** Rows deliberately left with the previous parent (settled history). */
  impact_counts: Record<string, number>;
  /** What the change moved to the new parent: issue #785. */
  rehomed_counts: Record<string, number>;
}

export interface ListAdminStudentsParams {
  search?: string;
  /** Issue #773: derived lifecycles to keep; empty means every state. */
  lifecycle?: PersonLifecycle[];
  limit?: number;
  cursor?: string;
}

type QueryFunctionContextArg = {
  queryKey: readonly unknown[];
  signal?: AbortSignal;
};

export interface AdminPauseRequestView {
  pause_request_id: string;
  parent_id: string;
  parent_name: string | null;
  parent_email: string | null;
  enrollment_id: string;
  student_id: string | null;
  student_name: string | null;
  session_id: string | null;
  session_title: string | null;
  session_location: string | null;
  session_start_at: string | null;
  session_end_at: string | null;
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

export interface AdminPauseRequestList {
  requests: AdminPauseRequestView[];
}

export type AdminAuditActorType = "admin" | "owner" | "coach" | "parent" | "system";

export interface AdminAuditLogView {
  audit_id: string;
  actor_id: string | null;
  actor_type: AdminAuditActorType | null;
  actor_role: string | null;
  actor_name: string | null;
  action: string;
  /** S39: plain words for `action`; null on rows from an older backend. */
  action_label?: string | null;
  /** Which trail the row came from (audit_logs, billing_audit_log, ...). */
  source?: string | null;
  entity_type: string | null;
  entity_id: string | null;
  created_at: string;
}

export interface AdminAuditLogList {
  logs: AdminAuditLogView[];
  /** Pass back as `cursor` for the next, older page; null at the end. */
  next_cursor?: string | null;
}

export interface SendDuesRemindersResponse {
  sent: number;
  blocked: boolean;
  reason: string | null;
  selected_parent_ids: string[];
  generated_invoice_artifacts: number;
}

export interface AdminAcademyView {
  academy_id: string;
  display_name: string;
  /**
   * IANA zone, or null when the academy has never had one chosen.
   *
   * Nullable on purpose: the API used to coerce a missing value to "UTC",
   * which is indistinguishable from an academy that deliberately runs on UTC.
   * Callers must render the unset case as unset (and resolve a real zone) —
   * never silently format schedule times as UTC.
   */
  timezone: string | null;
  contact_email: string | null;
  contact_phone: string | null;
  hours_text: string | null;
  address: string | null;
  logo_url: string | null;
  brand_color: string | null;
  currency: string;
  /** Display name on outbound email; the From address stays the platform's. */
  email_sender_name?: string | null;
  /** Where replies to academy email go. Null = unchanged per-email default. */
  email_reply_to?: string | null;
  /** Read-only. The reply-to a send uses: explicit reply-to, else support email. */
  effective_reply_to?: string | null;
  effective_reply_to_source?: "reply_to" | "support_email" | null;
  /**
   * Settings overhaul Phase 4 PR 13. Support email for parents: the default
   * reply-to (when no reply-to is set) and the public page footer contact.
   * Null = not set.
   */
  support_email?: string | null;
  /** https links shown in the public page footer. Null = not set. */
  terms_url?: string | null;
  refund_policy_url?: string | null;
  /**
   * The SAME stored value as the Public page setting
   * (`public_page.privacy_notice_url`); Academy profile edits it here.
   */
  privacy_notice_url?: string | null;
  /**
   * Invoice-number prefix ("BLNO" -> BLNO-2026-09-0042). Read-only for the
   * academy: CourtMastr sets it per academy and it locks after the first
   * numbered invoice. Null = not set yet (no invoice numbers are issued).
   */
  invoice_prefix?: string | null;
  /**
   * Read-only calling code for bare national phone numbers in WhatsApp links,
   * derived from the academy's country ("1" when unset, every academy today).
   */
  phone_country_code?: string;
  /**
   * Read-only: set per academy by the platform at bootstrap. Absent on an
   * academy created before this field defaults to "badminton".
   */
  sport?: string;
  /**
   * Class defaults (Settings overhaul Phase 3 PR 9). Admin-editable and
   * filled at read time: an academy that never set these reads 10 / 45 /
   * null, exactly what the create-class form already defaulted to.
   */
  default_class_size: number;
  default_class_length_minutes: number;
  default_venue_address: string | null;
  default_parking_note: string | null;
  default_what_to_bring: string | null;
  default_arrival_minutes_before: number | null;
  /** Fallback for a class's welcome-email "Coach contact" line. */
  default_coach_contact_policy: string | null;
}

export type UpdateAdminAcademyRequest = Partial<{
  display_name: string | null;
  timezone: string | null;
  contact_email: string | null;
  contact_phone: string | null;
  hours_text: string | null;
  address: string | null;
  logo_url: string | null;
  brand_color: string | null;
  currency: string | null;
  email_sender_name: string | null;
  email_reply_to: string | null;
  support_email: string | null;
  terms_url: string | null;
  refund_policy_url: string | null;
  privacy_notice_url: string | null;
  default_class_size: number | null;
  default_class_length_minutes: number | null;
  default_venue_address: string | null;
  default_parking_note: string | null;
  default_what_to_bring: string | null;
  default_arrival_minutes_before: number | null;
  default_coach_contact_policy: string | null;
}>;

export interface AdminNotificationsView {
  daily_digest_to_admin: boolean;
  coach_digest_enabled: boolean;
  coach_digest_hour: number;
  parent_digest_enabled: boolean;
  parent_digest_hour: number;
  /** Win-back emails 30/60/90 days after a student leaves. Absent = on. */
  win_back_enabled: boolean;
  /** Trial reminder, no-show follow-up and checkout-recovery emails. Absent = on. */
  trial_nudges_enabled: boolean;
}

export type UpdateAdminNotificationsRequest = Partial<AdminNotificationsView>;

export interface CoachDigestTestSendRequest {
  coach_id?: string | null;
  on_date?: string | null;
}

export interface CoachDigestTestSendResponse {
  status: "sent" | "skipped_empty" | "failed";
  coach_id: string;
  email: string | null;
  detail: string | null;
}

export interface CoachDigestLogEntryView {
  digest_id: string;
  coach_id: string;
  coach_email: string | null;
  digest_date: string;
  status: string;
  kind: string;
  sent_at: string | null;
  failed_reason: string | null;
  created_at: string | null;
}

export interface CoachDigestLogView {
  entries: CoachDigestLogEntryView[];
}

export interface AdminGatewayView {
  stripe_connected: boolean;
  stripe_account_id_masked: string | null;
  manual_methods: string[];
}

// ---------------------------------------------------------------------------
// Directory
// ---------------------------------------------------------------------------

export interface ListAdminUsersOptions {
  /**
   * Drop users who hold no role other than this one. A parent who is also a
   * coach is kept, which a client-side filter on `role` would get wrong.
   */
  excludeRole?: "parent";
  /** Union filter: users holding any of these roles. Sent as repeated `roles=`. */
  roles?: AdminUserRole[];
}

export function listAdminUsers(
  role?: AdminUserRole,
  options: ListAdminUsersOptions = {},
): Promise<AdminUserList> {
  const params = new URLSearchParams();
  if (role) params.set("role", role);
  if (options.excludeRole) params.set("exclude_role", options.excludeRole);
  for (const r of options.roles ?? []) params.append("roles", r);
  const qs = params.toString();
  const q = qs ? `?${qs}` : "";
  return apiFetch<AdminUserList>(`/admin/users${q}`, { method: "GET" });
}

export function getAdminUser(userId: string): Promise<AdminUserDetail> {
  return apiFetch<AdminUserDetail>(`/admin/users/${encodeURIComponent(userId)}`, {
    method: "GET",
  });
}

export function updateAdminUser(
  userId: string,
  payload: Partial<{
    email: string;
    display_name: string;
    phone: string | null;
    status: string;
    reason: string;
  }>,
): Promise<AdminUserUpdated> {
  return apiFetch<AdminUserUpdated>(`/admin/users/${encodeURIComponent(userId)}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function listAdminSessionsByCoach(coachId: string): Promise<AdminSessionList> {
  return apiFetch<AdminSessionList>(
    `/admin/sessions?window=upcoming&coach_id=${encodeURIComponent(coachId)}`,
    { method: "GET" },
  );
}

function isQueryFunctionContext(params: ListAdminStudentsParams | QueryFunctionContextArg): params is QueryFunctionContextArg {
  return "queryKey" in params;
}

export function listAdminStudents(
  params: ListAdminStudentsParams | QueryFunctionContextArg = {},
): Promise<AdminStudentList> {
  const options = isQueryFunctionContext(params) ? {} : params;
  const q = new URLSearchParams();
  if (options.search) q.set("search", options.search);
  if (options.lifecycle?.length) q.set("lifecycle", options.lifecycle.join(","));
  if (options.limit) q.set("limit", String(options.limit));
  if (options.cursor) q.set("cursor", options.cursor);
  const suffix = q.toString() ? `?${q.toString()}` : "";
  return apiFetch<AdminStudentList>(`/admin/students${suffix}`, { method: "GET" });
}

export function changeAdminStudentParent(
  studentId: string,
  payload: ChangeAdminStudentParentRequest,
): Promise<AdminStudentParentChangeView> {
  return apiFetch<AdminStudentParentChangeView>(
    `/admin/students/${encodeURIComponent(studentId)}/change-parent`,
    {
      method: "POST",
      body: JSON.stringify(payload),
    },
  );
}

export function addAdminUserRole(
  userId: string,
  role: AdminUserRole,
  reason = "Admin role change",
): Promise<AdminUserDetail> {
  return apiFetch<AdminUserDetail>(
    `/admin/users/${encodeURIComponent(userId)}/roles`,
    { method: "POST", body: JSON.stringify({ role, reason }) },
  );
}

export function removeAdminUserRole(
  userId: string,
  role: AdminUserRole,
  reason = "Admin role change",
): Promise<AdminUserDetail> {
  return apiFetch<AdminUserDetail>(
    `/admin/users/${encodeURIComponent(userId)}/roles/${role}?reason=${encodeURIComponent(reason)}`,
    { method: "DELETE" },
  );
}

export function sendLoginInvite(userId: string): Promise<{ sent_at: string }> {
  return apiFetch<{ sent_at: string }>(
    `/admin/users/${encodeURIComponent(userId)}/login-invite`,
    { method: "POST" },
  );
}

// ---------------------------------------------------------------------------
// Sessions
// ---------------------------------------------------------------------------

export function listAdminSessions(
  date?: string,
  opts?: { window?: "upcoming" | "all" },
): Promise<AdminSessionList> {
  const params = new URLSearchParams();
  if (date) params.set("date", date);
  if (opts?.window) params.set("window", opts.window);
  const q = params.toString() ? `?${params.toString()}` : "";
  return apiFetch<AdminSessionList>(`/admin/sessions${q}`, { method: "GET" });
}

export function getAdminSession(sessionId: string): Promise<AdminSessionView> {
  return apiFetch<AdminSessionView>(`/admin/sessions/${encodeURIComponent(sessionId)}`, {
    method: "GET",
  });
}

export function createAdminSession(payload: CreateSessionRequest): Promise<AdminSessionView> {
  return apiFetch<AdminSessionView>("/admin/sessions", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function updateAdminSession(
  sessionId: string,
  payload: EditSessionRequest
): Promise<AdminSessionView> {
  return apiFetch<AdminSessionView>(`/admin/sessions/${encodeURIComponent(sessionId)}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export interface WelcomeEmailPreview {
  subject: string;
  html: string;
}

/** The real enrollment welcome email for this class, rendered but never sent. */
export function getSessionWelcomeEmailPreview(sessionId: string): Promise<WelcomeEmailPreview> {
  return apiFetch<WelcomeEmailPreview>(
    `/admin/sessions/${encodeURIComponent(sessionId)}/welcome-email-preview`,
    { method: "GET" },
  );
}

export interface SetSessionAssistantsRequest {
  assistant_coach_ids: string[];
  reason?: string | null;
}

/**
 * Replace the session's assistant coaches. The BFF validates every id holds an
 * active `coach` or `assistant_coach` membership (422 otherwise) and re-syncs
 * the list onto the session's future occurrences.
 */
export function setSessionAssistants(
  sessionId: string,
  assistantCoachIds: string[],
  reason?: string | null,
): Promise<AdminSessionView> {
  const payload: SetSessionAssistantsRequest = {
    assistant_coach_ids: assistantCoachIds,
    reason: reason ?? null,
  };
  return apiFetch<AdminSessionView>(
    `/admin/sessions/${encodeURIComponent(sessionId)}/assistants`,
    { method: "PUT", body: JSON.stringify(payload) },
  );
}

export function deleteAdminSession(sessionId: string): Promise<void> {
  return apiFetch<void>(`/admin/sessions/${sessionId}`, { method: "DELETE" });
}

export function listSessionOccurrences(
  sessionId: string
): Promise<AdminSessionOccurrenceList> {
  return apiFetch<AdminSessionOccurrenceList>(
    `/admin/sessions/${encodeURIComponent(sessionId)}/occurrences`,
    { method: "GET" }
  );
}

export function updateSessionOccurrenceCoach(
  occurrenceId: string,
  payload: UpdateSessionOccurrenceCoachRequest
): Promise<AdminSessionOccurrenceView> {
  return apiFetch<AdminSessionOccurrenceView>(
    `/admin/session-occurrences/${encodeURIComponent(occurrenceId)}/coach`,
    {
      method: "PATCH",
      body: JSON.stringify(payload),
    }
  );
}

export function updateSessionOccurrenceReplacement(
  occurrenceId: string,
  payload: UpdateOccurrenceReplacementRequest
): Promise<AdminSessionOccurrenceView> {
  return apiFetch<AdminSessionOccurrenceView>(
    `/admin/session-occurrences/${encodeURIComponent(occurrenceId)}/replacement`,
    {
      method: "PATCH",
      body: JSON.stringify(payload),
    }
  );
}

/** Body of "cancel this date" (#671). */
export interface CancelSessionOccurrenceRequest {
  reason: string;
  /** false records the cancellation without emailing families or the coach. */
  notify?: boolean;
}

export interface CancelSessionOccurrenceResponse {
  occurrence: AdminSessionOccurrenceView;
  affected_enrollment_ids: string[];
  roster_entries_removed: number;
  makeups_reopened: number;
  credits_issued: number;
  /** #1207: the date's credits in total, and skip reason → families. */
  credit_total_cents?: number;
  credit_skips?: Record<string, number>;
  billing_result: string | null;
  notified: boolean;
}

/**
 * Call off ONE class date (#671). The families enrolled that month are
 * credited the date's share automatically; the coach is not paid for it.
 * 409 when the date is already cancelled or has already started.
 */
export function cancelSessionOccurrence(
  occurrenceId: string,
  payload: CancelSessionOccurrenceRequest
): Promise<CancelSessionOccurrenceResponse> {
  return apiFetch<CancelSessionOccurrenceResponse>(
    `/admin/session-occurrences/${encodeURIComponent(occurrenceId)}/cancel`,
    {
      method: "POST",
      body: JSON.stringify(payload),
    }
  );
}

export type CreditMissedClassResponse = components["schemas"]["CreditMissedClassResponse"];

/**
 * #1207: credit a PAST class date found missed only after it passed.
 * `dry_run` previews the families and amounts and writes nothing; the confirm
 * marks the date No class and issues the same credits a call-off would.
 * 409 when the date is cancelled already, in the future, or had attendance.
 */
export function creditMissedClass(
  occurrenceId: string,
  payload: { reason: string; dry_run: boolean }
): Promise<CreditMissedClassResponse> {
  return apiFetch<CreditMissedClassResponse>(
    `/admin/session-occurrences/${encodeURIComponent(occurrenceId)}/credit-missed`,
    { method: "POST", body: JSON.stringify(payload) }
  );
}

export type CloseAcademyDatesRequest = components["schemas"]["CloseAcademyDatesRequest"];
export type CloseAcademyDatesResponse = components["schemas"]["CloseAcademyDatesResponse"];

/**
 * Academy-wide closure (L12): every class from start_date to end_date
 * (academy-local, inclusive) is cancelled with the single-date credit and
 * notice rules, and each family gets ONE email. `dry_run` previews the dates.
 */
export function closeAcademyDates(
  payload: CloseAcademyDatesRequest
): Promise<CloseAcademyDatesResponse> {
  return apiFetch<CloseAcademyDatesResponse>("/admin/closures", {
    method: "POST",
    body: JSON.stringify(payload),
    // A closure cancels date by date on the server; the default 20 s abort
    // would report a failure while the server keeps cancelling.
    timeoutMs: 120_000,
  });
}

export function addSessionReplacement(
  sessionId: string,
  payload: AddSessionReplacementRequest
): Promise<AdminSessionOccurrenceView> {
  return apiFetch<AdminSessionOccurrenceView>(
    `/admin/sessions/${encodeURIComponent(sessionId)}/replacement`,
    {
      method: "PATCH",
      body: JSON.stringify(payload),
    }
  );
}

export function updateOccurrenceCoachAttendance(
  occurrenceId: string,
  payload: UpdateOccurrenceCoachAttendanceRequest
): Promise<AdminCoachAttendanceView> {
  return apiFetch<AdminCoachAttendanceView>(
    `/admin/session-occurrences/${encodeURIComponent(occurrenceId)}/coach-attendance`,
    {
      method: "PATCH",
      body: JSON.stringify(payload),
    }
  );
}

export function listOccurrenceStudentAttendance(
  occurrenceId: string
): Promise<AdminStudentAttendanceList> {
  return apiFetch<AdminStudentAttendanceList>(
    `/admin/session-occurrences/${encodeURIComponent(occurrenceId)}/attendance`,
    { method: "GET" }
  );
}

/**
 * Void one student's mark (#554). Admin-only, allowed at any time, and the
 * reason is mandatory — it is the only explanation the audit trail keeps.
 */
export function voidOccurrenceStudentAttendance(
  occurrenceId: string,
  studentId: string,
  reason: string
): Promise<AdminStudentAttendanceView> {
  return apiFetch<AdminStudentAttendanceView>(
    `/admin/session-occurrences/${encodeURIComponent(occurrenceId)}/attendance/${encodeURIComponent(
      studentId
    )}/void`,
    {
      method: "PATCH",
      body: JSON.stringify({ reason }),
    }
  );
}

/** Admin confirms a parent-reported drop-off (writes the Present mark). */
export function confirmOccurrenceDropoff(
  occurrenceId: string,
  studentId: string
): Promise<StaffDropoffCheckinView> {
  return apiFetch<StaffDropoffCheckinView>(
    `/admin/session-occurrences/${encodeURIComponent(occurrenceId)}/checkins/${encodeURIComponent(
      studentId
    )}/confirm`,
    { method: "POST" }
  );
}

// ---------------------------------------------------------------------------
// Enrollments
// ---------------------------------------------------------------------------

export function listSessionEnrollments(sessionId: string): Promise<AdminEnrollmentList> {
  return apiFetch<AdminEnrollmentList>(`/admin/sessions/${sessionId}/enrollments`, {
    method: "GET",
  });
}

export function createEnrollment(payload: CreateEnrollmentRequest): Promise<RosterAddResult> {
  return apiFetch<RosterAddResult>("/admin/enrollments", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function quoteAdminEnrollment(payload: {
  session_id: string;
  student_id?: string | null;
  start_date?: string | null;
}): Promise<AdminEnrollmentQuote> {
  return apiFetch<AdminEnrollmentQuote>("/admin/enrollments/quote", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function previewWithdrawalCredit(
  enrollmentId: string,
  payload: { withdrawal_date: string }
): Promise<WithdrawalCreditPreviewResponse> {
  return apiFetch<WithdrawalCreditPreviewResponse>(
    `/admin/enrollments/${enrollmentId}/withdrawal-credit/preview`,
    { method: "POST", body: JSON.stringify(payload) }
  );
}

/**
 * The one withdraw path (issue #670): every outcome, including the account
 * credit the owner-only `withdrawal-credit/approve` route used to issue.
 */
export function withdrawEnrollment(
  enrollmentId: string,
  payload: WithdrawEnrollmentRequest
): Promise<void> {
  return apiFetch<void>(`/admin/enrollments/${enrollmentId}/withdraw`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

/**
 * Issue #820: call off a drop scheduled for the end of the period, before the
 * month-end worker performs it. Leaves the enrollment exactly as it was.
 */
export function cancelScheduledDrop(enrollmentId: string): Promise<void> {
  return apiFetch<void>(`/admin/enrollments/${enrollmentId}/cancel-scheduled-drop`, {
    method: "POST",
  });
}

export function deleteEnrollment(
  enrollmentId: string,
  payload: RemoveEnrollmentRequest
): Promise<void> {
  return apiFetch<void>(`/admin/enrollments/${enrollmentId}`, {
    method: "DELETE",
    body: JSON.stringify(payload),
  });
}

export function transferEnrollment(
  enrollmentId: string,
  payload: TransferEnrollmentRequest
): Promise<AdminEnrollmentView> {
  return apiFetch<AdminEnrollmentView>(`/admin/enrollments/${enrollmentId}/transfer`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

/** A0-8 Copy class. Omitted schedule fields keep the source class's. */
export interface CopySessionRequest {
  title: string;
  days_of_week?: string[];
  start_time?: string;
  end_time?: string;
  copy_roster: boolean;
}

export interface CopySessionResponse {
  session: AdminSessionView;
  /** False when an admin (not the owner) copied a priced class. */
  price_copied: boolean;
  roster: { student_id: string; full_name: string; ok: boolean; error_code: string | null; message: string | null }[];
}

export function copySession(sessionId: string, payload: CopySessionRequest): Promise<CopySessionResponse> {
  return apiFetch<CopySessionResponse>(`/admin/sessions/${encodeURIComponent(sessionId)}/copy`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

/** A0-8: one row per requested enrollment; a refused row never blocks the rest. */
export interface BulkTransferEnrollmentsResponse {
  results: { enrollment_id: string; ok: boolean; error_code: string | null; message: string | null }[];
  moved_count: number;
  failed_count: number;
}

export function bulkTransferEnrollments(payload: {
  enrollment_ids: string[];
  target_session_id: string;
  effective_date: string;
  reason?: string;
}): Promise<BulkTransferEnrollmentsResponse> {
  return apiFetch<BulkTransferEnrollmentsResponse>("/admin/enrollments/bulk-transfer", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function resumeEnrollment(enrollmentId: string): Promise<void> {
  return apiFetch<void>(`/admin/enrollments/${enrollmentId}/resume`, { method: "POST" });
}

export function holdEnrollment(
  enrollmentId: string,
  payload: HoldEnrollmentRequest
): Promise<void> {
  return apiFetch<void>(`/admin/enrollments/${enrollmentId}/hold`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function returnFromHold(
  enrollmentId: string,
  payload: ReturnFromHoldRequest
): Promise<void> {
  return apiFetch<void>(`/admin/enrollments/${enrollmentId}/return`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

// ---------------------------------------------------------------------------
// Waitlist
// ---------------------------------------------------------------------------

export function listSessionWaitlist(sessionId: string): Promise<AdminWaitlistList> {
  return apiFetch<AdminWaitlistList>(`/admin/sessions/${sessionId}/waitlist`, { method: "GET" });
}

export function listGlobalWaitlist(): Promise<AdminGlobalWaitlistList> {
  return apiFetch<AdminGlobalWaitlistList>("/admin/waitlist", { method: "GET" });
}

export function promoteWaitlist(sessionId: string): Promise<PromoteWaitlistResponse> {
  return apiFetch<PromoteWaitlistResponse>(`/admin/sessions/${sessionId}/waitlist/promote`, {
    method: "POST",
  });
}

export function skipWaitlistEntry(waitlistId: string): Promise<void> {
  return apiFetch<void>(`/admin/waitlist/${waitlistId}/skip`, { method: "POST" });
}

export function deleteWaitlistEntry(waitlistId: string): Promise<void> {
  return apiFetch<void>(`/admin/waitlist/${waitlistId}`, { method: "DELETE" });
}

// ---------------------------------------------------------------------------
// Seats held until the family pays the first month (pay-first)
// ---------------------------------------------------------------------------

export type PendingSeatView = components["schemas"]["PendingSeatView"];
export type PendingSeatList = components["schemas"]["PendingSeatList"];

export function listPendingSeats(sessionId: string): Promise<PendingSeatList> {
  return apiFetch<PendingSeatList>(`/admin/sessions/${sessionId}/pending-seats`, { method: "GET" });
}

export function cancelPendingSeat(holdId: string): Promise<PendingSeatList> {
  return apiFetch<PendingSeatList>(`/admin/pending-seats/${holdId}/cancel`, { method: "POST" });
}

// ---------------------------------------------------------------------------
// Payments
// ---------------------------------------------------------------------------

export function listAdminPayments(filters?: AdminPaymentListFilters): Promise<AdminPaymentList> {
  const params = new URLSearchParams();
  if (filters) {
    for (const [key, value] of Object.entries(filters)) {
      if (value !== undefined && value !== null && `${value}` !== "") {
        params.set(key, `${value}`);
      }
    }
  }
  const query = params.toString();
  return apiFetch<AdminPaymentList>(`/admin/payments${query ? `?${query}` : ""}`, {
    method: "GET",
  });
}

export function getAdminPaymentFeed(limit = 20): Promise<AdminPaymentFeedResponse> {
  return apiFetch<AdminPaymentFeedResponse>(`/admin/payments/feed?limit=${limit}`, {
    method: "GET",
  });
}

/**
 * Six-bucket collections view for the Payments page and dashboard tiles.
 * `period` is YYYY-MM; omitted → the backend picks the current billing month.
 */
export function getAdminCollections(period?: string): Promise<AdminCollectionsView> {
  const query = period ? `?period=${encodeURIComponent(period)}` : "";
  return apiFetch<AdminCollectionsView>(`/admin/payments/collections${query}`, {
    method: "GET",
  });
}

/** Academy-wide family counts past due in ANY billing month (L2 B2). */
export interface AdminOverdueFamiliesView {
  past_due_count: number;
  needs_action_count: number;
}

export function getAdminOverdueFamilies(): Promise<AdminOverdueFamiliesView> {
  return apiFetch<AdminOverdueFamiliesView>("/admin/payments/overdue-families", {
    method: "GET",
  });
}

export function getAdminLastPaymentByFamily(): Promise<AdminFamilyLastPaymentsResponse> {
  return apiFetch<AdminFamilyLastPaymentsResponse>("/admin/payments/last-by-family", {
    method: "GET",
  });
}

// #930: refunds are deduped per REQUEST, not per amount + reason. Callers mint
// one key per refund attempt (mintPaymentIdempotencyKey) and reuse it on retry;
// a new key is a new refund. The per-call fallback only covers direct callers.
export function refundPayment(
  payload: RefundRequest,
  options?: { idempotencyKey?: string },
): Promise<RefundResponse> {
  return apiFetch<RefundResponse>("/admin/payments/refund", {
    method: "POST",
    body: JSON.stringify(payload),
    headers: { "Idempotency-Key": options?.idempotencyKey ?? mintPaymentIdempotencyKey() },
  });
}

export function generateMonthlyPayments(
  payload: GenerateMonthlyPaymentsRequest
): Promise<GenerateMonthlyPaymentsResponse> {
  return apiFetch<GenerateMonthlyPaymentsResponse>("/admin/payments/generate-monthly", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function markPaymentPaid(paymentId: string, payload: MarkPaymentPaidRequest): Promise<void> {
  return apiFetch<void>(`/admin/payments/${paymentId}/mark-paid`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function applyPaymentDiscount(
  paymentId: string,
  payload: ApplyPaymentDiscountRequest
): Promise<void> {
  return apiFetch<void>(`/admin/payments/${paymentId}/discount`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function undoPaymentPaid(paymentId: string): Promise<void> {
  return apiFetch<void>(`/admin/payments/${paymentId}/undo-paid`, { method: "POST" });
}

/**
 * Soft-void a test/erroneous payment (#619). Owner-only. Nothing is deleted:
 * the row keeps its amount and drops out of the list and every money report,
 * and the invoice it had settled reopens.
 */
export function voidPayment(paymentId: string, reason: string): Promise<void> {
  return apiFetch<void>(`/admin/payments/${paymentId}/void`, {
    method: "POST",
    body: JSON.stringify({ reason }),
  });
}

export function reconcileStripeBilling(
  payload: ReconcileStripeBillingRequest,
): Promise<ReconcileStripeBillingResponse> {
  return apiFetch<ReconcileStripeBillingResponse>("/admin/billing/reconcile", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

/** True only for the house academy, whose charges settle on the platform account. */
export interface PlatformChargeFallbackView {
  allow_platform_charge_fallback: boolean;
}

export interface InvoiceScheduleView {
  billing_day: number;
  invoice_due_days: number;
}

export function getInvoiceSchedule(): Promise<InvoiceScheduleView> {
  return apiFetch<InvoiceScheduleView>("/admin/billing/settings/invoice-schedule", {
    method: "GET",
  });
}

/**
 * Settings -> Billing rules. One read and one owner-only write covering
 * numbers that live in three stores (spec 2026-09-07-billing-rules-design).
 * Row shapes are re-exported from `lib/billing-rules-form` so the panel and
 * its view model agree on one type.
 */
export function getBillingRules(): Promise<BillingRulesView> {
  return apiFetch<BillingRulesView>("/admin/billing/rules", { method: "GET" });
}

export function updateBillingRules(
  payload: UpdateBillingRulesRequest,
): Promise<BillingRulesView> {
  return apiFetch<BillingRulesView>("/admin/billing/rules", {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

/** Settings -> Billing rules -> Family offers (L9 C1). The PUT is owner only. */
export type FamilyOffersView = components["schemas"]["FamilyOffersResponse"];
export type UpdateFamilyOffersPayload = components["schemas"]["UpdateFamilyOffersRequest"];

export function getFamilyOffers(): Promise<FamilyOffersView> {
  return apiFetch<FamilyOffersView>("/admin/billing/family-offers", { method: "GET" });
}

export function updateFamilyOffers(payload: UpdateFamilyOffersPayload): Promise<FamilyOffersView> {
  return apiFetch<FamilyOffersView>("/admin/billing/family-offers", {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

/** Settings -> Billing rules -> Referrals (L9 C2): the list and the unsent email copy. */
export type ReferralListView = components["schemas"]["ReferralListResponse"];
export type ReferralRow = components["schemas"]["ReferralRowView"];
export type ReferralEmailPreview = components["schemas"]["ReferralEmailPreviewResponse"];

export function getReferrals(): Promise<ReferralListView> {
  return apiFetch<ReferralListView>("/admin/billing/referrals", { method: "GET" });
}

/** Owner only: approve a referral whose code came only from the website inquiry. */
export function approveReferral(referralId: string): Promise<ReferralRow> {
  return apiFetch<ReferralRow>(
    `/admin/billing/referrals/${encodeURIComponent(referralId)}/approve`,
    { method: "POST" },
  );
}

export function getReferralEmailPreview(): Promise<ReferralEmailPreview> {
  return apiFetch<ReferralEmailPreview>("/admin/billing/referrals/email-preview", {
    method: "GET",
  });
}

/**
 * The CourtMastr processing markup this academy pays on Stripe-collected
 * payments, with the agreement text and its acceptance (Phase 2 A1).
 * Read-only: only a platform admin can change it.
 */
export interface AdminPlatformFeeView {
  application_fee_bps: number;
  agreement_version: string | null;
  agreement_text: string;
  accepted_at: string | null;
  accepted_by: string | null;
}

export function getAdminPlatformFee(): Promise<AdminPlatformFeeView> {
  return apiFetch<AdminPlatformFeeView>("/admin/billing/platform-fee", { method: "GET" });
}

export function getPlatformChargeFallback(): Promise<PlatformChargeFallbackView> {
  return apiFetch<PlatformChargeFallbackView>("/admin/billing/settings/platform-fallback", {
    method: "GET",
  });
}

export function getBillingReconciliationReport(params: {
  stripe_invoice_id?: string | null;
  payment_intent_id?: string | null;
}): Promise<BillingReconciliationReport> {
  const query = new URLSearchParams();
  if (params.stripe_invoice_id) query.set("stripe_invoice_id", params.stripe_invoice_id);
  if (params.payment_intent_id) query.set("payment_intent_id", params.payment_intent_id);
  return apiFetch<BillingReconciliationReport>(`/admin/billing/reconciliation?${query.toString()}`, {
    method: "GET",
  });
}

export function listBillingWebhookEvents(params: {
  status?: "failed" | "quarantined" | string | null;
  limit?: number;
} = {}): Promise<BillingWebhookQueue> {
  const query = new URLSearchParams();
  if (params.status) query.set("status", params.status);
  if (params.limit) query.set("limit", String(params.limit));
  const suffix = query.toString() ? `?${query.toString()}` : "";
  return apiFetch<BillingWebhookQueue>(`/admin/billing/webhooks${suffix}`, { method: "GET" });
}

// --- Connect readiness (#432) ---------------------------------------------- //
export interface ConnectedAccountReadiness {
  configured: boolean;
  status: string | null;
  charges_enabled: boolean;
  payouts_enabled: boolean;
  ready_for_charges: boolean;
  account_id_masked: string | null;
  /** Direct charges need Stripe to collect fees and carry losses (#980). */
  direct_charges_supported?: boolean;
}

export interface ConnectReadiness {
  connected_account: ConnectedAccountReadiness;
  allow_platform_charge_fallback: boolean;
  /** Whether a parent payment can succeed at all right now. */
  payments_possible: boolean;
  /**
   * False while `payments_possible` is true means money is landing on the
   * platform account through the fallback, not the academy's own.
   */
  funds_route_to_academy: boolean;
  /** Why parents cannot pay right now (null when they can). */
  payments_blocked_reason?: string | null;
  webhook_events: { quarantined: number; failed: number };
  /**
   * The one health verdict, composed on the backend (billing-health trim spec
   * §4.2). The page renders it and computes nothing: the old page-side
   * `healthy` flag read backlog counts alone and could show a green pill above
   * a red "Parents cannot pay right now" card.
   */
  health: BillingHealthVerdict;
  autopay_disable_failures: AutopayDisableFailures;
  disputes?: OpenDisputes;
  /** Refunds Stripe could not deliver: the parent has not been paid back. */
  refund_failures?: RefundFailures;
}

export type LedgerIntegrityKind =
  | "unallocated_payment"
  | "first_month_unpaid"
  | "unbilled_enrollment";

export interface LedgerIntegrityGap {
  kind: LedgerIntegrityKind;
  parent_id: string;
  reference_id: string;
  amount_cents: number;
  period: string | null;
  at: string | null;
}

export interface LedgerIntegrity {
  count: number;
  rows: LedgerIntegrityGap[];
  truncated: boolean;
}

export interface RefundFailure {
  refund_id: string;
  payment_id: string;
  parent_id: string;
  amount_cents: number;
  currency: string;
  reason: string;
  failed_at: string | null;
}

export interface RefundFailures {
  count: number;
  rows: RefundFailure[];
  truncated: boolean;
}

export interface OpenDispute {
  dispute_id: string;
  payment_id: string | null;
  amount_cents: number;
  currency: string;
  reason: string;
  status: string;
  evidence_due_by: string | null;
  opened_at: string | null;
}

/** Open Stripe disputes (chargebacks); answered in the academy's Stripe dashboard. */
export interface OpenDisputes {
  count: number;
  rows: OpenDispute[];
  truncated: boolean;
}

export type BillingHealthState = "blocked" | "attention" | "ok";

export interface BillingHealthReason {
  code: string;
  detail: string;
}

export interface BillingHealthVerdict {
  state: BillingHealthState;
  headline: string;
  reasons: BillingHealthReason[];
}

export interface AutopayDisableFailure {
  invoice_id: string;
  parent_id: string;
  error: string | null;
  failed_at: string | null;
}

/** Terminal autopay switch-offs the dunning worker could not complete (§4.4). */
export interface AutopayDisableFailures {
  count: number;
  rows: AutopayDisableFailure[];
  truncated: boolean;
}

/** Loaded on its own, without polling: it scans billing history. */
export function fetchLedgerIntegrity(): Promise<LedgerIntegrity> {
  return apiFetch<LedgerIntegrity>("/admin/billing/ledger-integrity", { method: "GET" });
}

export function fetchConnectReadiness(): Promise<ConnectReadiness> {
  return apiFetch<ConnectReadiness>("/admin/billing/connect-readiness", {
    method: "GET",
  });
}

// --- Billing Health (#235) ------------------------------------------------- //
export interface ReconciliationRun {
  run_id: string;
  started_at: string | null;
  finished_at: string | null;
  scanned: number;
  repaired: number;
  skipped: number;
  quarantined: number;
  failed: number;
  errors: unknown[];
  notes: string[];
}

export interface ReconciliationRunsResponse {
  runs: ReconciliationRun[];
}

export interface FailedPaymentRow {
  invoice_id: string;
  parent_id: string;
  parent_name: string | null;
  period: string;
  total_cents: number;
  balance_due_cents: number;
  currency: string;
  latest_attempt_at: string | null;
  latest_decline_code: string | null;
  attempt_count: number;
}

export interface FailedPaymentsResponse {
  rows: FailedPaymentRow[];
}

export interface DunningRow {
  invoice_id: string;
  parent_id: string;
  parent_name: string | null;
  period: string;
  status: string;
  attempt_count: number;
  next_attempt_at: string | null;
  last_attempt_at: string | null;
  last_failure_code: string | null;
  terminal_at: string | null;
  autopay_disable_status: string | null;
  autopay_disable_error: string | null;
  autopay_disabled_at: string | null;
  balance_due_cents: number;
  currency: string;
}

export interface DunningResponse {
  rows: DunningRow[];
}

export interface BillingPaymentAttempt {
  attempt_id: string;
  status: string;
  amount_cents: number;
  currency: string;
  stripe_payment_intent_id: string | null;
  failure_code: string | null;
  failure_message: string | null;
  created_at: string | null;
}

export interface InvoiceAttemptsResponse {
  attempts: BillingPaymentAttempt[];
}

export function fetchReconciliationRuns(): Promise<ReconciliationRunsResponse> {
  return apiFetch<ReconciliationRunsResponse>("/admin/billing/reconciliation-runs", {
    method: "GET",
  });
}

export function triggerReconciliation(): Promise<ReconciliationRun> {
  return apiFetch<ReconciliationRun>("/admin/billing/reconcile-now", { method: "POST" });
}

export function fetchFailedPaymentAttempts(): Promise<FailedPaymentsResponse> {
  return apiFetch<FailedPaymentsResponse>("/admin/billing/failed-payment-attempts", {
    method: "GET",
  });
}

export function fetchDunningFailures(): Promise<DunningResponse> {
  return apiFetch<DunningResponse>("/admin/billing/dunning", {
    method: "GET",
  });
}

export function fetchInvoiceAttempts(invoiceId: string): Promise<InvoiceAttemptsResponse> {
  return apiFetch<InvoiceAttemptsResponse>(
    `/admin/billing/invoices/${encodeURIComponent(invoiceId)}/attempts`,
    { method: "GET" },
  );
}

export interface InvoiceAuditResponse {
  entries: Array<Record<string, unknown>>;
}

export function fetchInvoiceAudit(invoiceId: string): Promise<InvoiceAuditResponse> {
  return apiFetch<InvoiceAuditResponse>(
    `/admin/billing/invoices/${encodeURIComponent(invoiceId)}/audit`,
    { method: "GET" },
  );
}

export function replayWebhookEvent(
  eventId: string,
): Promise<{ replayed: boolean; event_id: string }> {
  return apiFetch<{ replayed: boolean; event_id: string }>(
    `/admin/billing/webhook-events/${encodeURIComponent(eventId)}/replay`,
    { method: "POST" },
  );
}

// --- Billing Setup: Stripe registration status + invite/charge/autopay ---- //

export type BillingSetupRegistrationState = "no_account" | "account_no_card" | "card_on_file";

export interface BillingSetupStudent {
  student_id: string;
  full_name: string;
}

export interface BillingSetupRow {
  parent_id: string;
  parent_name: string;
  parent_email: string | null;
  students: BillingSetupStudent[];
  registration_state: BillingSetupRegistrationState;
  card_label: string | null;
  card_last4: string | null;
  autopay_active_count: number;
  autopay_eligible_count: number;
  outstanding_balance_cents: number;
  charge_invoice_id: string | null;
  charge_amount_cents: number;
  charge_autopay_eligible: boolean;
  last_invited_at: string | null;
}

export interface BillingSetupSummary {
  families_total: number;
  families_registered: number;
  families_no_card: number;
  outstanding_total_cents: number;
}

export interface BillingSetupPageResponse {
  rows: BillingSetupRow[];
  summary: BillingSetupSummary;
  next_cursor: string | null;
}

export interface BillingSetupListParams {
  status?: "all" | BillingSetupRegistrationState;
  q?: string;
  cursor?: string;
  limit?: number;
}

export function fetchBillingSetup(
  params: BillingSetupListParams = {},
): Promise<BillingSetupPageResponse> {
  const search = new URLSearchParams();
  if (params.status) search.set("status", params.status);
  if (params.q) search.set("q", params.q);
  if (params.cursor) search.set("cursor", params.cursor);
  if (params.limit) search.set("limit", String(params.limit));
  const qs = search.toString();
  return apiFetch<BillingSetupPageResponse>(`/admin/billing/setup${qs ? `?${qs}` : ""}`, {
    method: "GET",
  });
}

export interface BillingSetupInviteResponse {
  action: "login_invite" | "add_card_reminder" | "not_applicable";
  ok: boolean;
  failed_reason: string | null;
  invited_at: string | null;
}

export function inviteBillingSetupParent(parentId: string): Promise<BillingSetupInviteResponse> {
  return apiFetch<BillingSetupInviteResponse>(
    `/admin/billing/setup/${encodeURIComponent(parentId)}/invite`,
    { method: "POST" },
  );
}

export interface BillingSetupChargeResponse {
  invoice_id: string;
  success: boolean;
  status: string;
  balance_due_cents: number;
  charged_amount_cents: number;
  attempted_amount_cents: number;
  processing: boolean;
  requires_action: boolean;
  decline_code: string | null;
}

export function chargeBillingSetupParent(
  parentId: string,
  payload: { invoice_id: string; expected_amount_cents: number; request_id: string },
): Promise<BillingSetupChargeResponse> {
  return apiFetch<BillingSetupChargeResponse>(
    `/admin/billing/setup/${encodeURIComponent(parentId)}/charge`,
    { method: "POST", body: JSON.stringify(payload) },
  );
}

export interface BillingSetupAutopayEnableResponse {
  eligible_count: number;
  enabled_count: number;
}

export function enableBillingSetupAutopay(
  parentId: string,
  requestId: string,
): Promise<BillingSetupAutopayEnableResponse> {
  return apiFetch<BillingSetupAutopayEnableResponse>(
    `/admin/billing/setup/${encodeURIComponent(parentId)}/autopay/enable`,
    { method: "POST", body: JSON.stringify({ request_id: requestId }) },
  );
}

// --- Link a legacy Stripe charge to an invoice (#242 WI-3) ----------------- //
// The list half was deleted by the Billing Health trim (spec 2026-09-07 §2):
// it recomputed "every open invoice with no allocation" per load and fanned
// out a Stripe call per row, so it presented ordinary unpaid invoices as
// migrated ones. Only the explicit, admin-named confirm remains.
export interface ConfirmLegacyMatchRequest {
  invoice_id: string;
  stripe_charge_id: string;
  amount_cents: number;
  paid_at?: string | null;
}

export interface ConfirmLegacyMatchResult {
  invoice_id: string;
  payment_id: string;
  invoice_status: string;
  balance_due_cents: number;
}

export function confirmLegacyMatch(
  payload: ConfirmLegacyMatchRequest,
): Promise<ConfirmLegacyMatchResult> {
  return apiFetch<ConfirmLegacyMatchResult>("/admin/billing/legacy-match/confirm", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function listBillingProducts(): Promise<AdminBillingProductList> {
  return apiFetch<AdminBillingProductList>("/admin/billing/products", {
    method: "GET",
  });
}

export function createBillingProduct(
  payload: CreateBillingProductRequest,
): Promise<AdminBillingProductView> {
  return apiFetch<AdminBillingProductView>("/admin/billing/products", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function updateBillingProduct(
  productId: string,
  payload: UpdateBillingProductRequest,
): Promise<AdminBillingProductView> {
  return apiFetch<AdminBillingProductView>(
    `/admin/billing/products/${encodeURIComponent(productId)}`,
    {
      method: "PATCH",
      body: JSON.stringify(payload),
    },
  );
}

export function deleteBillingProduct(productId: string): Promise<void> {
  return apiFetch<void>(`/admin/billing/products/${encodeURIComponent(productId)}`, {
    method: "DELETE",
  });
}

export function createStudentInvoice(
  studentId: string,
  payload: CreateStudentInvoiceRequest,
): Promise<AdminLedgerInvoiceView> {
  return apiFetch<AdminLedgerInvoiceView>(
    `/admin/students/${encodeURIComponent(studentId)}/invoices`,
    // The route 409s unless the body's student matches the path's.
    { method: "POST", body: JSON.stringify({ student_id: studentId, ...payload }) },
  );
}

/**
 * Draft + one tuition line for an enrollment's month, in a single call. The
 * backend resolves the session price, so the client never guesses it.
 */
export function billEnrollmentPeriod(
  enrollmentId: string,
  payload: BillEnrollmentPeriodRequest,
): Promise<AdminLedgerInvoiceView> {
  return apiFetch<AdminLedgerInvoiceView>(
    `/admin/enrollments/${encodeURIComponent(enrollmentId)}/invoices/bill-period`,
    { method: "POST", body: JSON.stringify(payload) },
  );
}

export function getAdminInvoiceDetail(invoiceId: string): Promise<AdminInvoiceDetail> {
  return apiFetch<AdminInvoiceDetail>(
    `/admin/billing/invoices/${encodeURIComponent(invoiceId)}`,
    { method: "GET" },
  );
}

export function addAdminInvoiceLine(
  invoiceId: string,
  payload: AddInvoiceLineRequest,
): Promise<InvoiceLineMutationResponse> {
  return apiFetch<InvoiceLineMutationResponse>(
    `/admin/billing/invoices/${encodeURIComponent(invoiceId)}/lines`,
    {
      method: "POST",
      body: JSON.stringify(payload),
    },
  );
}

export function applyAdminInvoiceAdjustment(
  invoiceId: string,
  payload: ApplyInvoiceAdjustmentRequest,
): Promise<InvoiceLineMutationResponse> {
  return apiFetch<InvoiceLineMutationResponse>(
    `/admin/billing/invoices/${encodeURIComponent(invoiceId)}/adjustments`,
    {
      method: "POST",
      body: JSON.stringify(payload),
    },
  );
}

export function deleteAdminInvoiceLine(invoiceId: string, lineId: string): Promise<void> {
  return apiFetch<void>(
    `/admin/billing/invoices/${encodeURIComponent(invoiceId)}/lines/${encodeURIComponent(lineId)}`,
    { method: "DELETE" },
  );
}

export function sendAdminInvoice(invoiceId: string): Promise<SendInvoiceResponse> {
  return apiFetch<SendInvoiceResponse>(
    `/admin/billing/invoices/${encodeURIComponent(invoiceId)}/send`,
    { method: "POST" },
  );
}

// A "Charge now" whose outcome we never learned (timeout, network drop, 5xx,
// or a 409 whose detail starts with charge_in_progress) keeps its request id for this window, so a retry
// replays the first charge on the server instead of making a second one.
const CHARGE_RETRY_WINDOW_MS = 10 * 60 * 1000;
const unconfirmedCharges = new Map<string, { requestId: string; at: number }>();

export async function chargeAdminInvoiceAutopay(
  invoiceId: string,
  reason?: string,
): Promise<ChargeAutopayResponse> {
  const now = Date.now();
  const prior = unconfirmedCharges.get(invoiceId);
  const requestId =
    prior && now - prior.at < CHARGE_RETRY_WINDOW_MS ? prior.requestId : crypto.randomUUID();
  unconfirmedCharges.set(invoiceId, { requestId, at: prior?.requestId === requestId ? prior.at : now });
  try {
    const result = await apiFetch<ChargeAutopayResponse>(
      `/admin/billing/invoices/${encodeURIComponent(invoiceId)}/charge-autopay`,
      {
        method: "POST",
        body: JSON.stringify({
          ...(reason ? { reason } : {}),
          request_id: requestId,
        }),
      },
    );
    unconfirmedCharges.delete(invoiceId);
    return result;
  } catch (error) {
    const { status, message } = (error ?? {}) as { status?: unknown; message?: unknown };
    const stillRunning = status === 409 && String(message ?? "").startsWith("charge_in_progress");
    if (typeof status === "number" && status >= 400 && status < 500 && !stillRunning) {
      unconfirmedCharges.delete(invoiceId);
    }
    throw error;
  }
}

// Issue #511: one key per payment INTENT, minted when the admin starts filling
// the form and rotated when the payload changes or a payment succeeds. Callers
// must hold the key across retries so a resubmit after a 5xx replays instead of
// double-recording; the backend rejects key reuse with a different payload.
export function mintPaymentIdempotencyKey(): string {
  return typeof crypto !== "undefined" && "randomUUID" in crypto
    ? crypto.randomUUID()
    : `manual-${Date.now()}-${Math.random().toString(36).slice(2)}`;
}

export function recordAdminInvoicePayment(
  invoiceId: string,
  payload: RecordManualPaymentRequest,
  options?: { idempotencyKey?: string },
): Promise<RecordManualPaymentResponse> {
  // The backend keys idempotency on this header. Callers should mint one key per
  // payment intent (see mintPaymentIdempotencyKey) and reuse it across retries;
  // the per-call fallback below only protects direct callers that pass nothing.
  const idempotencyKey = options?.idempotencyKey ?? mintPaymentIdempotencyKey();
  return apiFetch<RecordManualPaymentResponse>(
    `/admin/billing/invoices/${encodeURIComponent(invoiceId)}/record-payment`,
    {
      method: "POST",
      body: JSON.stringify(payload),
      headers: { "Idempotency-Key": idempotencyKey },
    },
  );
}

export function refundAdminInvoice(
  invoiceId: string,
  payload: InvoiceRefundRequest,
  options?: { idempotencyKey?: string },
): Promise<InvoiceRefundResponse> {
  return apiFetch<InvoiceRefundResponse>(
    `/admin/billing/invoices/${encodeURIComponent(invoiceId)}/refund`,
    {
      method: "POST",
      body: JSON.stringify(payload),
      headers: { "Idempotency-Key": options?.idempotencyKey ?? mintPaymentIdempotencyKey() },
    },
  );
}

export function voidAdminInvoice(
  invoiceId: string,
  payload: VoidInvoiceRequest,
): Promise<VoidInvoiceResponse> {
  return apiFetch<VoidInvoiceResponse>(
    `/admin/billing/invoices/${encodeURIComponent(invoiceId)}/void`,
    { method: "POST", body: JSON.stringify(payload) },
  );
}

export function generateAdminInvoiceArtifact(
  invoiceId: string,
  artifactType: "invoice_pdf" | "receipt",
): Promise<GenerateInvoiceArtifactResponse> {
  return apiFetch<GenerateInvoiceArtifactResponse>(
    `/admin/billing/invoices/${encodeURIComponent(invoiceId)}/artifacts`,
    {
      method: "POST",
      body: JSON.stringify({ artifact_type: artifactType }),
    },
  );
}

// ---------------------------------------------------------------------------
// Finance
// ---------------------------------------------------------------------------


export function listExpenses(): Promise<AdminExpenseList> {
  return apiFetch<AdminExpenseList>("/admin/finance/expenses", { method: "GET" });
}

export function listCoachPayRates(coachId: string): Promise<AdminCoachPayRateList> {
  return apiFetch<AdminCoachPayRateList>(
    `/admin/coaches/${encodeURIComponent(coachId)}/pay-rates`,
    { method: "GET" }
  );
}

export function setCoachPayRate(
  coachId: string,
  payload: SetCoachPayRateRequest
): Promise<AdminCoachPayRateView> {
  return apiFetch<AdminCoachPayRateView>(
    `/admin/coaches/${encodeURIComponent(coachId)}/pay-rates`,
    {
      method: "POST",
      body: JSON.stringify(payload),
    }
  );
}

export function repairCoachPayRateWindow(
  coachId: string,
  payload: RepairCoachPayRateWindowRequest
): Promise<AdminCoachPayRateView> {
  return apiFetch<AdminCoachPayRateView>(
    `/admin/coaches/${encodeURIComponent(coachId)}/pay-rates/repair`,
    {
      method: "POST",
      body: JSON.stringify(payload),
    }
  );
}

export function createExpense(payload: CreateExpenseRequest): Promise<AdminExpenseView> {
  return apiFetch<AdminExpenseView>("/admin/finance/expenses", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function updateExpense(
  expenseId: string,
  payload: EditExpenseRequest
): Promise<AdminExpenseView> {
  return apiFetch<AdminExpenseView>(`/admin/finance/expenses/${encodeURIComponent(expenseId)}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function deleteExpense(expenseId: string, payload: { reason: string }): Promise<void> {
  return apiFetch<void>(`/admin/finance/expenses/${encodeURIComponent(expenseId)}`, {
    method: "DELETE",
    body: JSON.stringify(payload),
  });
}

export function getRevenue(): Promise<AdminRevenueResponse> {
  return apiFetch<AdminRevenueResponse>("/admin/finance/revenue", { method: "GET" });
}

export interface AdminProjectedIncomeSessionRow {
  session_id: string;
  title: string;
  monthly_fee_cents: number;
  /** Paying enrollments; enrolled_count adds the not-billed ones. */
  enrollment_count: number;
  enrolled_count: number;
  expected_cents: number;
}

export interface AdminProjectedIncomeResponse {
  period: string;
  total_cents: number;
  autopay_cents: number;
  manual_cents: number;
  enrollment_count: number;
  autopay_enrollment_count: number;
  manual_enrollment_count: number;
  not_billed_enrollment_count?: number;
  by_session: AdminProjectedIncomeSessionRow[];
  empty: boolean;
}

export function getAdminProjectedIncome(period: string): Promise<AdminProjectedIncomeResponse> {
  return apiFetch<AdminProjectedIncomeResponse>(
    `/admin/reports/projected-income?period=${encodeURIComponent(period)}`,
    { method: "GET" },
  );
}

export function getAdminReportsDashboard(period: string): Promise<AdminReportsDashboardResponse> {
  return apiFetch<AdminReportsDashboardResponse>(
    `/admin/reports/dashboard?period=${encodeURIComponent(period)}`,
    { method: "GET" },
  );
}

export function getAdminSessionEconomics(period: string): Promise<AdminSessionEconomicsResponse> {
  return apiFetch<AdminSessionEconomicsResponse>(
    `/admin/reports/session-economics?period=${encodeURIComponent(period)}`,
    { method: "GET" },
  );
}

export interface AdminEnrollmentFunnelResponse {
  leads: number;
  applied: number;
  assessed: number;
  confirmed: number;
  dropped: number;
  total_applications: number;
  conversion_rate: number;
  period: string | null;
}

export function getEnrollmentFunnel(period?: string): Promise<AdminEnrollmentFunnelResponse> {
  const q = period ? `?period=${encodeURIComponent(period)}` : "";
  return apiFetch<AdminEnrollmentFunnelResponse>(`/admin/reports/enrollment-funnel${q}`, {
    method: "GET",
  });
}

/**
 * People reports (roadmap L5a): money owed by age band. Owner/admin only
 * (`can_view_family_money`); any other admin gets 403 and the card hides.
 */
export interface AdminMoneyAgeBand {
  key: "not_yet_due" | "days_1_30" | "days_31_60" | "days_over_60" | string;
  label: string;
  min_days: number | null;
  max_days: number | null;
  family_count: number;
  total_cents: number;
}

export interface AdminMoneyOwedByAgeResponse {
  as_of: string;
  generated_at: string;
  not_yet_due: AdminMoneyAgeBand;
  bands: AdminMoneyAgeBand[];
  overdue_cents: number;
  overdue_family_count: number;
  balance_cents: number;
  owing_family_count: number;
}

export function getMoneyOwedByAge(): Promise<AdminMoneyOwedByAgeResponse> {
  return apiFetch<AdminMoneyOwedByAgeResponse>("/admin/reports/people/money-owed-by-age", {
    method: "GET",
  });
}

/** People reports (roadmap L5a): crm_contacts by source and pipeline status. */
export interface AdminInquirySourceRow {
  source: "website" | "whatsapp_or_phone" | "referral" | "other" | "all" | string;
  inquiries: number;
  lead: number;
  trial: number;
  enrolled: number;
  conversion_rate: number | null;
}

export interface AdminInquiryConversionResponse {
  date_from: string;
  date_to: string;
  timezone: string;
  sources: AdminInquirySourceRow[];
  total: AdminInquirySourceRow;
}

export function getInquiryConversion(range: {
  from?: string;
  to?: string;
}): Promise<AdminInquiryConversionResponse> {
  const params = new URLSearchParams();
  if (range.from) params.set("from", range.from);
  if (range.to) params.set("to", range.to);
  const q = params.toString();
  return apiFetch<AdminInquiryConversionResponse>(
    `/admin/reports/people/inquiry-conversion${q ? `?${q}` : ""}`,
    { method: "GET" },
  );
}

/**
 * People reports (roadmap L5b): students whose lifecycle is at_risk (their
 * last two recorded marks on a live seat are both absences), by class and by
 * the class's coach. No money.
 */
export interface AdminClassRiskRow {
  session_id: string;
  title: string;
  coach_id: string | null;
  coach_name: string | null;
  students: number;
  at_risk: number;
  at_risk_rate: number | null;
}

export interface AdminCoachRiskRow {
  coach_id: string | null;
  coach_name: string | null;
  classes: number;
  students: number;
  at_risk: number;
  at_risk_rate: number | null;
}

export interface AdminAttendanceRiskResponse {
  generated_at: string;
  by_class: AdminClassRiskRow[];
  by_coach: AdminCoachRiskRow[];
  students: number;
  at_risk: number;
  /** Not-billed students, left out of the counts above. */
  not_billed?: number;
}

export function getAttendanceRisk(): Promise<AdminAttendanceRiskResponse> {
  return apiFetch<AdminAttendanceRiskResponse>("/admin/reports/people/attendance-risk", {
    method: "GET",
  });
}

/**
 * People reports (roadmap L5b): families whose children have all left, with
 * the departure in the window, by recorded reason (#775) or, when none was
 * recorded, by how the last class ended. No money.
 */
export interface AdminReasonCount {
  key: string;
  label: string | null;
  families: number;
}

export interface AdminFamiliesLostResponse {
  date_from: string;
  date_to: string;
  timezone: string;
  families_lost: number;
  by_reason: AdminReasonCount[];
  with_reason: number;
  by_transition: AdminReasonCount[];
  without_reason: number;
}

export function getFamiliesLost(range: {
  from?: string;
  to?: string;
}): Promise<AdminFamiliesLostResponse> {
  const params = new URLSearchParams();
  if (range.from) params.set("from", range.from);
  if (range.to) params.set("to", range.to);
  const q = params.toString();
  return apiFetch<AdminFamiliesLostResponse>(
    `/admin/reports/people/families-lost${q ? `?${q}` : ""}`,
    { method: "GET" },
  );
}

export interface AdminAttendanceTrendsPeriod {
  period: string;
  scheduled_count: number;
  completed_count: number;
  no_show_count: number;
  cancelled_count: number;
  /** Held over every class date, cancelled included. */
  completion_rate: number;
}

export interface AdminAttendanceTrendsResponse {
  periods: AdminAttendanceTrendsPeriod[];
  overall_completion_rate: number;
}

export function getAttendanceTrends(periods: string[]): Promise<AdminAttendanceTrendsResponse> {
  const q = periods.map((p) => `periods=${encodeURIComponent(p)}`).join("&");
  return apiFetch<AdminAttendanceTrendsResponse>(`/admin/reports/attendance-trends?${q}`, {
    method: "GET",
  });
}

export interface AdminCoachUtilizationEntry {
  coach_id: string;
  period: string;
  hours: number;
  payout_minor: number;
  utilization_rate: number;
  compliance_within_24h_rate: number | null;
}

export interface AdminCoachUtilizationResponse {
  coaches: AdminCoachUtilizationEntry[];
  periods: string[];
  total_payout_minor: number;
}

export function getCoachUtilization(periods: string[]): Promise<AdminCoachUtilizationResponse> {
  const q = periods.map((p) => `periods=${encodeURIComponent(p)}`).join("&");
  return apiFetch<AdminCoachUtilizationResponse>(`/admin/reports/coach-utilization?${q}`, {
    method: "GET",
  });
}

// ---------------------------------------------------------------------------
// Messages / Comms
// ---------------------------------------------------------------------------

export function listAdminMessages(): Promise<AdminMessageList> {
  return apiFetch<AdminMessageList>("/admin/messages", { method: "GET" });
}

export function broadcastMessage(payload: BroadcastRequest): Promise<AdminMessageView> {
  return apiFetch<AdminMessageView>("/admin/messages/broadcast", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

/** #864: clear the unread marker on one incoming DM. Idempotent server-side. */
export function markAdminMessageRead(messageId: string): Promise<{ status: string }> {
  return apiFetch<{ status: string }>(
    `/admin/messages/${encodeURIComponent(messageId)}/read`,
    { method: "POST" },
  );
}

export function sendDm(payload: DmRequest): Promise<AdminMessageView> {
  return apiFetch<AdminMessageView>("/admin/messages/dm", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export interface CampaignAudiencePayload {
  type: "academy" | "session";
  role?: "parent" | "coach";
  session_id?: string;
  /** #1030: several sessions in one campaign, deduplicated server-side. */
  session_ids?: string[];
}

export interface SendEmailCampaignRequest {
  subject: string;
  body: string;
  audience: CampaignAudiencePayload;
  expected_audience_fingerprint?: string;
}

export interface SendEmailCampaignResponse {
  campaign_id: string;
  total_recipients: number;
  sent_count: number;
  failed_count: number;
  /** True when the send went to the background queue (counts are still zero). */
  queued?: boolean;
}

/** #1029: the audience the send would reach, resolved server-side; emails nobody. */
export interface EmailCampaignPreviewRecipient {
  display_name: string | null;
  email: string;
  is_family_contact: boolean;
}

/** #1031: who the send would skip, with the rule that skips them. */
export interface EmailCampaignPreviewExclusion {
  display_name: string | null;
  email: string | null;
  reason: "missing_email" | "duplicate_address" | "suppressed" | "unsubscribed" | string;
  is_family_contact: boolean;
}

export interface EmailCampaignPreview {
  recipient_count: number;
  family_count: number;
  contact_count: number;
  recipients: EmailCampaignPreviewRecipient[];
  exclusions: EmailCampaignPreviewExclusion[];
  /** Sent back with the campaign; a changed audience is refused with 409. */
  audience_fingerprint: string;
}

export function previewEmailCampaign(
  audience: CampaignAudiencePayload,
): Promise<EmailCampaignPreview> {
  return apiFetch<EmailCampaignPreview>("/admin/campaigns/preview", {
    method: "POST",
    body: JSON.stringify({ audience }),
  });
}

export function sendEmailCampaign(
  payload: SendEmailCampaignRequest,
): Promise<SendEmailCampaignResponse> {
  return apiFetch<SendEmailCampaignResponse>("/admin/campaigns", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function listAdminWaivers(): Promise<AdminWaiverList> {
  return apiFetch<AdminWaiverList>("/admin/waivers", { method: "GET" });
}

/** Read-only per-child AI/video consent status (Phase 3 E1). */
export function listAdminAiVideoConsents(): Promise<{ children: AiVideoConsentRow[] }> {
  return apiFetch("/admin/waivers/ai-video-consents", { method: "GET" });
}

export function listAdminWaiverTemplates(): Promise<AdminWaiverTemplateManagementList> {
  return apiFetch<AdminWaiverTemplateManagementList>("/admin/waivers/templates", {
    method: "GET",
  });
}

export function createAdminWaiverTemplate(
  payload: AdminWaiverTemplateCreateRequest,
): Promise<AdminWaiverTemplateManagementView> {
  return apiFetch<AdminWaiverTemplateManagementView>("/admin/waivers/templates", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function publishAdminWaiverTemplate(
  waiverTemplateId: string,
): Promise<AdminWaiverTemplateManagementView> {
  return apiFetch<AdminWaiverTemplateManagementView>(
    `/admin/waivers/templates/${encodeURIComponent(waiverTemplateId)}/publish`,
    { method: "POST" },
  );
}

export function assignAdminWaiverTemplate(
  waiverTemplateId: string,
  payload: AdminWaiverAssignRequest,
): Promise<AdminWaiverTemplateManagementView> {
  return apiFetch<AdminWaiverTemplateManagementView>(
    `/admin/waivers/templates/${encodeURIComponent(waiverTemplateId)}/assignment`,
    { method: "PUT", body: JSON.stringify(payload) },
  );
}

export function getAdminStudentWaivers(studentId: string): Promise<AdminStudentWaiverStatus> {
  return apiFetch<AdminStudentWaiverStatus>(
    `/admin/waivers/students/${encodeURIComponent(studentId)}`,
    { method: "GET" },
  );
}

export function getAdminWaiverTemplate(waiverId: string): Promise<AdminWaiverTemplateDetail> {
  return apiFetch<AdminWaiverTemplateDetail>(`/admin/waivers/${encodeURIComponent(waiverId)}`, {
    method: "GET",
  });
}

export function getAdminWaiverSignature(signatureId: string): Promise<AdminWaiverSignatureDetail> {
  return apiFetch<AdminWaiverSignatureDetail>(
    `/admin/waivers/signatures/${encodeURIComponent(signatureId)}`,
    { method: "GET" },
  );
}

/** The printable signed copy: the same document the family sees. */
export function getAdminSignedWaiverCopy(signatureId: string): Promise<SignedWaiverCopy> {
  return apiFetch(`/admin/waivers/signatures/${encodeURIComponent(signatureId)}/copy`);
}

export function listAdminRegistrations(): Promise<AdminRegistrationList> {
  return apiFetch<AdminRegistrationList>("/admin/registrations", { method: "GET" });
}

export function getAdminRegistration(applicationId: string): Promise<AdminRegistrationDetail> {
  return apiFetch<AdminRegistrationDetail>(
    `/admin/registrations/${encodeURIComponent(applicationId)}`,
    { method: "GET" },
  );
}

export function approveAdminRegistration(
  applicationId: string,
  payload: {
    session_id?: string | null;
    waiver_override_reason?: string | null;
    /** D-10: null places a new child on the first pathway level. */
    start_level_id?: string | null;
  } = {},
): Promise<AdminRegistrationDetail> {
  return apiFetch<AdminRegistrationDetail>(
    `/admin/registrations/${encodeURIComponent(applicationId)}/approve`,
    { method: "POST", body: JSON.stringify(payload) },
  );
}

export function waitlistAdminRegistration(
  applicationId: string,
  payload: { session_id?: string | null; reason?: string | null } = {},
): Promise<AdminRegistrationDetail> {
  return apiFetch<AdminRegistrationDetail>(
    `/admin/registrations/${encodeURIComponent(applicationId)}/waitlist`,
    { method: "POST", body: JSON.stringify(payload) },
  );
}

export function rejectAdminRegistration(
  applicationId: string,
  payload: { reason: string },
): Promise<AdminRegistrationDetail> {
  return apiFetch<AdminRegistrationDetail>(
    `/admin/registrations/${encodeURIComponent(applicationId)}/reject`,
    { method: "POST", body: JSON.stringify(payload) },
  );
}

/** Issue #776: pending counts for every admin inbox queue, keyed by queue id. */
export interface AdminInboxCounts {
  /** Decision queues only; absences and cancellations are never counted. */
  counts: Record<string, number>;
  total: number;
  /** Queue ids whose count could not be read (L2 A0-5). */
  unavailable?: string[];
}

export function getAdminInboxCounts(): Promise<AdminInboxCounts> {
  return apiFetch<AdminInboxCounts>("/admin/inbox/counts", { method: "GET" });
}

/** A past class date with students on the roster and no attendance marks. */
export interface AdminMissingAttendanceRow {
  occurrence_id: string;
  session_id: string;
  session_name: string;
  start_at: string;
  enrolled_count: number;
}

/** A mark changed or voided after it was first recorded (review only). */
export interface AdminAttendanceCorrectionRow {
  attendance_id: string;
  occurrence_id: string;
  session_id: string;
  session_name: string;
  start_at: string | null;
  student_name: string;
  status: string;
  previous_status: string | null;
  corrected_at: string;
  corrected_by_name: string | null;
  reason: string | null;
  href: string;
}

export interface AdminAttendanceReview {
  missing: AdminMissingAttendanceRow[];
  corrections: AdminAttendanceCorrectionRow[];
}

export function getAdminAttendanceReview(): Promise<AdminAttendanceReview> {
  return apiFetch<AdminAttendanceReview>("/admin/inbox/attendance", { method: "GET" });
}

export function listAdminAttention(): Promise<AdminAttentionList> {
  return apiFetch<AdminAttentionList>("/admin/dashboard/attention", { method: "GET" });
}

// ---------------------------------------------------------------------------
// Setup checklist (roadmap L7): derived from existing settings, read-only
// ---------------------------------------------------------------------------

export type SetupChecklistStatus = "done" | "todo" | "unknown";
export type SetupChecklistKey =
  | "academy_profile"
  | "branding"
  | "billing_rules"
  | "stripe_connect"
  | "session_types"
  | "classes"
  | "staff"
  | "waiver"
  | "public_page";

export interface SetupChecklistItem {
  key: SetupChecklistKey;
  label: string;
  detail: string;
  status: SetupChecklistStatus;
  href: string;
  /** The step lives on an owner-only settings panel (billing rules, Stripe). */
  owner_only: boolean;
}

export interface SetupChecklist {
  items: SetupChecklistItem[];
  done_count: number;
  total: number;
  complete: boolean;
}

export function getAdminSetupChecklist(): Promise<SetupChecklist> {
  return apiFetch<SetupChecklist>("/admin/setup-checklist", { method: "GET" });
}

// ---------------------------------------------------------------------------
// Pause requests / audit / dues / reports
// ---------------------------------------------------------------------------

export function listAdminPauseRequests(): Promise<AdminPauseRequestList> {
  return apiFetch<AdminPauseRequestList>("/admin/pause-requests", { method: "GET" });
}

export function approvePauseRequest(pauseRequestId: string): Promise<AdminPauseRequestView> {
  return apiFetch<AdminPauseRequestView>(`/admin/pause-requests/${pauseRequestId}/approve`, {
    method: "POST",
  });
}

export function declinePauseRequest(pauseRequestId: string): Promise<AdminPauseRequestView> {
  return apiFetch<AdminPauseRequestView>(`/admin/pause-requests/${pauseRequestId}/decline`, {
    method: "POST",
  });
}

// ---------------------------------------------------------------------------
// Self-service policy + request queues (absences, makeups, trials, cancellations)
// ---------------------------------------------------------------------------

export interface SelfServicePolicyView {
  absence_notice_min_hours: number;
  makeup_expiry_days: number;
  makeup_requires_notice: boolean;
  cancellation_minimum_notice_days: number;
  cancellation_fee_cents: number;
  cancellation_effective_timing: "immediate" | "end_of_period";
  // "What parents can do in the app" (Settings overhaul Phase 1 Lane C).
  // Free trial requests reuse the Public page "Accept free trial requests"
  // toggle instead of a duplicate switch here.
  can_report_absence: boolean;
  can_request_makeup: boolean;
  can_request_pause: boolean;
  can_request_cancel: boolean;
  can_claim_waitlist_offer: boolean;
  payment_instructions: string;
  //: Academy-level fallback for a class's welcome-email "Absences and
  //: make-ups" text (Settings overhaul Phase 3 PR 10). Used only when the
  //: class leaves its own field empty.
  welcome_email_absence_policy_default: string;
  // Parent drop-off check-in (off by default) and its window around class start.
  dropoff_checkin_enabled: boolean;
  dropoff_checkin_opens_minutes_before: number;
  dropoff_checkin_closes_minutes_after: number;
}

/**
 * Only the fields that changed. The cancellation fee and notice are shared
 * with Billing rules, and re-sending a stale copy of them reverted the
 * owner's edit (money audit X5); changing them is owner-only and audited.
 */
export type UpdateSelfServicePolicyRequest = Partial<SelfServicePolicyView>;

export interface AbsenceNoticeAdminRow {
  notice_id: string;
  student_id: string;
  occurrence_id: string;
  session_id: string;
  submitted_by: string;
  submitted_at: string;
  notice_window_met: boolean;
  student_full_name: string | null;
  /** True when an admin recorded the notice on the parent's behalf (#616). */
  recorded_by_admin?: boolean;
  /** #860: which class on which date was missed. Null if it no longer resolves. */
  occurrence_session_title?: string | null;
  occurrence_start_at?: string | null;
}

export interface AbsencesAdminResponse {
  absences: AbsenceNoticeAdminRow[];
}

export interface RecordAbsenceNoticeBody {
  student_id: string;
  occurrence_id: string;
  /** Whether the notice counts as on-time for make-up eligibility (default true). */
  counts_toward_makeup?: boolean;
}

export type SelfServiceRequestStatus = "pending" | "approved" | "denied" | "expired" | "converted";

export interface MakeupRequestAdminRow {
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
  student_full_name: string | null;
  /**
   * Issue #841: the class name and start instant behind each occurrence id, so
   * the queue renders words and academy-local dates. Null when the occurrence
   * no longer resolves — the UI then falls back to the id rather than a blank.
   */
  missed_session_id?: string | null;
  missed_session_title?: string | null;
  missed_start_at?: string | null;
  requested_target_session_id?: string | null;
  requested_target_session_title?: string | null;
  requested_target_start_at?: string | null;
  approved_target_session_id?: string | null;
  approved_target_session_title?: string | null;
  approved_target_start_at?: string | null;
}

export interface MakeupRequestsAdminResponse {
  makeups: MakeupRequestAdminRow[];
}

export interface ApproveMakeupRequestBody {
  target_occurrence_id: string;
}

export interface DenyMakeupRequestBody {
  reason: string;
}

export interface TrialRequestAdminRow {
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
  /** Issue #841: see MakeupRequestAdminRow — names and instants, not ids. */
  requested_session_title?: string | null;
  assigned_occurrence_start_at?: string | null;
  /** Null for a prospective child, who has `prospective_child_name` instead. */
  student_full_name?: string | null;
  /** People CRM L3a: Came / Didn't come, set once the trial is `completed`. */
  outcome?: "came" | "no_show" | null;
  outcome_by?: string | null;
  outcome_at?: string | null;
  /** L9: a website guest's trial (no account): CRM contact, parent name and player age. */
  contact_id?: string | null;
  guest_name?: string | null;
  guest_age?: string | null;
}

export interface TrialRequestsAdminResponse {
  trials: TrialRequestAdminRow[];
}

export interface ApproveTrialRequestBody {
  occurrence_id: string;
}

export interface DenyTrialRequestBody {
  reason: string;
}

export interface SelfCancellationAdminRow {
  enrollment_id: string;
  student_id: string;
  session_id: string;
  cancellation_reason: string | null;
  cancellation_policy_snapshot: Record<string, unknown> | null;
  cancelled_at: string | null;
  student_full_name: string | null;
  session_title: string | null;
}

export interface SelfCancellationsAdminResponse {
  cancellations: SelfCancellationAdminRow[];
}

export function getSelfServicePolicy(): Promise<SelfServicePolicyView> {
  return apiFetch<SelfServicePolicyView>("/admin/self-service/policy", { method: "GET" });
}

export function updateSelfServicePolicy(
  payload: UpdateSelfServicePolicyRequest,
): Promise<SelfServicePolicyView> {
  return apiFetch<SelfServicePolicyView>("/admin/self-service/policy", {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

export function listAdminAbsences(): Promise<AbsencesAdminResponse> {
  return apiFetch<AbsencesAdminResponse>("/admin/self-service/absences", { method: "GET" });
}

/**
 * Record an absence notice on a parent's behalf (#616). Past class dates are
 * allowed; a second notice for the same student + date is a 409. No email is sent.
 */
export function recordAdminAbsence(payload: RecordAbsenceNoticeBody): Promise<AbsenceNoticeAdminRow> {
  return apiFetch<AbsenceNoticeAdminRow>("/admin/self-service/absences", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function listAdminMakeups(status?: string): Promise<MakeupRequestsAdminResponse> {
  const q = status ? `?status=${encodeURIComponent(status)}` : "";
  return apiFetch<MakeupRequestsAdminResponse>(`/admin/self-service/makeups${q}`, {
    method: "GET",
  });
}

export function approveMakeup(
  requestId: string,
  payload: ApproveMakeupRequestBody,
): Promise<MakeupRequestAdminRow> {
  return apiFetch<MakeupRequestAdminRow>(
    `/admin/self-service/makeups/${encodeURIComponent(requestId)}/approve`,
    { method: "POST", body: JSON.stringify(payload) },
  );
}

export function denyMakeup(
  requestId: string,
  payload: DenyMakeupRequestBody,
): Promise<MakeupRequestAdminRow> {
  return apiFetch<MakeupRequestAdminRow>(
    `/admin/self-service/makeups/${encodeURIComponent(requestId)}/deny`,
    { method: "POST", body: JSON.stringify(payload) },
  );
}

export function listAdminTrials(status?: string): Promise<TrialRequestsAdminResponse> {
  const q = status ? `?status=${encodeURIComponent(status)}` : "";
  return apiFetch<TrialRequestsAdminResponse>(`/admin/self-service/trials${q}`, {
    method: "GET",
  });
}

export function approveTrial(
  requestId: string,
  payload: ApproveTrialRequestBody,
): Promise<TrialRequestAdminRow> {
  return apiFetch<TrialRequestAdminRow>(
    `/admin/self-service/trials/${encodeURIComponent(requestId)}/approve`,
    { method: "POST", body: JSON.stringify(payload) },
  );
}

export function denyTrial(
  requestId: string,
  payload: DenyTrialRequestBody,
): Promise<TrialRequestAdminRow> {
  return apiFetch<TrialRequestAdminRow>(
    `/admin/self-service/trials/${encodeURIComponent(requestId)}/deny`,
    { method: "POST", body: JSON.stringify(payload) },
  );
}

/** L9: cancel one approved website guest booking; it returns to pending. */
export function cancelGuestTrialBooking(requestId: string): Promise<void> {
  return apiFetch<void>(
    `/admin/self-service/trials/${encodeURIComponent(requestId)}/cancel-booking`,
    { method: "POST" },
  );
}

/** People CRM L3a: record Came / Didn't come on an approved trial. */
export function recordTrialOutcome(
  requestId: string,
  outcome: "came" | "no_show",
): Promise<TrialRequestAdminRow> {
  return apiFetch<TrialRequestAdminRow>(
    `/admin/self-service/trials/${encodeURIComponent(requestId)}/outcome`,
    { method: "POST", body: JSON.stringify({ outcome }) },
  );
}

export function listAdminCancellations(): Promise<SelfCancellationsAdminResponse> {
  return apiFetch<SelfCancellationsAdminResponse>("/admin/self-service/cancellations", {
    method: "GET",
  });
}

export function listAuditLogs(
  actorType?: AdminAuditActorType | null,
  cursor?: string | null,
): Promise<AdminAuditLogList> {
  const params = new URLSearchParams();
  if (actorType) params.set("actor_type", actorType);
  if (cursor) params.set("cursor", cursor);
  const query = params.toString();
  return apiFetch<AdminAuditLogList>(`/admin/audit-logs${query ? `?${query}` : ""}`, { method: "GET" });
}

export function sendDuesReminders(payload: { parent_ids?: string[] } = {}): Promise<SendDuesRemindersResponse> {
  return apiFetch<SendDuesRemindersResponse>("/admin/dues-reminders", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export interface AdminTuitionDiscountCategorySummary {
  category: string;
  discount_cents: number;
}

export interface AdminTuitionDiscountSummaryResponse {
  period: string;
  gross_tuition_cents: number;
  discount_cents: number;
  net_tuition_cents: number;
  by_category: AdminTuitionDiscountCategorySummary[];
}

export function getTuitionDiscountSummary(period: string): Promise<AdminTuitionDiscountSummaryResponse> {
  return apiFetch<AdminTuitionDiscountSummaryResponse>(
    `/admin/finance/tuition-discounts?period=${encodeURIComponent(period)}`,
    { method: "GET" },
  );
}

/**
 * `GET /admin/reports/month-close` — the Month close view.
 *
 * Field names mirror `AdminMonthCloseView` in
 * `backend/v2/interfaces/admin/month_close_views.py` (month close spec §4.2).
 * Owner only: an admin without the owner scope gets a 404, never a 403.
 */
export type MonthCloseOddCode =
  | "invoice_without_enrollment"
  | "paused_family_invoiced"
  | "autopay_no_card"
  | "autopay_on_dead_enrollment";

export interface AdminMonthCloseTally {
  count: number;
  cents: number;
}

export interface AdminMonthCloseOddItem {
  kind: "family" | "invoice";
  id: string;
  label: string;
  href: string;
}

export interface AdminMonthCloseOdd {
  code: MonthCloseOddCode;
  label: string;
  /** The true count; `items` is capped at 20 so the page can say "showing 20 of N". */
  count: number;
  items: AdminMonthCloseOddItem[];
}

export interface AdminMonthCloseView {
  generated_at: string;
  timezone: string;
  period: string;
  invoices: {
    generated: number;
    emailed: number;
    autopay_notices: number;
    not_sent: number;
    voided: number;
    voided_cents: number;
    void_reasons: { reason: string; count: number }[];
  };
  money: {
    billed_cents: number;
    collected_cents: number;
    outstanding_cents: number;
    /** Null, never 0, when nothing was billed — the page renders "—". */
    collection_rate: number | null;
    /** The Stripe-paid share of `collected_cents` (Phase 2 A1). */
    stripe_collected_cents: number;
    /**
     * The CourtMastr processing markup: current bps and the ESTIMATED fee on
     * the Stripe share. Both null, never 0, when the rate could not be read
     * (`platform_fee_unavailable` in `warnings`).
     */
    platform_fee_bps: number | null;
    platform_fee_cents: number | null;
    /** True when rows without a recorded fee were estimated from the current rate. */
    platform_fee_estimated: boolean;
  };
  autopay_run: {
    charge_on: string | null;
    charge_on_varies: boolean;
    has_run: boolean;
    scheduled: AdminMonthCloseTally;
    succeeded: AdminMonthCloseTally;
    failed: AdminMonthCloseTally;
    pending: AdminMonthCloseTally;
  };
  odd: AdminMonthCloseOdd[];
  /** Null when the discount query was unavailable (see `warnings`). */
  tuition_discounts: {
    gross_cents: number;
    discount_cents: number;
    net_cents: number;
    by_category: { category: string; amount_cents: number }[];
  } | null;
  warnings: string[];
}

export function getAdminMonthClose(period?: string): Promise<AdminMonthCloseView> {
  const query = period ? `?period=${encodeURIComponent(period)}` : "";
  return apiFetch<AdminMonthCloseView>(`/admin/reports/month-close${query}`, { method: "GET" });
}

export function exportAdminReportCsv(reportName: string, period?: string): Promise<string> {
  const query = period ? `?period=${encodeURIComponent(period)}` : "";
  return apiFetch<string>(`/admin/reports/${encodeURIComponent(reportName)}.csv${query}`, {
    method: "GET",
  });
}

export interface AdminRefundRow {
  refund_at: string | null;
  invoice_id: string | null;
  invoice_number: string | null;
  payment_id: string | null;
  parent_id: string | null;
  student_id: string | null;
  amount_cents: number;
  reason: string | null;
  actor_id: string | null;
}

export interface AdminCreditRow {
  credit_id: string;
  created_at: string | null;
  parent_id: string | null;
  student_id: string | null;
  invoice_id: string | null;
  type: string | null;
  status: string | null;
  amount_cents: number;
  remaining_amount_cents: number;
  reason: string | null;
}

export interface AdminRefundsReportResponse {
  period: string;
  total_refunded_cents: number;
  refund_count: number;
  refunds: AdminRefundRow[];
  total_credit_cents: number;
  credit_count: number;
  credits: AdminCreditRow[];
}

export interface AdminRevenueCategoryRow {
  category: string;
  category_label: string | null;
  amount_cents: number;
}

export interface AdminRevenueByCategoryResponse {
  period: string;
  total_allocated_cents: number;
  unapplied_cents: number;
  rows: AdminRevenueCategoryRow[];
}

export interface AdminDepositSlipMethodRow {
  method: string;
  amount_cents: number;
  count: number;
}

export interface AdminDepositSlipDayRow {
  date: string;
  total_cents: number;
  count: number;
  methods: AdminDepositSlipMethodRow[];
}

export interface AdminDepositSlipResponse {
  period: string;
  total_cents: number;
  count: number;
  days: AdminDepositSlipDayRow[];
}

export function getAdminRefundsReport(period: string): Promise<AdminRefundsReportResponse> {
  return apiFetch<AdminRefundsReportResponse>(
    `/admin/reports/refunds?period=${encodeURIComponent(period)}`,
    { method: "GET" },
  );
}

export function getAdminRevenueByCategory(
  period: string,
): Promise<AdminRevenueByCategoryResponse> {
  return apiFetch<AdminRevenueByCategoryResponse>(
    `/admin/reports/revenue-by-category?period=${encodeURIComponent(period)}`,
    { method: "GET" },
  );
}

export function getAdminDepositSlip(period: string): Promise<AdminDepositSlipResponse> {
  return apiFetch<AdminDepositSlipResponse>(
    `/admin/reports/deposit-slip?period=${encodeURIComponent(period)}`,
    { method: "GET" },
  );
}

// ---------------------------------------------------------------------------
// Settings
// ---------------------------------------------------------------------------

export function getAdminAcademy(): Promise<AdminAcademyView> {
  return apiFetch<AdminAcademyView>("/admin/academy", { method: "GET" });
}

export function updateAdminAcademy(
  payload: UpdateAdminAcademyRequest
): Promise<AdminAcademyView> {
  return apiFetch<AdminAcademyView>("/admin/academy", {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export type AdminMediaPurpose = "logo" | "hero" | "gallery" | "coach";

export interface AdminAcademyMediaView {
  /** Set for a logo only. */
  logo_url: string | null;
  /** The stored image's public URL, for every purpose. */
  url: string;
  purpose: AdminMediaPurpose;
}

/**
 * Upload a logo (PNG or JPEG, up to 2 MB). Returns the stored image's URL;
 * the caller saves it with `updateAdminAcademy({ logo_url })` like any other
 * field (single writer).
 */
export function uploadAdminAcademyLogo(
  file: File,
): Promise<AdminAcademyMediaView & { logo_url: string }> {
  const body = new FormData();
  body.append("file", file);
  return apiFetch<AdminAcademyMediaView & { logo_url: string }>("/admin/academy/media", {
    method: "POST",
    body,
  });
}

/**
 * Upload a landing-page photo (PNG or JPEG, up to 5 MB): `hero`, `gallery`
 * or `coach`. A gallery photo may show children, so it is refused unless
 * `consent` is true (parents or guardians agreed). The caller saves the URL
 * with `updateAdminPublicPageSettings` (single writer).
 */
export function uploadAdminAcademyPhoto(
  file: File,
  purpose: Exclude<AdminMediaPurpose, "logo">,
  options: { consent?: boolean } = {},
): Promise<AdminAcademyMediaView> {
  const body = new FormData();
  body.append("file", file);
  body.append("purpose", purpose);
  if (options.consent) body.append("consent", "true");
  return apiFetch<AdminAcademyMediaView>("/admin/academy/media", { method: "POST", body });
}

export function getAdminNotifications(): Promise<AdminNotificationsView> {
  return apiFetch<AdminNotificationsView>("/admin/academy/notifications", { method: "GET" });
}

export function updateAdminNotifications(
  payload: UpdateAdminNotificationsRequest
): Promise<AdminNotificationsView> {
  return apiFetch<AdminNotificationsView>("/admin/academy/notifications", {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function sendCoachDigestTest(
  payload: CoachDigestTestSendRequest
): Promise<CoachDigestTestSendResponse> {
  return apiFetch<CoachDigestTestSendResponse>("/admin/comms/digests/test-send", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function getCoachDigestLog(limit = 20): Promise<CoachDigestLogView> {
  return apiFetch<CoachDigestLogView>(`/admin/comms/digests/log?limit=${limit}`, {
    method: "GET",
  });
}

/** L11: suppressed addresses and failed campaign sends, this academy's people only. */
export type DeliveryProblemsView = components["schemas"]["DeliveryProblemsView"];

export function getDeliveryProblems(): Promise<DeliveryProblemsView> {
  return apiFetch<DeliveryProblemsView>("/admin/comms/delivery-problems", { method: "GET" });
}

/** AI usage meter (plan 2026-11-04 Phase 2, slice A3): this month's drafts against the plan's cap. */
export interface AiUsage {
  used: number;
  cap: number;
  tier: "free" | "growth";
  /** Free tier at or past its cap: a soft prompt to upgrade, never a hard stop. */
  upgrade_suggested: boolean;
  /** YYYY-MM, UTC. */
  month: string;
}

export function getAdminAiUsage(): Promise<AiUsage> {
  return apiFetch<AiUsage>("/admin/ai/usage", { method: "GET" });
}

export function getAdminGateway(): Promise<AdminGatewayView> {
  return apiFetch<AdminGatewayView>("/admin/academy/gateway", { method: "GET" });
}

export interface AdminPaymentMethodsView {
  manual_methods: string[];
}

/** The offline methods the payment dialogs offer (owner, admin, billing staff). */
export function getAdminPaymentMethods(): Promise<AdminPaymentMethodsView> {
  return apiFetch<AdminPaymentMethodsView>("/admin/academy/payment-methods", { method: "GET" });
}

/** Owner only, audited. At least one of the six known methods. */
export function updateAdminPaymentMethods(payload: {
  manual_methods: string[];
  reason?: string | null;
}): Promise<AdminPaymentMethodsView> {
  return apiFetch<AdminPaymentMethodsView>("/admin/academy/payment-methods", {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

export interface AdminGatewayConnectLinkView {
  url: string;
}

export function startStripeConnect(): Promise<AdminGatewayConnectLinkView> {
  return apiFetch<AdminGatewayConnectLinkView>(
    "/admin/academy/gateway/stripe/connect-link",
    { method: "POST" },
  );
}

export function disconnectStripe(): Promise<void> {
  return apiFetch<void>("/admin/academy/gateway/stripe/connect", { method: "DELETE" });
}

export interface AdminPlanSummary {
  code: string;
  display_name: string;
  monthly_price_cents: number;
  features: string[];
}

/** What the academy pays CourtMastr (owner only). `plan` null = free core operations. */
export interface AdminPlanOverview {
  plan: AdminPlanSummary | null;
  subscription: {
    billing_status: string;
    cancel_at_period_end: boolean;
    current_period_end: string | null;
  } | null;
  growth: AdminPlanSummary | null;
  checkout_available: boolean;
}

export function getAdminPlan(): Promise<AdminPlanOverview> {
  return apiFetch<AdminPlanOverview>("/admin/billing/plan", { method: "GET" });
}

/** Owner only. Stripe Billing Checkout for the Growth plan; redirect to `url`. */
export function startGrowthCheckout(): Promise<{ url: string }> {
  return apiFetch<{ url: string }>("/admin/billing/plan/checkout", { method: "POST" });
}

export interface CreateAdminUserRequest {
  role: AdminUserRole;
  display_name: string;
  email: string;
  phone: string | null;
  reason: string;
}

export function createAdminUser(payload: CreateAdminUserRequest): Promise<AdminUserDetail> {
  return apiFetch<AdminUserDetail>("/admin/users", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

/**
 * UIM6 (#449) — bulk parent invites.
 *
 * Mirrors `BulkInviteRequest`/`BulkInviteResponse` in
 * `backend/v2/interfaces/admin/views.py`. The role is hardcoded to `parent`
 * server-side, so the payload carries no role. Partial success is normal: the
 * call returns 200 with per-row `created` / `skipped` / `failed` statuses.
 */
export interface BulkInviteUserRequest {
  email: string;
  display_name: string;
}

export interface BulkInviteRequest {
  users: BulkInviteUserRequest[];
  reason?: string;
}

export interface BulkInviteResultItem {
  email: string;
  status: "created" | "skipped" | "failed";
  user_id: string | null;
  detail: string | null;
}

export interface BulkInviteResponse {
  created: number;
  skipped: number;
  failed: number;
  results: BulkInviteResultItem[];
}

export function bulkInviteParents(payload: BulkInviteRequest): Promise<BulkInviteResponse> {
  return apiFetch<BulkInviteResponse>("/admin/users/bulk-invite", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export interface AdminSessionTypeView {
  session_type_id: string;
  name: string;
  description: string | null;
  price_cents: number;
  billing_period: "monthly" | "per_session";
  overage_rate_cents: number | null;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

export interface AdminSessionTypeList {
  session_types: AdminSessionTypeView[];
}

export type AdminBillingEnrollmentStatus =
  | "active"
  | "paused"
  | "cancelled"
  | "transferred_out";

export interface AdminBillingEnrollmentView {
  enrollment_id: string;
  student_id: string;
  parent_id: string;
  session_type_id: string;
  stripe_subscription_id: string | null;
  billing_start_date: string;
  status: AdminBillingEnrollmentStatus;
  override_price_cents: number | null;
  enrolled_at: string;
  updated_at: string;
}

export interface AdminBillingEnrollmentList {
  enrollments: AdminBillingEnrollmentView[];
}

export interface AdminSessionTypeProrationView {
  credit_cents: number;
  charge_cents: number;
  net_cents: number;
  remaining_days: number;
  total_days: number;
  proration_ratio: string;
  from_session_type_id: string | null;
  to_session_type_id: string;
  policy_version: string;
}

export interface MoveBillingEnrollmentRequest {
  to_session_type_id: string;
  move_date: string;
  period_start: string;
  period_end: string;
  reason?: string | null;
}

export interface MoveBillingEnrollmentResponse {
  enrollment: AdminBillingEnrollmentView;
  proration: AdminSessionTypeProrationView;
  stripe_invoice_id: string | null;
}

export function listAdminSessionTypes(): Promise<AdminSessionTypeList> {
  return apiFetch<AdminSessionTypeList>("/admin/session-types", { method: "GET" });
}

export function listAdminBillingEnrollments(params: {
  studentId?: string;
  parentId?: string;
}): Promise<AdminBillingEnrollmentList> {
  const query = new URLSearchParams();
  if (params.studentId) query.set("student_id", params.studentId);
  if (params.parentId) query.set("parent_id", params.parentId);
  const suffix = query.toString() ? `?${query.toString()}` : "";
  return apiFetch<AdminBillingEnrollmentList>(`/admin/billing-enrollments${suffix}`, {
    method: "GET",
  });
}

export function moveAdminBillingEnrollment(
  enrollmentId: string,
  payload: MoveBillingEnrollmentRequest,
): Promise<MoveBillingEnrollmentResponse> {
  return apiFetch<MoveBillingEnrollmentResponse>(
    `/admin/billing-enrollments/${encodeURIComponent(enrollmentId)}/move`,
    { method: "POST", body: JSON.stringify(payload) },
  );
}

export function overrideAdminBillingEnrollmentPrice(
  enrollmentId: string,
  overridePriceCents: number | null,
): Promise<AdminBillingEnrollmentView> {
  return apiFetch<AdminBillingEnrollmentView>(
    `/admin/billing-enrollments/${encodeURIComponent(enrollmentId)}/override`,
    {
      method: "POST",
      body: JSON.stringify({ override_price_cents: overridePriceCents }),
    },
  );
}

// ---------------------------------------------------------------------------
// Public page (Lane B5): academy settings, programs, per-class public fields
// ---------------------------------------------------------------------------

export type PublicPricePeriod = "month" | "class" | "term";
export type PublicCoachDisplay = "full_name" | "first_name" | "hidden";

/** A gallery photo. Who confirmed consent, and when, stays on the server. */
export interface AdminGalleryPhoto {
  url: string;
  caption: string;
  /** Must be true: parents or guardians of anyone shown agreed. */
  consent_confirmed: boolean;
}

export interface AdminCoachProfile {
  coach_id: string;
  photo_url: string | null;
  bio: string;
  shown: boolean;
}

export interface AdminFaq {
  question: string;
  answer: string;
}

export interface AdminPublicPageSettingsView {
  published: boolean;
  show_price: boolean;
  show_availability: boolean;
  price_period_default: PublicPricePeriod;
  trials_open: boolean;
  privacy_notice_url: string | null;
  // Landing-page content (Settings overhaul Phase 6). Optional so older
  // fixtures compile; the server always sends them.
  hero_photo_url?: string | null;
  about_text?: string;
  highlights?: string[];
  gallery?: AdminGalleryPhoto[];
  coach_profiles?: AdminCoachProfile[];
  /** Empty = the public page uses its standard questions. */
  faqs?: AdminFaq[];
  /** Look of the public page; "floodlit" is the original. */
  theme: "floodlit" | "daylight" | "showcase";
  /** "Only N seats left" shows at or below this many seats (0 hides it, max 20). */
  seats_left_threshold: number;
  /** L9: families may book a trial date themselves. Optional for older fixtures. */
  self_book_trials?: boolean;
  /** Listed in the CourtMastr app's academy directory. Owner only to change. */
  directory_listed?: boolean;
  /** L9: website guests per class date (1 to 5). */
  trial_guest_cap?: number;
  /** `https://<host>/` of the academy's own domain; null when none is on record. Read-only. */
  public_url: string | null;
}

export type UpdateAdminPublicPageSettingsRequest = Partial<
  Omit<AdminPublicPageSettingsView, "public_url">
>;

export interface AdminAgeBand {
  min_age: number | null;
  max_age: number | null;
}

export interface AdminProgramView {
  program_id: string;
  name: string;
  public_description: string | null;
  level: string | null;
  age_band: AdminAgeBand | null;
  sort_order: number;
  archived: boolean;
  created_at: string;
  updated_at: string;
}

/** A waiver that still asks an archived program's families to sign. */
export interface AdminAssignedWaiver {
  waiver_template_id: string;
  title: string;
}

/** The archive response: archiving is never blocked by assigned waivers, only warned about. */
export interface AdminArchivedProgramView extends AdminProgramView {
  assigned_waivers?: AdminAssignedWaiver[];
  warning?: string | null;
}

export interface AdminClassPublicProfileView {
  session_id: string;
  title: string | null;
  status: string | null;
  program_id: string | null;
  published: boolean;
  /** null = the academy's default price period. */
  price_period: PublicPricePeriod | null;
  coach_display: PublicCoachDisplay;
  public_description: string | null;
  level: string | null;
  age_band: AdminAgeBand | null;
}

export interface UpdateAdminClassPublicFieldsRequest {
  published?: boolean;
  price_period?: PublicPricePeriod | null;
  coach_display?: PublicCoachDisplay;
}

export function getAdminPublicPageSettings(): Promise<AdminPublicPageSettingsView> {
  return apiFetch<AdminPublicPageSettingsView>("/admin/academy/public-page", { method: "GET" });
}

export function updateAdminPublicPageSettings(
  payload: UpdateAdminPublicPageSettingsRequest
): Promise<AdminPublicPageSettingsView> {
  return apiFetch<AdminPublicPageSettingsView>("/admin/academy/public-page", {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function listAdminPrograms(
  options: { includeArchived?: boolean } = {}
): Promise<{ programs: AdminProgramView[] }> {
  const path = options.includeArchived ? "/admin/programs?include_archived=true" : "/admin/programs";
  return apiFetch<{ programs: AdminProgramView[] }>(path, { method: "GET" });
}

export function createAdminProgram(payload: { name: string }): Promise<AdminProgramView> {
  return apiFetch<AdminProgramView>("/admin/programs", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function renameAdminProgram(programId: string, name: string): Promise<AdminProgramView> {
  return apiFetch<AdminProgramView>(`/admin/programs/${encodeURIComponent(programId)}`, {
    method: "PATCH",
    body: JSON.stringify({ name }),
  });
}

export function archiveAdminProgram(programId: string): Promise<AdminArchivedProgramView> {
  return apiFetch<AdminArchivedProgramView>(`/admin/programs/${encodeURIComponent(programId)}/archive`, {
    method: "POST",
  });
}

export function listAdminClassPublicProfiles(): Promise<{
  classes: AdminClassPublicProfileView[];
}> {
  return apiFetch<{ classes: AdminClassPublicProfileView[] }>("/admin/class-public-profiles", {
    method: "GET",
  });
}

export function assignAdminClassProgram(
  sessionId: string,
  programId: string | null
): Promise<AdminClassPublicProfileView> {
  return apiFetch<AdminClassPublicProfileView>(
    `/admin/sessions/${encodeURIComponent(sessionId)}/program`,
    { method: "PUT", body: JSON.stringify({ program_id: programId }) }
  );
}

export function updateAdminClassPublicFields(
  sessionId: string,
  payload: UpdateAdminClassPublicFieldsRequest
): Promise<AdminClassPublicProfileView> {
  return apiFetch<AdminClassPublicProfileView>(
    `/admin/sessions/${encodeURIComponent(sessionId)}/public-fields`,
    { method: "PATCH", body: JSON.stringify(payload) }
  );
}

/** B6: the owner's standing approval of AI-personalised win-back wording (owner-only, 404 otherwise). */
export function getAdminAiWinBackPersonalised(): Promise<{ enabled: boolean }> {
  return apiFetch<{ enabled: boolean }>("/admin/ai/win-back-personalised", { method: "GET" });
}

export function updateAdminAiWinBackPersonalised(enabled: boolean): Promise<{ enabled: boolean }> {
  return apiFetch<{ enabled: boolean }>("/admin/ai/win-back-personalised", {
    method: "PUT",
    body: JSON.stringify({ enabled }),
  });
}

/** L13: the owner's AI limits (owner-only, 404 otherwise). */
export interface AdminAiControlsView {
  monthly_call_cap: number;
  /** feature -> calls per day; an absent feature has no daily limit. */
  daily_call_caps: Record<string, number>;
  coach_review_narratives: boolean;
  features: string[];
}

export type UpdateAdminAiControlsRequest = Omit<AdminAiControlsView, "features">;

export function getAdminAiControls(): Promise<AdminAiControlsView> {
  return apiFetch<AdminAiControlsView>("/admin/ai/controls", { method: "GET" });
}

export function updateAdminAiControls(
  payload: UpdateAdminAiControlsRequest
): Promise<AdminAiControlsView> {
  return apiFetch<AdminAiControlsView>("/admin/ai/controls", {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

/** B1: whether AI drafting is on for this academy (V2_AI_ENABLED + key). */
export function fetchAdminAiStatus(): Promise<{ enabled: boolean }> {
  return apiFetch<{ enabled: boolean }>("/admin/ai/status", { method: "GET" });
}

/**
 * `POST /admin/reports/month-close/narrative?period=YYYY-MM` (B5, owner-only, paid).
 * Mirrors `MonthCloseNarrative` in
 * `backend/v2/contexts/ai/application/use_cases/narrate_month_close.py`.
 */
export interface AdminMonthCloseNarrative {
  summary: string;
  fix_first: { text: string; href: string }[];
  prompt_version: string;
  generated_at: string;
}

export function postAdminMonthCloseNarrative(period: string): Promise<AdminMonthCloseNarrative> {
  return apiFetch<AdminMonthCloseNarrative>(
    `/admin/reports/month-close/narrative?period=${encodeURIComponent(period)}`,
    { method: "POST" },
  );
}

/**
 * Lead nurture sequence (AI strategy Phase 3 C1): day 2, 7 and 21 emails to
 * consented leads, off by default. Shapes are the backend's
 * (`interfaces/admin/nurture_routes.py`), taken from the generated contract.
 */
export type NurtureSequenceView = components["schemas"]["NurtureSequenceView"];
export type NurtureStepInput = components["schemas"]["NurtureStepBody"];
export type NurturePreview = components["schemas"]["NurturePreviewView"];

export function getAdminNurtureSequence(): Promise<NurtureSequenceView> {
  return apiFetch<NurtureSequenceView>("/admin/crm/nurture-sequence", { method: "GET" });
}

export function updateAdminNurtureSequence(payload: {
  enabled: boolean;
  steps: NurtureStepInput[];
}): Promise<NurtureSequenceView> {
  return apiFetch<NurtureSequenceView>("/admin/crm/nurture-sequence", {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

export function previewAdminNurtureStep(step: NurtureStepInput): Promise<NurturePreview> {
  return apiFetch<NurturePreview>("/admin/crm/nurture-sequence/preview", {
    method: "POST",
    body: JSON.stringify(step),
  });
}

/** The last month the academy calls final ("YYYY-MM"), or null (never published). */
export interface SchedulePublishView {
  published_through: string | null;
}

export function getSchedulePublish(): Promise<SchedulePublishView> {
  return apiFetch<SchedulePublishView>("/admin/schedule/publish", { method: "GET" });
}

export function setSchedulePublish(publishedThrough: string | null): Promise<SchedulePublishView> {
  return apiFetch<SchedulePublishView>("/admin/schedule/publish", {
    method: "PUT",
    body: JSON.stringify({ published_through: publishedThrough }),
  });
}

/** The Month dates AI helper's suggestion; nothing is saved until the admin calls the dates off. */
export interface NoClassSuggestion {
  no_class: { date: string; reason: string }[];
  notes: string;
  prompt_version: string;
}

export function suggestNoClassDates(input: { text: string; classDates: string[] }): Promise<NoClassSuggestion> {
  return apiFetch<NoClassSuggestion>("/admin/schedule/suggest-no-class-dates", {
    method: "POST",
    body: JSON.stringify({ text: input.text, class_dates: input.classDates }),
    dedup: false,
  });
}

// ---------------------------------------------------------------------------
// Today (S63/S64): today's classes and rosters, plus the never-cached health read
// ---------------------------------------------------------------------------

export type AdminToday = components["schemas"]["AdminToday"];
export type AdminTodayClass = components["schemas"]["TodayClass"];
export type AdminTodayRosterRow = components["schemas"]["TodayRosterRow"];
export type AdminRosterHealth = components["schemas"]["AdminRosterHealthResponse"];
export type AdminChildHealth = components["schemas"]["AdminChildHealthView"];

export function getAdminToday(date?: string): Promise<AdminToday> {
  const query = date ? `?date=${encodeURIComponent(date)}` : "";
  return apiFetch<AdminToday>(`/admin/today${query}`, { method: "GET" });
}

/** Health notes (D-14): never cached by the browser, the SW or the persister. */
export function getAdminTodayRosterHealth(occurrenceId: string): Promise<AdminRosterHealth> {
  return apiFetch<AdminRosterHealth>(
    `/admin/today/roster-health?occurrence_id=${encodeURIComponent(occurrenceId)}`,
    { method: "GET", cache: "no-store" },
  );
}

export type AdminPhoneMatch = components["schemas"]["PhoneMatch"];

/** S65: this academy's parents whose phone contains `digits` (4 or more). */
export function searchParentsByPhone(digits: string): Promise<{ matches: AdminPhoneMatch[] }> {
  return apiFetch<{ matches: AdminPhoneMatch[] }>(
    `/admin/phone-search?phone=${encodeURIComponent(digits)}`,
    { method: "GET" },
  );
}

// --- S66: "Coach is sick" cover flow ---------------------------------------

export type CoverOptionsResponse = components["schemas"]["CoverOptionsResponse"];
export type CoverOptions = components["schemas"]["CoverOptionsView"];
export type CoverDate = components["schemas"]["CoverDateView"];
export type AssignCoverResponse = components["schemas"]["AssignCoverResponse"];

/** A coach's class dates in the next two weeks. */
export function getCoachCoverDates(coachId: string): Promise<CoverOptionsResponse> {
  return apiFetch<CoverOptionsResponse>(
    `/admin/coach-cover/options?coach_id=${encodeURIComponent(coachId)}`,
    { method: "GET" },
  );
}

/** Who is free or busy for each class date, and the families on it. */
export function getCoverOptions(occurrenceIds: string[]): Promise<CoverOptionsResponse> {
  return apiFetch<CoverOptionsResponse>(
    `/admin/coach-cover/options?occurrence_ids=${encodeURIComponent(occurrenceIds.join(","))}`,
    { method: "GET" },
  );
}

/** Each family's credit if the date were cancelled; the server writes nothing. */
export function getCancelPreview(occurrenceId: string): Promise<CreditMissedClassResponse> {
  return apiFetch<CreditMissedClassResponse>(
    `/admin/session-occurrences/${encodeURIComponent(occurrenceId)}/cancel-preview`,
    { method: "GET" },
  );
}

export function assignCover(
  occurrenceId: string,
  payload: { replacement_coach_id: string; notify_families: boolean; reason?: string },
): Promise<AssignCoverResponse> {
  return apiFetch<AssignCoverResponse>(
    `/admin/coach-cover/${encodeURIComponent(occurrenceId)}/assign`,
    { method: "POST", body: JSON.stringify(payload) },
  );
}
