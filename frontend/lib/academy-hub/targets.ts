/**
 * Where the academy hub (`/app` on the product host) may send someone.
 *
 * Sessions are per origin (ADR-0007), so choosing an academy means leaving
 * the hub for that academy's own host. Every forward target, whether typed,
 * pasted, read back from localStorage or returned by the directory, goes
 * through `safeAcademyUrl`: https only, no credentials or port, and a host
 * that is either in the directory's host list or exactly one DNS label under
 * `courtmastr.com`. Anything else is refused, so the hub is never an open
 * redirect.
 */

export const PRODUCT_DOMAIN = "courtmastr.com";

export const ACADEMY_HUB_URL =
  process.env.NEXT_PUBLIC_ACADEMY_HUB_URL ?? `https://academy.${PRODUCT_DOMAIN}/app`;

/** The hub with auto-forward off: the "Switch academy" links land here. */
export const ACADEMY_HUB_SWITCH_URL = (() => {
  const url = new URL(ACADEMY_HUB_URL);
  url.searchParams.set("switch", "1");
  return url.toString();
})();

/**
 * Query flag the hub adds to an academy's login URL. Login treats it like
 * `returnTo`: a visitor still signed in on that academy goes straight on to
 * /post-login instead of seeing the form again.
 */
export const FROM_HUB_PARAM = "from";
export const FROM_HUB_VALUE = "hub";

export const DEMO_ACADEMY_HOST = `demo-academy.${PRODUCT_DOMAIN}`;

const DNS_LABEL = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/;
const PRODUCT_SUFFIX = `.${PRODUCT_DOMAIN}`;

/** A bare lower-case hostname: dot-separated DNS labels, no port, no trailing dot. */
export function isPlainHostname(host: string): boolean {
  return host.length <= 253 && host.split(".").length >= 2 && host.split(".").every((l) => DNS_LABEL.test(l));
}

/** `blno-academy.courtmastr.com` yes; `a.b.courtmastr.com`, `courtmastr.com.evil.com` no. */
export function isCourtmastrSubdomain(host: string): boolean {
  if (!host.endsWith(PRODUCT_SUFFIX)) return false;
  return DNS_LABEL.test(host.slice(0, -PRODUCT_SUFFIX.length));
}

/**
 * The parsed URL when `raw` is a safe academy target, otherwise null.
 * `allowedHosts` is the directory's `host` list (custom domains live there).
 */
export function safeAcademyUrl(raw: unknown, allowedHosts: readonly string[] = []): URL | null {
  if (typeof raw !== "string") return null;
  const trimmed = raw.trim();
  // Rejects relative and protocol-relative URLs and every other scheme before parsing.
  if (!/^https:\/\//i.test(trimmed)) return null;
  let url: URL;
  try {
    url = new URL(trimmed);
  } catch {
    return null;
  }
  if (url.protocol !== "https:" || url.username || url.password || url.port) return null;
  const host = url.hostname;
  if (!isPlainHostname(host)) return null;
  const allowed = allowedHosts.some((h) => typeof h === "string" && h.trim().toLowerCase() === host);
  return allowed || isCourtmastrSubdomain(host) ? url : null;
}

/** The academy's sign-in page (hub-flagged), or null when the host is not an allowed target. */
export function academyLoginUrl(host: string, allowedHosts: readonly string[] = []): string | null {
  const url = safeAcademyUrl(`https://${host}/login`, allowedHosts);
  if (!url || url.pathname !== "/login") return null;
  url.searchParams.set(FROM_HUB_PARAM, FROM_HUB_VALUE);
  return url.toString();
}

// ---- Last-chosen academy (hub localStorage) ----

const LAST_ACADEMY_KEY = "cm.hub.lastAcademy";

export interface LastAcademy {
  host: string;
  name: string;
  /** Open this academy straight away on the next hub visit. */
  autoOpen: boolean;
}

export function readLastAcademy(storage: Pick<Storage, "getItem"> | undefined): LastAcademy | null {
  try {
    const parsed: unknown = JSON.parse(storage?.getItem(LAST_ACADEMY_KEY) ?? "null");
    if (!parsed || typeof parsed !== "object") return null;
    const { host, name, autoOpen } = parsed as Record<string, unknown>;
    // shortcut: a stored custom-domain host is not re-checked against the directory,
    // so only *.courtmastr.com hosts survive a reload; widen once custom domains ship.
    if (typeof host !== "string" || !academyLoginUrl(host)) return null;
    return { host, name: typeof name === "string" && name ? name : host, autoOpen: autoOpen === true };
  } catch {
    return null;
  }
}

export function writeLastAcademy(
  storage: Pick<Storage, "setItem" | "removeItem"> | undefined,
  value: LastAcademy | null,
): void {
  try {
    if (value) storage?.setItem(LAST_ACADEMY_KEY, JSON.stringify(value));
    else storage?.removeItem(LAST_ACADEMY_KEY);
  } catch {
    // Private mode or full storage: the hub still works, it just won't remember.
  }
}
