/**
 * Open-redirect guard for Firebase's `continueUrl` action parameter.
 *
 * The backend sends `ActionCodeSettings` pointing at the recipient academy's
 * own portal, and Firebase echoes that back on the action link as
 * `continueUrl`. But it reaches us as a *query parameter*, so anyone can put
 * any URL there. Honouring it blindly would turn `/auth/action` into an open
 * redirect that bounces a just-authenticated parent off the academy's domain.
 */

/** Keep academy-specific handoffs on the current host, including the BLNO alias. */
export const ACADEMY_SIGN_IN_PATH = "/login?from=academy";

export function safeContinuePath(continueUrl: string | null | undefined, origin: string): string {
  if (!continueUrl) return ACADEMY_SIGN_IN_PATH;
  try {
    const target = new URL(continueUrl, origin);
    if (target.origin !== origin) return ACADEMY_SIGN_IN_PATH;
    const path = `${target.pathname}${target.search}${target.hash}`;
    // `//evil.com` would be read as protocol-relative if ever re-resolved.
    if (!path.startsWith("/") || path.startsWith("//")) return ACADEMY_SIGN_IN_PATH;
    if (target.pathname === "/login" && !target.search) {
      return `${ACADEMY_SIGN_IN_PATH}${target.hash}`;
    }
    return path;
  } catch {
    return ACADEMY_SIGN_IN_PATH;
  }
}
