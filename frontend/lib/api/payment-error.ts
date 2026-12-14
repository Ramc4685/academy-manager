/**
 * Maps payment/billing API failures to plain-language, parent-safe messages.
 *
 * Backend errors carry internal detail ("redirect url origin not allowed:
 * 'http://blno.localhost:3001'", Stripe customer ids, mandate codes...) that
 * must never be interpolated into a parent-facing banner. Modeled on
 * lib/auth/auth-error.ts: known error shapes map to friendly copy with a
 * recovery step, everything else falls back to the caller's generic message.
 * Raw backend detail is NEVER returned.
 */

export const BILLING_PORTAL_PREREQUISITE =
  "Billing portal is not set up yet. Start autopay for an enrollment first to get portal access.";

/**
 * Generic fallback the parent payments page shows when a portal open fails for
 * a reason we cannot explain. Exported so the page and its tests share one
 * copy of the string (issue #595).
 */
export const BILLING_PORTAL_OPEN_FAILED =
  "Billing portal could not open. Please try again or contact the academy.";

/** Shown when the academy's Stripe Connect account is not onboarded yet. */
const ACADEMY_PAYMENTS_NOT_READY =
  "Online payments aren't fully set up for your academy yet. Please try again later or contact the academy.";

/**
 * A class with nothing on its schedule cannot be priced. The backend message is
 * written for staff ("fix the class schedule"), so parents get this instead.
 */
export const CLASS_NOT_SCHEDULED =
  "Registration for this class isn't open yet because its class dates haven't been set. Please contact the academy, or choose another class.";

/** Stable backend error codes (DomainError.code via ApiError.code). */
const CODE_MESSAGES: Record<string, string> = {
  // Server-side redirect allowlist rejection — a configuration problem the
  // parent cannot fix; retrying will not help without academy support.
  InvalidRedirectUrl:
    "Something went wrong starting this payment step. Please try again or contact the academy.",
  // The academy's Stripe Connect account is not onboarded/enabled yet, so no
  // checkout of any kind can start. Seen on staging as a 502 with message
  // "Stripe connected account is not ready for autopay setup."
  "Billing.CheckoutCreationFailed": ACADEMY_PAYMENTS_NOT_READY,
  // The parent has no Stripe customer yet — a prerequisite with one concrete
  // next step, not a failure. Raised by the backend before it ever calls a
  // Stripe gateway, so it is the same on a configured stack and on a local
  // stack running the fake gateway (issue #595).
  "Billing.BillingPortalNotReady": BILLING_PORTAL_PREREQUISITE,
  // A pay link for this specific invoice could not be created — the gateway
  // errored, or the academy's Stripe account cannot receive charges. Distinct
  // from the generic 409 because retrying immediately will not help.
  "Billing.InvoicePayLinkUnavailable":
    "We couldn't start this payment right now. Please try again later, or contact the academy.",
  // The class has no monthly fee set, so there is no monthly charge to put
  // on autopay. Retrying will not help; the academy has to price the class.
  "Billing.NoClassesScheduled": CLASS_NOT_SCHEDULED,
  "Billing.AutopayClassUnpriced":
    "This class doesn't have a monthly fee set yet, so autopay can't be started. Please contact the academy.",
};

/**
 * Known backend detail fragments that indicate the parent has no Stripe
 * customer / autopay setup yet — the one case where we can give a precise,
 * actionable next step instead of the generic fallback.
 */
const PORTAL_PREREQUISITE_PATTERNS = [/Stripe customer/i, /No such customer/i, /autopay setup/i];

function errorCode(err: unknown): string | undefined {
  if (err && typeof err === "object" && "code" in err) {
    const code = (err as { code?: unknown }).code;
    if (typeof code === "string") return code;
  }
  return undefined;
}

function errorMessage(err: unknown): string {
  return err instanceof Error && typeof err.message === "string" ? err.message : "";
}

export function toPaymentErrorMessage(err: unknown, fallback: string): string {
  const code = errorCode(err);
  if (code && CODE_MESSAGES[code]) return CODE_MESSAGES[code];
  // Anything else is unknown backend detail — never show it to a parent.
  return fallback;
}

/**
 * Registration checkout start: Onboarding.* refusals are plain sentences the
 * backend wrote for the parent ("Lucia is already registered for this
 * class..."), so they pass through; everything else is masked as above.
 */
export function toCheckoutStartMessage(err: unknown, fallback: string): string {
  const message = errorMessage(err);
  if (errorCode(err)?.startsWith("Onboarding.") && message) return message;
  return toPaymentErrorMessage(err, fallback);
}

/**
 * Portal-open failures only: the "no Stripe customer yet" family of errors
 * means the parent must start autopay before a billing portal exists. That
 * hint is CORRECT for the portal button but circular for the autopay/pay
 * buttons (whose failures also mention "autopay setup"), so it lives in a
 * portal-specific mapper.
 */
export function toPortalErrorMessage(err: unknown, fallback: string): string {
  const code = errorCode(err);
  if (code && CODE_MESSAGES[code]) return CODE_MESSAGES[code];
  const message = errorMessage(err);
  if (message && PORTAL_PREREQUISITE_PATTERNS.some((p) => p.test(message))) {
    return BILLING_PORTAL_PREREQUISITE;
  }
  return fallback;
}
