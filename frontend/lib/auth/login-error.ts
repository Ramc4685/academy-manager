/**
 * Login-failure reason plumbing (issue #425).
 *
 * The backend attaches a machine-readable reason to auth 401s:
 * `{ error: { code: "Auth.NotAuthenticated", details: { reason: <code> } } }`.
 * Post-login and persona guards forward that reason to `/login?error=<code>`
 * so the login page can explain why sign-in bounced instead of showing an
 * empty form.
 */

import type { ApiError } from "@/lib/api/client";

const SELF_REGISTER_PROVIDERS = new Set(["password", "apple.com"]);

/** Build the /login path for a failed auth check, carrying the reason code. */
export function loginPathForError(err: unknown): string {
  const reason = loginErrorCode(err);
  return reason ? `/login?error=${encodeURIComponent(reason)}` : "/login";
}

/**
 * A verified email with no account here is a self-registered parent whose
 * sign-up started in another browser or device (the localStorage hand-off from
 * /register is missing), or a new family that pressed Google on Sign in.
 * `/register/parent` is safe to call for them: it requires a verified email
 * and only grants the parent role.
 */
export function shouldSelfRegister(
  err: unknown,
  user: { emailVerified: boolean; providerData: ReadonlyArray<{ providerId: string }> },
): boolean {
  // Email+password and Sign in with Apple. A Google sign-in with an unknown
  // email is usually a rostered parent on the wrong account; registering it
  // would create a phantom family, so it keeps the "no account" error.
  // Apple is the exception App Review requires: Sign in with Apple must create
  // the account without asking for anything else (Guideline 4), and its email
  // is usually a private relay no roster could hold anyway.
  return (
    user.emailVerified &&
    user.providerData.some((p) => SELF_REGISTER_PROVIDERS.has(p.providerId)) &&
    loginErrorCode(err) === "Identity.UserNotFound"
  );
}

/**
 * The name to forward when self-registering: Sign in with Apple puts the name
 * Apple shared on the Firebase profile (see signInWithApple), never in the ID
 * token. Other providers send nothing and the backend reads the token.
 */
export function selfRegisterDisplayName(user: {
  displayName?: string | null;
  providerData: ReadonlyArray<{ providerId: string }>;
}): string | null {
  if (!user.providerData.some((p) => p.providerId === "apple.com")) return null;
  const name = user.displayName?.trim();
  return name ? name : null;
}

function loginErrorCode(err: unknown): string | null {
  if (typeof err !== "object" || err === null) return null;
  const apiErr = err as Partial<ApiError>;
  // Only auth-shaped failures carry a diagnosable reason; network errors and
  // timeouts (no status) fall back to a plain /login redirect.
  if (typeof apiErr.status !== "number") return null;
  const reason = apiErr.details?.reason;
  if (typeof reason === "string" && reason) return reason;
  if (typeof apiErr.code === "string" && apiErr.code) return apiErr.code;
  return null;
}

const MESSAGES: Record<string, string> = {
  "Identity.MembershipNotFound":
    "Your account isn't set up for this academy yet. Contact your academy to get access.",
  "Identity.UserNotFound":
    "We couldn't find an account for your email at this academy. Contact your academy to get set up.",
  "Identity.UserInactive":
    "Your account is currently inactive. Contact your academy for help.",
  "Identity.InvalidToken":
    "We couldn't verify your sign-in — your session may have expired or your email isn't verified yet. Please sign in again.",
  "Auth.TenantUnresolved":
    "We couldn't tell which academy you're signing in to. Please use your academy's own web address.",
};

const FALLBACK_MESSAGE =
  "We couldn't finish signing you in. Please try again, or contact your academy if this keeps happening.";

/** Map a `?error=<code>` value to a parent-friendly message. */
export function loginErrorMessage(code: string | null): string | null {
  if (!code) return null;
  return MESSAGES[code] ?? FALLBACK_MESSAGE;
}
