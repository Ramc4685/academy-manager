/**
 * Admin Family billing page — `GET /admin/families/{parentId}/billing` and
 * `POST /admin/families/{parentId}/autopay/pause`.
 * Spec: docs/superpowers/specs/2026-09-05-family-billing-design.md §3.2, §5.
 * Kept out of `admin.ts` so the family types stay in one file.
 */
import { apiFetch } from "./client";

export type AutopayState = "on" | "off" | "partial" | "needs_consent";
export type RegistrationState = "registered" | "invited" | "not_invited";
export type FamilyAction =
  | "send_invite"
  | "autopay_on"
  | "autopay_off"
  | "send_invoice"
  | "record_payment";
export type InvoiceAction =
  | "send"
  | "record_payment"
  | "charge_card"
  | "void"
  | "refund"
  | "discount_once";
export type TimelineKind = "money" | "admin" | "lifecycle" | "comms";

export interface FamilyAutopay {
  state: AutopayState;
  active_count: number;
  total_count: number;
  card_last4: string | null;
  card_label: string | null;
  next_charge_on: string | null;
  next_charge_invoice_id: string | null;
  last_failure: { code: string | null; at: string | null } | null;
}

export interface FamilyLastPayment {
  amount_cents: number;
  /** #929: this payment's cumulative refund and what the academy kept. */
  refunded_cents?: number;
  net_cents?: number | null;
  method: string | null;
  paid_at: string | null;
  invoice_ids: string[];
}

export interface FamilyRegistration {
  state: RegistrationState;
  card_on_file: boolean;
  last_invited_at: string | null;
}

/** #778: what the provider knows about this family's address. */
export interface FamilyEmailDelivery {
  undeliverable: boolean;
  since: string | null;
  reason: "hard_bounce" | "complaint" | "manual" | string | null;
  email: string | null;
}

export interface FamilyHeader {
  balance_cents: number;
  open_invoice_count: number;
  available_credit_cents: number;
  /** #929 family totals over the invoices on the page. Optional: older payloads omit them. */
  paid_cents?: number;
  refunded_cents?: number;
  net_paid_cents?: number;
  last_payment: FamilyLastPayment | null;
  autopay: FamilyAutopay;
  registration: FamilyRegistration;
  email_delivery?: FamilyEmailDelivery;
  enrollment_counts: { active: number; paused: number; cancelled: number; not_billed?: number };
}

export interface FamilyEnrollment {
  enrollment_id: string;
  session_id: string | null;
  session_title: string | null;
  schedule: string | null;
  status: string;
  monthly_price_cents: number | null;
  /**
   * What the class is billed per month, read the way the monthly invoice
   * reads it (Settings overhaul PR 11b). Display only; optional so older
   * payloads still type-check.
   */
  class_fee_cents?: number | null;
  override_price_cents: number | null;
  autopay_status: string | null;
  recurring_discount: Record<string, unknown> | null;
  resume_on: string | null;
  actions: "recurring_discount"[];
  not_billed?: boolean;
  not_billed_reason?: string | null;
  not_billed_note?: string | null;
  /** Academy-local days; absent or null when never recorded (legacy rows). */
  enrolled_on?: string | null;
  billing_start_on?: string | null;
  /** Only on an ended class. */
  ended_on?: string | null;
  /** A scheduled end-of-period drop on a still-live class. */
  leaving_on?: string | null;
}

export interface FamilyStudent {
  student_id: string;
  name: string;
  status: string | null;
  enrollments: FamilyEnrollment[];
}

export interface FamilyInvoiceDelivery {
  status: string;
  last_sent_at: string | null;
  kind: "invoice" | "autopay_notice";
}

export interface FamilyInvoiceAllocation {
  payment_id: string;
  amount_cents: number;
  method: string | null;
  paid_at: string | null;
  stripe_payment_intent_id: string | null;
}

export interface FamilyInvoiceCredit {
  credit_id: string;
  amount_cents: number;
}

export interface FamilyManualPaymentAllocation {
  invoice_id: string;
  amount_cents: number;
}

/** A live cash/check/Zelle/... payment an owner may void if it was recorded by mistake. */
export interface FamilyManualPayment {
  payment_id: string;
  method: string | null;
  amount_cents: number;
  paid_at: string | null;
  allocations: FamilyManualPaymentAllocation[];
  /** OVERPAYMENT credit this payment created; voiding cancels it. */
  credit_cents: number;
  credit_spent_cents: number;
  void_blocked_reason: "credit_spent" | "legacy_allocation" | null;
}

export interface FamilyInvoice {
  invoice_id: string;
  invoice_number: string | null;
  period: string;
  student_id: string | null;
  student_name: string | null;
  enrollment_id: string | null;
  status: string;
  total_cents: number;
  paid_cents: number;
  /** #929: cumulative refunds on this invoice (admin or Stripe dashboard). */
  refunded_cents?: number;
  /** #929: paid minus refunded, never below zero. */
  net_paid_cents?: number;
  balance_due_cents: number;
  due_date: string | null;
  created_at: string | null;
  paid_at: string | null;
  voided_at: string | null;
  void_reason: string | null;
  settlement_unlinked: boolean;
  delivery: FamilyInvoiceDelivery;
  allocations: FamilyInvoiceAllocation[];
  credits: FamilyInvoiceCredit[];
  chargeable: boolean;
  actions: InvoiceAction[];
}

export interface FamilyTimelineEntry {
  at: string;
  kind: TimelineKind;
  code: string;
  summary: string;
  invoice_id: string | null;
  invoice_ids: string[];
  enrollment_id: string | null;
  student_name: string | null;
  actor_id: string | null;
  reason: string | null;
  amount_cents: number | null;
  /** #929: on a `payment_received` entry, how much of that payment went back. */
  refunded_cents?: number | null;
  muted: boolean;
}

export interface FamilyParent {
  parent_id: string;
  name: string | null;
  email: string | null;
  phone: string | null;
}

/** One account credit on the family record (#1207). */
export interface FamilyAccountCredit {
  credit_id: string;
  type: string;
  status: string;
  amount_cents: number;
  remaining_amount_cents: number;
  reason: string;
  created_at: string | null;
  approved_by_name: string | null;
  /** Invoice numbers the credit was spent on. */
  applied_invoices: string[];
}

export interface AdminFamilyBillingView {
  generated_at: string;
  timezone: string;
  today: string;
  parent: FamilyParent;
  header: FamilyHeader;
  students: FamilyStudent[];
  invoices: FamilyInvoice[];
  manual_payments?: FamilyManualPayment[];
  credits?: FamilyAccountCredit[];
  timeline: FamilyTimelineEntry[];
  actions: FamilyAction[];
  warnings: string[];
}

/**
 * People CRM Phase 5: every kind the unified family timeline carries. The
 * Billing tab's own timeline only ever uses the first four (`TimelineKind`).
 */
export type FamilyTimelineKind =
  | TimelineKind
  | "attendance"
  | "requests"
  | "coach"
  | "crm";

/** One row of `GET /admin/families/{id}/timeline`. */
export interface UnifiedTimelineEntry {
  entry_id: string;
  at: string;
  kind: FamilyTimelineKind;
  code: string;
  summary: string;
  source: string;
  /** Longer text under the summary: a team note or a coach note body. */
  detail: string | null;
  student_id: string | null;
  student_name: string | null;
  enrollment_id: string | null;
  invoice_id: string | null;
  invoice_ids: string[];
  actor_id: string | null;
  actor_name: string | null;
  reason: string | null;
  /** Null for a caller who may not see money (front desk, #553). */
  amount_cents: number | null;
  refunded_cents: number | null;
  muted: boolean;
  /** Codes of same-enrollment rows folded into this one (10-minute window). */
  collapsed_codes: string[];
}

export interface FamilyTimelinePage {
  family_id: string;
  entries: UnifiedTimelineEntry[];
  /** Pass back as `before` for the next (older) page; null on the last one. */
  next_cursor: string | null;
  money_visible: boolean;
  warnings: string[];
}

export function fetchFamilyTimeline(
  parentId: string,
  before: string | null = null,
  limit = 50,
): Promise<FamilyTimelinePage> {
  const params = new URLSearchParams({ limit: String(limit) });
  if (before) params.set("before", before);
  return apiFetch<FamilyTimelinePage>(
    `/admin/families/${encodeURIComponent(parentId)}/timeline?${params.toString()}`,
  );
}

export function fetchAdminFamilyBilling(parentId: string): Promise<AdminFamilyBillingView> {
  return apiFetch<AdminFamilyBillingView>(
    `/admin/families/${encodeURIComponent(parentId)}/billing`,
  );
}

export type SiblingDiscountStatus = "discounted" | "full_price" | "not_eligible" | "off";

/** Why a `not_billed_this_month` class is off the monthly invoices. */
export type SiblingExclusion =
  | "paused"
  | "not_active"
  | "billing_type"
  | "deferral"
  | "pending_cancellation"
  | "skip_period"
  | "no_class_fee";

export interface SiblingDiscountEnrollment {
  enrollment_id: string;
  student_id: string;
  session_id: string;
  status: SiblingDiscountStatus;
  /** Why, e.g. `manual_discount_larger`, `only_one_child`, `already_invoiced`. */
  reason: string;
  percent_bps: number | null;
  /** On `not_billed_this_month`: which monthly-run filter left it out. */
  exclusion: SiblingExclusion | null;
  /** The class's own billing type, only when that left it out. */
  billing_type: string | null;
  /** Set when the owner marked the class not billed. */
  not_billed_reason?: string | null;
}

export interface SiblingDiscountPeriod {
  period: string;
  enrollments: SiblingDiscountEnrollment[];
}

/** `GET /admin/families/{parentId}/sibling-discount`: read-only, changes no money. */
export interface FamilySiblingDiscount extends SiblingDiscountPeriod {
  enabled: boolean;
  percent_bps: number | null;
  /** The month after `period`, decided the same way, when a row is `already_invoiced`; else null. */
  next_period: SiblingDiscountPeriod | null;
}

const SIBLING_STATUSES: ReadonlySet<string> = new Set([
  "discounted",
  "full_price",
  "not_eligible",
  "off",
]);

const SIBLING_EXCLUSIONS: ReadonlySet<string> = new Set([
  "paused",
  "not_active",
  "billing_type",
  "deferral",
  "pending_cancellation",
  "skip_period",
  "no_class_fee",
]);

function parseSiblingRows(raw: unknown[]): SiblingDiscountEnrollment[] {
  return raw.flatMap((row): SiblingDiscountEnrollment[] => {
    if (!row || typeof row !== "object") return [];
    const r = row as Record<string, unknown>;
    if (typeof r.enrollment_id !== "string" || typeof r.status !== "string") return [];
    if (!SIBLING_STATUSES.has(r.status)) return [];
    return [
      {
        enrollment_id: r.enrollment_id,
        student_id: typeof r.student_id === "string" ? r.student_id : "",
        session_id: typeof r.session_id === "string" ? r.session_id : "",
        status: r.status as SiblingDiscountStatus,
        reason: typeof r.reason === "string" ? r.reason : "",
        percent_bps: typeof r.percent_bps === "number" ? r.percent_bps : null,
        exclusion:
          typeof r.exclusion === "string" && SIBLING_EXCLUSIONS.has(r.exclusion)
            ? (r.exclusion as SiblingExclusion)
            : null,
        billing_type: typeof r.billing_type === "string" ? r.billing_type : null,
      },
    ];
  });
}

/**
 * The response, or `null` when it is not one (an e2e catch-all `{}`, another
 * route's body). Rows missing their ids or status are dropped, never guessed.
 */
export function parseFamilySiblingDiscount(raw: unknown): FamilySiblingDiscount | null {
  if (!raw || typeof raw !== "object") return null;
  const body = raw as Record<string, unknown>;
  if (typeof body.enabled !== "boolean" || !Array.isArray(body.enrollments)) return null;
  const next = body.next_period as Record<string, unknown> | null | undefined;
  return {
    period: typeof body.period === "string" ? body.period : "",
    enabled: body.enabled,
    percent_bps: typeof body.percent_bps === "number" ? body.percent_bps : null,
    enrollments: parseSiblingRows(body.enrollments),
    next_period:
      next && typeof next === "object" && typeof next.period === "string" && Array.isArray(next.enrollments)
        ? { period: next.period, enrollments: parseSiblingRows(next.enrollments) }
        : null,
  };
}

export async function fetchFamilySiblingDiscount(
  parentId: string,
): Promise<FamilySiblingDiscount | null> {
  return parseFamilySiblingDiscount(
    await apiFetch<unknown>(`/admin/families/${encodeURIComponent(parentId)}/sibling-discount`),
  );
}

export interface PauseFamilyAutopayPayload {
  reason: string;
  request_id: string;
}

export interface PauseFamilyAutopayResponse {
  paused_count: number;
  active_count_before: number;
  warnings: string[];
}

export function pauseFamilyAutopay(
  parentId: string,
  payload: PauseFamilyAutopayPayload,
): Promise<PauseFamilyAutopayResponse> {
  return apiFetch<PauseFamilyAutopayResponse>(
    `/admin/families/${encodeURIComponent(parentId)}/autopay/pause`,
    { method: "POST", body: JSON.stringify(payload) },
  );
}

// ---------------------------------------------------------------------------
// People CRM family index — `GET /admin/families` and `/admin/families/summary`.
// Spec: docs/design/people-crm/engineering-spec.md §3.2. Shapes mirror
// backend/v2/interfaces/admin/family_index_views.py exactly.
// ---------------------------------------------------------------------------

export type FamilyStage =
  | "pending_cancel"
  | "active"
  | "at_risk"
  | "on_hold"
  | "paused"
  | "trial"
  | "never_enrolled"
  | "left";

export type FamilyScope = "active" | "leaving" | "left";
export type FamilyIndexSort = "name" | "stage" | "balance" | "children";

export interface FamilyIndexClass {
  session_id: string;
  title: string;
}

export interface FamilyIndexChild {
  student_id: string;
  name: string;
  lifecycle: FamilyStage;
  lifecycle_as_of: string | null;
  classes: FamilyIndexClass[];
  /** The search matched this child: the child is the result row (spec §3.2). */
  matched: boolean;
}

export interface FamilyIndexMoney {
  balance_cents: number;
  open_invoice_count: number;
  overdue_invoice_count: number;
  overdue_cents: number;
  oldest_overdue_due_on: string | null;
  last_failed_payment_at: string | null;
}

export interface FamilyIndexRow {
  /** The id `/admin/families/{family_id}` opens. */
  family_id: string;
  parent_name: string | null;
  email: string | null;
  phone: string | null;
  /** False when no users document answers to the parent id: no Billing tab. */
  has_account: boolean;
  stage: FamilyStage;
  children: FamilyIndexChild[];
  card_on_file: boolean | null;
  registration: RegistrationState | null;
  /** Null when money is hidden from this caller or could not be read. */
  money: FamilyIndexMoney | null;
  /**
   * The "owes money" flag (balance above zero) for callers who see amounts
   * or the flag (front desk). Null when hidden or unreadable: unknown, never
   * "does not owe". Optional: responses before L2b omit it.
   */
  owes_money?: boolean | null;
  matched_parent: boolean;
  /**
   * Rules only (AI strategy Phase 2, A4): `attendance` when a child's
   * lifecycle is at_risk, `payment` when the money block carries a failed
   * card or an overdue invoice (withheld when money is hidden). Computed by
   * the server; optional because responses before A4 omit it.
   */
  at_risk?: boolean;
  at_risk_reasons?: AtRiskReason[];
  /**
   * The children with an active, held or paused class when there are two or
   * more ("Siblings"), else empty. Not a billing fact. Optional: older
   * responses omit it.
   */
  sibling_student_ids?: string[];
}

export type AtRiskReason = "attendance" | "payment";

/**
 * How the server let this caller see family money (L2b, #553): `amounts`
 * (owner, admin, billing), `flag` (front desk: owes money yes/no, no amount)
 * or `none`. The server redacts; the client only renders what came back.
 */
export type FamilyMoneyView = "amounts" | "flag" | "none";

export interface FamilyIndexPage {
  generated_at: string;
  families: FamilyIndexRow[];
  total: number;
  page: number;
  page_size: number;
  money_visible: boolean;
  /** Optional: responses before L2b omit it (read `money_visible`). */
  money_view?: FamilyMoneyView;
  warnings: string[];
}

export interface FamilyViewPreset {
  id: string;
  label: string;
  params: Record<string, string>;
  money: boolean;
}

export interface FamilyIndexSummary {
  generated_at: string;
  total_families: number;
  tiles: Partial<Record<FamilyScope, number>>;
  counts_by_stage: Partial<Record<FamilyStage, number>>;
  presets: FamilyViewPreset[];
  /** Families each non-scope preset keeps, by preset id (`no_card`, `name_missing`; `overdue`
   * only when money is visible). Optional: older responses omit it. */
  preset_counts?: Partial<Record<string, number>>;
  warnings: string[];
  /** Families off every tile only because their children are all not billed. */
  not_billed_families?: number;
}

export interface FamilyIndexParams {
  search?: string;
  scope?: FamilyScope;
  stage?: FamilyStage[];
  class_id?: string;
  card_on_file?: boolean;
  overdue?: boolean;
  name_missing?: boolean;
  sort?: FamilyIndexSort;
  order?: "asc" | "desc";
  page?: number;
  page_size?: number;
}

export function familyIndexQueryString(params: FamilyIndexParams): string {
  const search = new URLSearchParams();
  if (params.search) search.set("search", params.search);
  if (params.scope) search.set("scope", params.scope);
  for (const stage of params.stage ?? []) search.append("stage", stage);
  if (params.class_id) search.set("class_id", params.class_id);
  if (params.card_on_file !== undefined) search.set("card_on_file", String(params.card_on_file));
  if (params.overdue !== undefined) search.set("overdue", String(params.overdue));
  if (params.name_missing !== undefined) search.set("name_missing", String(params.name_missing));
  if (params.sort) search.set("sort", params.sort);
  if (params.order) search.set("order", params.order);
  if (params.page) search.set("page", String(params.page));
  if (params.page_size) search.set("page_size", String(params.page_size));
  return search.toString();
}

// S26: the families index is cached 60s per server machine. For 60s after this
// client changes a family (add, enroll, hold, move) its reads skip that cache.
export const FAMILY_WRITE_FRESH_MS = 60_000;
let lastFamilyWriteAt = Number.NEGATIVE_INFINITY;

export function markFamilyWrite(now: number = Date.now()): void {
  lastFamilyWriteAt = now;
}

export function familyReadsAreFresh(now: number = Date.now()): boolean {
  return now - lastFamilyWriteAt < FAMILY_WRITE_FRESH_MS;
}

function withFresh(path: string, qs: string): string {
  const query = familyReadsAreFresh() ? (qs ? `${qs}&fresh=true` : "fresh=true") : qs;
  return query ? `${path}?${query}` : path;
}

export function fetchFamilyIndex(params: FamilyIndexParams = {}): Promise<FamilyIndexPage> {
  return apiFetch<FamilyIndexPage>(withFresh("/admin/families", familyIndexQueryString(params)), {
    method: "GET",
  });
}

export function fetchFamilyIndexSummary(): Promise<FamilyIndexSummary> {
  return apiFetch<FamilyIndexSummary>(withFresh("/admin/families/summary", ""), { method: "GET" });
}

// ---------------------------------------------------------------------------
// People CRM family record page (Lane A4). Shapes mirror
// backend/v2/interfaces/admin/family_index_views.py (AdminFamilyRecordView)
// and backend/v2/interfaces/admin/family_record_routes.py.
// ---------------------------------------------------------------------------

/** `GET /admin/families/{familyId}/record`: the family's index row. */
export interface FamilyRecordView {
  generated_at: string;
  /** The canonical family id, whichever alias the request URL carried. */
  family_id: string;
  family: FamilyIndexRow;
  money_visible: boolean;
  /** Optional: responses before L2b omit it (read `money_visible`). */
  money_view?: FamilyMoneyView;
  warnings: string[];
}

export function fetchFamilyRecord(familyId: string): Promise<FamilyRecordView> {
  return apiFetch<FamilyRecordView>(
    withFresh(`/admin/families/${encodeURIComponent(familyId)}/record`, ""),
    { method: "GET" },
  );
}

/** A coach note the coach shared with the family (#665), read-only. */
export interface StudentCoachNote {
  note_id: string;
  session_id: string | null;
  session_title: string | null;
  coach_name: string | null;
  body: string;
  created_at: string;
}

export interface StudentCoachNoteList {
  student_id: string;
  notes: StudentCoachNote[];
}

export function fetchStudentCoachNotes(studentId: string): Promise<StudentCoachNoteList> {
  return apiFetch<StudentCoachNoteList>(
    `/admin/students/${encodeURIComponent(studentId)}/coach-notes`,
    { method: "GET" },
  );
}

export type CorrectableAttendanceStatus = "present" | "absent" | "late";

export interface CorrectedAttendance {
  attendance_id: string;
  occurrence_id: string;
  session_id: string;
  student_id: string;
  status: CorrectableAttendanceStatus;
  previous_status: CorrectableAttendanceStatus | "voided" | null;
  corrected_by: string | null;
  corrected_at: string | null;
}

/**
 * Admin correction of one recorded mark (#517): any time, no coach window.
 * The backend keeps the previous status, the admin and the reason on the row
 * and emits `Coaching.AttendanceCorrected`.
 */
export function correctStudentAttendance(
  occurrenceId: string,
  studentId: string,
  payload: { status: CorrectableAttendanceStatus; reason: string },
): Promise<CorrectedAttendance> {
  return apiFetch<CorrectedAttendance>(
    `/admin/session-occurrences/${encodeURIComponent(occurrenceId)}/attendance/${encodeURIComponent(studentId)}`,
    { method: "PATCH", body: JSON.stringify(payload) },
  );
}
