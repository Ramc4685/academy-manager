/** Pure view helpers for the Family billing page; no React, no fetch. */
import type { ChipVariant } from "@/components/ds/chip";
import type { ChargeAutopayResponse } from "@/lib/api/admin";
import type {
  FamilyAutopay,
  FamilyEmailDelivery,
  FamilyEnrollment,
  FamilyHeader,
  FamilyInvoice,
  FamilyManualPayment,
  FamilyStudent,
  InvoiceAction,
  RegistrationState,
  FamilyTimelineKind,
} from "@/lib/api/admin-families";
import { formatCents } from "@/lib/money";
import { isManualPaymentMethod, MANUAL_PAYMENT_METHOD_LABELS } from "@/lib/payment-methods";
import {
  cardChip,
  cardStateFromRegistration,
  describeCardDeclineCode,
  loginChip,
  loginStateFromRegistration,
  type PeopleChip,
} from "@/lib/people-status";

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** "2026-09-08" → "Sep 8" without a timezone shift (dates are academy-local already). */
export function shortDate(iso: string | null | undefined): string | null {
  if (!iso) return null;
  const [y, m, d] = iso.slice(0, 10).split("-").map(Number);
  if (!y || !m || !d || m < 1 || m > 12) return null;
  return `${MONTHS[m - 1]} ${d}`;
}

/** "2026-09" → "Sep 2026"; anything else is echoed back. */
export function periodLabel(period: string): string {
  const [y, m] = period.split("-").map(Number);
  return y && m && m >= 1 && m <= 12 ? `${MONTHS[m - 1]} ${y}` : period;
}

export interface ToggleProps {
  checked: boolean;
  disabled: boolean;
  label: string;
  hint: string;
}

export function autopayToggle(a: FamilyAutopay): ToggleProps {
  const card = a.card_last4 ? `${a.card_label ?? "Card"} ••${a.card_last4}` : "no card on file";
  const next = a.next_charge_on ? ` · next charge ${shortDate(a.next_charge_on)}` : "";
  switch (a.state) {
    case "on":
      return { checked: true, disabled: false, label: "On", hint: `${card}${next}` };
    case "partial":
      return {
        checked: true,
        disabled: false,
        label: `On for ${a.active_count} of ${a.total_count}`,
        hint: `${card}${next}`,
      };
    case "off":
      return { checked: false, disabled: false, label: "Off", hint: card };
    case "needs_consent":
    default:
      return {
        checked: false,
        disabled: true,
        label: "Off",
        hint: "Needs parent consent — send invite",
      };
  }
}

const INVOICE_ACTION_LABELS: Record<InvoiceAction, string> = {
  send: "Send invoice",
  record_payment: "Record payment",
  charge_card: "Charge card now",
  void: "Void invoice",
  refund: "Refund",
  discount_once: "One-time discount",
};

export function invoiceActionLabel(action: InvoiceAction): string {
  return INVOICE_ACTION_LABELS[action];
}

/**
 * #929: "$25.00 refunded · $35.00 net" when anything came back, else null.
 * `net` is the backend's figure when it sent one; otherwise paid minus refunded.
 */
export function refundLabel(
  paidCents: number,
  refundedCents: number | null | undefined,
  netCents?: number | null,
): string | null {
  const refunded = refundedCents ?? 0;
  if (refunded <= 0) return null;
  const net = netCents ?? Math.max(paidCents - refunded, 0);
  return `${formatCents(refunded)} refunded · ${formatCents(net)} net`;
}

export function invoiceRefundLabel(inv: FamilyInvoice): string | null {
  return refundLabel(inv.paid_cents, inv.refunded_cents, inv.net_paid_cents);
}

/** #929 family totals line: "Paid $70.00 · $50.00 refunded · $20.00 net", or null. */
export function familyRefundLine(header: FamilyHeader): string | null {
  const paid = header.paid_cents ?? 0;
  const label = refundLabel(paid, header.refunded_cents, header.net_paid_cents);
  return label ? `Paid ${formatCents(paid)} · ${label}` : null;
}

/**
 * Card money on this invoice not yet given back: the Refund dialog's ceiling.
 * Before #929 this ignored earlier refunds, so a second refund offered the
 * full card amount again.
 */
export function refundableCents(inv: FamilyInvoice): number {
  const card = inv.allocations
    .filter((a) => a.stripe_payment_intent_id)
    .reduce((s, a) => s + a.amount_cents, 0);
  return Math.max(card - (inv.refunded_cents ?? 0), 0);
}

export interface RegistrationChips {
  login: PeopleChip;
  card: PeopleChip;
}

/**
 * Registration is really two facts — can they log in, and can we charge them.
 * #840: both take their wording from `lib/people-status`, the one map the
 * families list and the Users page read too, so the pages cannot drift.
 */
export function registrationChips(state: RegistrationState): RegistrationChips {
  return {
    login: loginChip(loginStateFromRegistration(state)),
    card: cardChip(cardStateFromRegistration(state)),
  };
}

export interface UndeliverableChip {
  label: string;
  variant: ChipVariant;
  detail: string;
}

/**
 * #778: the suppression list has known these addresses were dead since #556,
 * but nothing admin-facing said so — the family was invoiced, dunned and
 * eventually dropped in silence.
 *
 * A hard bounce blocks everything including invoices, so it is a red chip and
 * an instruction. A complaint only blocks digests and news, so it says that
 * instead of frightening an admin into chasing a working address.
 */
export function undeliverableChip(
  delivery: FamilyEmailDelivery | undefined | null,
): UndeliverableChip | null {
  if (!delivery?.undeliverable || !delivery.since) return null;
  const day = shortDate(delivery.since) ?? "an earlier date";
  const address = delivery.email ?? "this address";
  if (delivery.reason === "complaint") {
    return {
      label: `Marked as spam on ${day}`,
      variant: "pending",
      detail: `${address} reported our email as spam, so summaries and news are blocked. Invoices still send.`,
    };
  }
  return {
    label: `Email undeliverable since ${day}`,
    variant: "failed",
    detail: `Nothing we send reaches ${address}. Ask for a new address.`,
  };
}

export type TimelineTone = "muted" | FamilyTimelineKind;

export function timelineTone(entry: {
  kind: FamilyTimelineKind;
  muted: boolean;
}): TimelineTone {
  return entry.muted ? "muted" : entry.kind;
}

const TIMELINE_KIND_LABELS: Record<FamilyTimelineKind, string> = {
  money: "Money",
  lifecycle: "Enrollment",
  attendance: "Attendance",
  requests: "Request",
  comms: "Message",
  coach: "Coach",
  admin: "Admin",
  crm: "Team",
};

/** The small label in front of a unified timeline row. */
export function timelineKindLabel(kind: string): string {
  return TIMELINE_KIND_LABELS[kind as FamilyTimelineKind] ?? "Activity";
}

/** Timeline rows are emphasised when they are money or a staff action. */
export function timelineEmphasis(tone: TimelineTone): boolean {
  return tone === "money" || tone === "admin";
}

function pad(n: number): string {
  return String(n).padStart(2, "0");
}

/** Today's month in the viewer's own calendar, as the API's "YYYY-MM". */
export function currentPeriod(today: Date = new Date()): string {
  return `${today.getFullYear()}-${pad(today.getMonth() + 1)}`;
}

/**
 * Fallback window, matching the backend's BillingSettings default. Only used
 * while the Billing-rules query is in flight or unavailable.
 */
export const DEFAULT_INVOICE_DUE_DAYS = 7;

/**
 * The academy's "Days until due" Billing rule (#739). A configured 0 means due
 * today, so only a missing schedule falls back — never `||`.
 */
export function invoiceDueDays(
  schedule: { invoice_due_days: number } | null | undefined,
): number {
  return schedule?.invoice_due_days ?? DEFAULT_INVOICE_DUE_DAYS;
}

/** Default invoice due date: the configured window out, as the API's "YYYY-MM-DD". */
export function defaultDueDate(
  today: Date = new Date(),
  days: number = DEFAULT_INVOICE_DUE_DAYS,
): string {
  const due = new Date(today.getFullYear(), today.getMonth(), today.getDate() + days);
  return `${due.getFullYear()}-${pad(due.getMonth() + 1)}-${pad(due.getDate())}`;
}

/**
 * Must match the monthly generator's wording (`_tuition_line_description` in
 * mongo_monthly_billing.py) so a hand-made tuition line reads like a generated
 * one on the invoice and in the parent's email.
 */
export function tuitionLineDescription(period: string): string {
  return `Monthly tuition ${period}`;
}

/** What this enrollment is billed per month, override first; null when unpriced. */
export function enrollmentPriceCents(enrollment: FamilyEnrollment): number | null {
  return enrollment.override_price_cents ?? enrollment.monthly_price_cents ?? null;
}

export interface EnrollmentOption {
  enrollment_id: string;
  student_id: string;
  student_name: string;
  label: string;
  price_cents: number | null;
}

/** Flattens the family's students into one pickable list of enrollments. */
export function enrollmentOptions(students: FamilyStudent[]): EnrollmentOption[] {
  return students.flatMap((student) =>
    student.enrollments.map((enrollment) => ({
      enrollment_id: enrollment.enrollment_id,
      student_id: student.student_id,
      student_name: student.name,
      label: `${student.name} · ${enrollment.session_title ?? "Class"}`,
      price_cents: enrollmentPriceCents(enrollment),
    })),
  );
}

export function mintRequestId(): string {
  return typeof crypto !== "undefined" && "randomUUID" in crypto
    ? crypto.randomUUID()
    : `req-${Date.now()}`;
}

export interface ManualPaymentSummary {
  /** "Zelle $300.00 · Oct 29" */
  title: string;
  /** Where the money went: "Paid Oct 2026 $60.00 · $240.00 account credit" */
  detail: string;
  /** Why it cannot be voided here; null when it can. */
  blocked: string | null;
}

/**
 * One manual payment as the Fix something panel lists it. Invoices are named by
 * their period when this page has them, else by id (a capped-out old invoice).
 */
export function manualPaymentSummary(
  p: FamilyManualPayment,
  invoices: Pick<FamilyInvoice, "invoice_id" | "period">[],
): ManualPaymentSummary {
  const periodById = new Map(invoices.map((inv) => [inv.invoice_id, inv.period]));
  const method = isManualPaymentMethod(p.method)
    ? MANUAL_PAYMENT_METHOD_LABELS[p.method]
    : (p.method ?? "Payment");
  const day = shortDate(p.paid_at);
  const paid = p.allocations.map((a) => {
    const period = periodById.get(a.invoice_id);
    return `${period ? periodLabel(period) : a.invoice_id} ${formatCents(a.amount_cents)}`;
  });
  const parts = [paid.length ? `Paid ${paid.join(", ")}` : "Paid no invoice"];
  if (p.credit_cents > 0) parts.push(`${formatCents(p.credit_cents)} account credit`);
  const blocked =
    p.void_blocked_reason === "credit_spent"
      ? `${formatCents(p.credit_spent_cents)} of its credit already paid another invoice, so voiding it here would lose that money. Undo that first.`
      : p.void_blocked_reason === "legacy_allocation"
        ? "Recorded before payments were tracked per invoice; it needs reconciling by hand."
        : null;
  return {
    title: `${method} ${formatCents(p.amount_cents)}${day ? ` · ${day}` : ""}`,
    detail: parts.join(" · "),
    blocked,
  };
}

/**
 * What voiding this payment does, said plainly: it is the PAYMENT that goes,
 * never an invoice.
 */
export function voidPaymentExplainer(p: FamilyManualPayment | null): string {
  const base =
    "This voids the payment, not an invoice. Nothing is deleted: the payment is kept for " +
    "the audit trail and stops counting in revenue and deposit reports. Every invoice it " +
    "paid stays and its balance reopens.";
  return p && p.credit_cents > 0
    ? `${base} The ${formatCents(p.credit_cents)} account credit it created is cancelled.`
    : base;
}

/**
 * What "Charge card now" tells the admin when the card was not charged. The
 * charge route answers 200 with success=false both for bank declines and for
 * cases where no charge was attempted; only the first is a decline.
 */
const CHARGE_NOT_ATTEMPTED: Readonly<Record<string, string>> = {
  stripe_unavailable: "Couldn't reach Stripe, try again. The card was not charged.",
  stripe_not_configured: "Stripe isn't set up for this academy, so the card was not charged.",
  connected_account_not_ready:
    "The academy's Stripe account isn't ready to take payments yet. The card was not charged.",
  no_saved_payment_method: "This family has no card on file. Ask them to add one.",
  autopay_not_active: "Autopay is off for this class, so the card was not charged.",
  checkout_session_open:
    "The family has a checkout open for this invoice. Wait for it to finish or expire.",
  existing_charge_needs_review:
    "Stripe already has a charge for this invoice that needs a look. Check Payment system status before charging again.",
};

/**
 * A message only for outcomes where nothing is in flight: a decline or a
 * charge that was never attempted, where charging again is safe. A pending
 * (ACH processing) or 3DS result returns null so the dialog closes: the
 * request id is already spent, and a second click would start a second charge.
 */
export function chargeFailureMessage(result: ChargeAutopayResponse): string | null {
  if (result.success || result.requires_action) return null;
  const code = result.decline_code?.trim().toLowerCase();
  if (!code) return null;
  return CHARGE_NOT_ATTEMPTED[code] ?? describeCardDeclineCode(code);
}


// --- Enrollment dates (joined, billing from, left, leaving) ------------------

const ENDED_STATUSES = new Set(["cancelled", "withdrawn", "dropped", "deleted"]);

/** A class the child has left: an ended status or an end day on the row. */
export function isEnrollmentEnded(e: Pick<FamilyEnrollment, "status" | "ended_on">): boolean {
  return ENDED_STATUSES.has(e.status) || Boolean(e.ended_on);
}

/** "Sep 3", or "Sep 3, 2025" when the day is not in `currentYear`. */
export function dayLabel(iso: string, currentYear: number): string | null {
  const short = shortDate(iso);
  if (!short) return null;
  const year = Number(iso.slice(0, 4));
  return year === currentYear ? short : `${short}, ${year}`;
}

export interface EnrollmentDatePart {
  label: string;
  iso: string;
  text: string;
}

/**
 * The muted line under a class: "Joined Sep 3 · Billing from Oct 1", only
 * "Joined" when both are the same day, "Joined … · Left …" once ended, plus
 * "Leaving on …" for a scheduled drop. Dates never recorded are left out.
 */
export function enrollmentDateParts(
  e: Pick<
    FamilyEnrollment,
    "status" | "enrolled_on" | "billing_start_on" | "ended_on" | "leaving_on"
  >,
  currentYear: number,
): EnrollmentDatePart[] {
  const part = (label: string, iso: string | null | undefined): EnrollmentDatePart[] => {
    const text = iso ? dayLabel(iso, currentYear) : null;
    return iso && text ? [{ label, iso: iso.slice(0, 10), text }] : [];
  };
  const joined = part("Joined", e.enrolled_on);
  if (isEnrollmentEnded(e)) return [...joined, ...part("Left", e.ended_on)];
  const billing =
    e.billing_start_on && e.billing_start_on.slice(0, 10) !== e.enrolled_on?.slice(0, 10)
      ? part("Billing from", e.billing_start_on)
      : [];
  return [...joined, ...billing, ...part("Leaving on", e.leaving_on)];
}

/** Live classes first, ended ones last; otherwise the server's order. */
export function enrollmentsEndedLast<T extends Pick<FamilyEnrollment, "status" | "ended_on">>(
  enrollments: readonly T[],
): T[] {
  return [
    ...enrollments.filter((e) => !isEnrollmentEnded(e)),
    ...enrollments.filter((e) => isEnrollmentEnded(e)),
  ];
}

/** "Sep 2025" from the earliest joined day across every class, left ones included. */
export function familySinceLabel(students: readonly FamilyStudent[]): string | null {
  const days = students
    .flatMap((s) => s.enrollments.map((e) => e.enrolled_on?.slice(0, 10)))
    .filter((d): d is string => Boolean(d && /^\d{4}-\d{2}-\d{2}$/.test(d)))
    .sort();
  return days.length ? periodLabel(days[0].slice(0, 7)) : null;
}
