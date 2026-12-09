import { apiFetch } from "./client";
import type { CurrentUser } from "./me";

/**
 * `displayName` is the name Sign in with Apple handed over (first
 * authorization only, never in the ID token). Forwarding it is what lets the
 * parent skip typing their name (App Review Guideline 4). Other providers omit
 * it and the backend reads the token as before.
 */
export function registerPublicParent(
  options: { displayName?: string | null } = {}
): Promise<CurrentUser> {
  return apiFetch<CurrentUser>("/register/parent", {
    method: "POST",
    body: JSON.stringify(registerParentBody(options.displayName)),
    dedup: false,
  });
}

export function registerParentBody(displayName?: string | null): { display_name?: string } {
  const name = displayName?.trim();
  return name ? { display_name: name } : {};
}

/**
 * Sends the verification email from our own domain rather than Firebase's
 * shared default mailer, which was confirmed landing in spam. `authToken` is
 * passed explicitly because the caller signs the new user out immediately
 * after, so the ambient token may already be gone.
 */
export function sendParentVerificationEmail(authToken: string): Promise<void> {
  return apiFetch<void>("/register/parent/verification-email", {
    method: "POST",
    body: "{}",
    dedup: false,
    authToken,
  });
}
