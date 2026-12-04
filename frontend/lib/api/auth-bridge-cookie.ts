const BFF_IDENTITY_COOKIE = "__cm_identity";

// A presence marker for the edge middleware ("a session exists"), never the
// token itself: the proxy does not read it as a credential, and keeping the
// Firebase ID token out of a JS-readable cookie keeps it out of every request
// the browser makes to the site.
export function setBffIdentityCookie(): void {
  if (typeof document === "undefined") return;
  document.cookie = `${BFF_IDENTITY_COOKIE}=1; ${baseCookieAttributes(3600)}`;
}

export function clearBffIdentityCookie(): void {
  if (typeof document === "undefined") return;
  document.cookie = `${BFF_IDENTITY_COOKIE}=; ${baseCookieAttributes(0)}`;
}

function baseCookieAttributes(maxAgeSeconds: number): string {
  const secure =
    typeof window !== "undefined" && window.location.protocol === "https:"
      ? "; Secure"
      : "";
  return `Path=/; SameSite=Strict; Max-Age=${maxAgeSeconds}${secure}`;
}
