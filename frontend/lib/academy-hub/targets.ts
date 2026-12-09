/**
 * Where the academy hub (`/app` on the product host) may send someone.
 *
 * Sessions are per origin (ADR-0007), so choosing an academy means leaving
 * the hub for that academy's own host. Every forward target, whether typed,
 * pasted, read back from localStorage or returned by the directory, goes
 * through `safeAcademyUrl`: https only, no credentials or port, and a host
 * exactly one DNS label under `courtmastr.com` (the directory always returns
 * `<slug>.courtmastr.com`). Anything else is refused, so the hub is never an
 * open redirect.
 */

const PRODUCT_DOMAIN = "courtmastr.com";

export const ACADEMY_HUB_URL = `https://academy.${PRODUCT_DOMAIN}/app`;

/** The hub with auto-forward off: the "Switch academy" links land here. */
export const ACADEMY_HUB_SWITCH_URL = `${ACADEMY_HUB_URL}?switch=1`;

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

/** `blno.courtmastr.com` yes; `a.b.courtmastr.com`, `courtmastr.com.evil.com` no. */
export function isCourtmastrSubdomain(host: string): boolean {
  if (!host.endsWith(PRODUCT_SUFFIX)) return false;
  return DNS_LABEL.test(host.slice(0, -PRODUCT_SUFFIX.length));
}

/** The parsed URL when `raw` is a safe academy target, otherwise null. */
export function safeAcademyUrl(raw: unknown): URL | null {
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
  return isCourtmastrSubdomain(url.hostname) ? url : null;
}

/** The academy's sign-in page (hub-flagged), or null when the host is not an allowed target. */
export function academyLoginUrl(host: string): string | null {
  const url = safeAcademyUrl(`https://${host}/login`);
  if (!url || url.pathname !== "/login" || url.search || url.hash) return null;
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
    if (typeof host !== "string" || !isCourtmastrSubdomain(host)) return null;
    // The first picker release stored the mock BLNO slug on this device.
    const academyHost = host === "blno.courtmastr.com" ? "blno-academy.courtmastr.com" : host;
    return {
      host: academyHost,
      name: typeof name === "string" && name ? name : academyHost,
      autoOpen: autoOpen === true,
    };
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
