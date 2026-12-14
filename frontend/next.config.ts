import type { NextConfig } from "next";
import withSerwistInit from "@serwist/next";

import { CANONICAL_HOST_REDIRECTS } from "./lib/canonical-host";

const withSerwist = withSerwistInit({
  swSrc: "app/sw.ts",
  swDest: "public/sw.js",
  cacheOnNavigation: true,
  reloadOnOnline: false,
  disable: process.env.NODE_ENV === "development",
});

const FIREBASE_AUTH_HELPER_ORIGIN = `https://${
  process.env.NEXT_PUBLIC_FIREBASE_PROJECT_ID ?? "academy-courtmastr"
}.firebaseapp.com`;

// Firebase Hosting site that serves academy logos while the project is on the
// Spark plan (no Storage bucket, so the logo upload endpoint answers 503).
const FIREBASE_HOSTING_ORIGIN = `https://${
  process.env.NEXT_PUBLIC_FIREBASE_PROJECT_ID ?? "academy-courtmastr"
}.web.app`;

const IS_DEV = process.env.NODE_ENV === "development";

// Report-Only rollout first (QW5): watch for violations in staging/prod, then
// flip the header name to Content-Security-Policy once clean.
// 'unsafe-inline' in script-src is required by the Next.js inline bootstrap
// until nonces are wired. Stripe is hosted-Checkout via a full-page
// `location.href` redirect — a top-level navigation CSP does not restrict —
// so no js.stripe.com script-src or frame-src is needed; form-action lists
// checkout.stripe.com only as defense-in-depth for future <form> posts.
// Cloudflare Web Analytics is auto-injected at the zone level (see the
// beacon.min.js handler in app/sw.ts): its loader needs script-src and its
// RUM POST (cloudflareinsights.com/cdn-cgi/rum) needs connect-src.
// Sentry (@sentry/browser, DSN-gated) posts envelopes to the project's
// *.ingest.us.sentry.io host, so that pattern is in connect-src too.
// Dev additions: 'unsafe-eval' (React refresh), ws:/localhost (HMR, emulators).
// frame-ancestors is intentionally absent: it is spec-ignored in report-only
// policies (WebKit logs a console error for it) — X-Frame-Options: DENY covers
// framing until enforcement; add `frame-ancestors 'none'` back when flipping.
// Firebase Google/Apple sign-in (popup and redirect) loads gapi from
// apis.google.com and runs its helper in an iframe on the auth domain: the page
// host itself in proxy mode, else the project's firebaseapp.com origin. Without
// these the policy cannot be enforced without breaking sign-in.
// Cloudflare Turnstile (public trial self-booking, L9) loads its api.js from
// challenges.cloudflare.com and renders the challenge in an iframe there.
// report-uri makes the policy observable (WebKit treats a report-only policy
// with no reporting destination as a no-op and logs a console error).
const CONTENT_SECURITY_POLICY = [
  "default-src 'self'",
  `script-src 'self' 'unsafe-inline' https://apis.google.com https://static.cloudflareinsights.com https://challenges.cloudflare.com${IS_DEV ? " 'unsafe-eval'" : ""}`,
  "style-src 'self' 'unsafe-inline'",
  `img-src 'self' data: blob: https://firebasestorage.googleapis.com ${FIREBASE_HOSTING_ORIGIN}`,
  "font-src 'self' data:",
  `connect-src 'self' https://identitytoolkit.googleapis.com https://securetoken.googleapis.com https://firebasestorage.googleapis.com https://cloudflareinsights.com https://*.ingest.us.sentry.io${
    IS_DEV ? " ws: http://localhost:* http://127.0.0.1:*" : ""
  }`,
  `frame-src 'self' ${FIREBASE_AUTH_HELPER_ORIGIN} https://challenges.cloudflare.com`,
  "base-uri 'self'",
  "form-action 'self' https://checkout.stripe.com",
  "object-src 'none'",
  "report-uri /api/csp-report",
].join("; ");

// Retired paths that still live in bookmarks (#689). These were server
// components that called `redirect()`, which meant every hit first rendered the
// whole `(admin)` layout — session resolution and shell BFF calls — before the
// redirect signal was thrown. On Cloudflare Workers that authenticated render
// blew the per-request resource ceiling and served `Error 1102` instead of ever
// forwarding. Config redirects are matched before route resolution, so the
// admin layout never renders for these paths.
const RETIRED_ROUTE_REDIRECTS = [
  { source: "/admin/dues", destination: "/admin/payments", permanent: true },
  { source: "/admin/reports/dues", destination: "/admin/payments", permanent: true },
  // #827: the old people routes. Both were already forwards, but they forwarded
  // by rendering the `(admin)` layout and throwing `redirect()` from it —
  // exactly what tripped the Cloudflare Workers resource ceiling on the Dues
  // paths (#689). Matched here, before route resolution, the layout never runs.
  // The page files stay as the fallback for anything that reaches route
  // resolution anyway, and so the route-manifest equality test still passes.
  // Sidebar regroup PR 3: parents left the Staff list, so the bookmark lands on
  // Families. Temporary on purpose: the old 308 to `/admin/users?role=parent`
  // is pinned in some browsers, and a 307 keeps this move reversible.
  // People CRM Phase 1: it lands on the Families view by name, because the
  // bare `/admin/families` becomes the Today view once the People sub-nav
  // lands (engineering spec §1 "Redirects"; the page ignores `?view=` until then).
  { source: "/admin/parents", destination: "/admin/families?view=families", permanent: false },
  // Lane A verify #3: old per-parent bookmarks (`/admin/parents/{id}`) 404ed.
  // The family record opens by any parent id (the page swaps an alias for the
  // canonical id), so the id carries straight over. Temporary for the same
  // reason as the rule above; no app route is added for it.
  { source: "/admin/parents/:parentId", destination: "/admin/families/:parentId", permanent: false },
  { source: "/admin/coaches", destination: "/admin/users?role=coach", permanent: true },
  // #839: the orphan add-user page. One form now — the directory's dialog,
  // which `?add=1` opens.
  { source: "/admin/users/new", destination: "/admin/users?add=1", permanent: true },
  // S19: a typed persona root lands on that persona's home instead of a 404.
  // Temporary so a future landing page can take the path back.
  { source: "/parent", destination: "/parent/dashboard", permanent: false },
  { source: "/coach", destination: "/coach/today", permanent: false },
];

const config: NextConfig = {
  reactStrictMode: true,
  // Dev only: e2e serves the academy hub on 127.0.0.1 (the product host there),
  // and next dev blocks its assets from any origin but localhost by default.
  allowedDevOrigins: ["127.0.0.1"],
  poweredByHeader: false,
  typedRoutes: true,
  images: {
    formats: ["image/avif", "image/webp"],
    remotePatterns: [
      { protocol: "https", hostname: "firebasestorage.googleapis.com" },
    ],
  },
  async headers() {
    return [
      {
        source: "/(.*)",
        headers: [
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "X-Frame-Options", value: "DENY" },
          { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
          { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=()" },
          { key: "Cross-Origin-Opener-Policy", value: "same-origin-allow-popups" },
          {
            key: "Strict-Transport-Security",
            // No `preload` until all subdomains are confirmed HTTPS-only.
            value: "max-age=31536000; includeSubDomains",
          },
        ],
      },
      {
        // Everything except the proxied Firebase auth helper: that document
        // loads Google's own scripts and must be frameable same-origin, so it
        // stays outside our CSP (mirrors the X-Frame-Options carve-out below).
        source: "/((?!__/auth).*)",
        headers: [
          { key: "Content-Security-Policy-Report-Only", value: CONTENT_SECURITY_POLICY },
        ],
      },
      {
        source: "/__/auth/:path*",
        headers: [{ key: "X-Frame-Options", value: "SAMEORIGIN" }],
      },
    ];
  },
  async rewrites() {
    return [
      {
        source: "/__/auth/:path*",
        destination: `${FIREBASE_AUTH_HELPER_ORIGIN}/__/auth/:path*`,
      },
    ];
  },
  async redirects() {
    return [
      // Host canonicalisation first, so a retired path on a legacy host lands
      // on the canonical host before the path rewrite runs.
      ...Object.entries(CANONICAL_HOST_REDIRECTS).map(([sourceHost, destinationHost]) => ({
        source: "/:path*",
        has: [{ type: "host" as const, value: sourceHost }],
        destination: `https://${destinationHost}/:path*`,
        permanent: true,
      })),
      ...RETIRED_ROUTE_REDIRECTS,
    ];
  },
};

export default withSerwist(config);
