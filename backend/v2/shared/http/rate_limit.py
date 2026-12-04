"""Small in-memory rate limiter for public write endpoints.

State is process-local: buckets live in a plain dict on the middleware
instance. Scaling Fly beyond one machine silently voids the limits (each
machine counts independently) — a shared-store limiter is out of scope
here (see GAPS.md #3).
"""

from __future__ import annotations

import ipaddress
import time
from collections.abc import Awaitable, Callable, Collection
from math import ceil

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp

from backend.v2.shared.http.client_ip import configured_proxy_secret, presents_proxy_secret

Clock = Callable[[], float]

_PUBLIC_WRITE_PATHS = {
    ("POST", "/api/v2/register/parent"),
    ("POST", "/api/v2/register/parent/verification-email"),
    ("POST", "/api/v2/parent/onboarding/start"),
    # Anonymous "forgot password": mails a reset link; per-mailbox cooldown in
    # the use case, this caps one client spraying many addresses.
    ("POST", "/api/v2/password-reset"),
    # Anonymous public trial request (public tenant page, Lane B4). Tighter
    # per-IP window in _PATH_LIMIT_OVERRIDES, plus a per-host ceiling below.
    ("POST", "/api/v2/public/trial-requests"),
}

# Paths with their own (limit, window_seconds), overriding the instance
# defaults. The Stripe webhook ceiling is deliberately high: signature
# verification already rejects garbage, this only caps volumetric abuse,
# and Stripe retries with backoff on 429 so no event is lost.
_PATH_LIMIT_OVERRIDES: dict[tuple[str, str], tuple[int, int]] = {
    ("POST", "/api/v2/parent/webhooks/stripe"): (600, 60),
    # Anonymous public academy page read (public tenant page, Lane B2). A
    # marketing page a real visitor reloads and shares, so a generous
    # per-client ceiling that still caps scraping and volumetric abuse.
    ("GET", "/api/v2/public/academy"): (120, 60),
    # A real family submits the trial form once, maybe a few times while
    # fixing a typo: 10 per client IP per 10 minutes.
    ("POST", "/api/v2/public/trial-requests"): (10, 600),
    # Admin-only People CRM duplicate warning (Phase 4c): the Add family,
    # Add user and Add contact forms call it on email/phone blur. Generous
    # for a person typing, but caps a script walking emails through it.
    ("POST", "/api/v2/admin/people/duplicate-check"): (60, 60),
    # Admin-only CSV family import (roadmap L8a): each preview parses up to
    # 1 MB and runs a duplicate check per family; nobody previews more than
    # a few files a minute.
    ("POST", "/api/v2/admin/imports/families/preview"): (10, 60),
    ("POST", "/api/v2/admin/imports/families/commit"): (10, 60),
    ("POST", "/api/v2/admin/imports/families/map-columns"): (10, 60),
    ("POST", "/api/v2/admin/schedule/suggest-no-class-dates"): (10, 60),
}

# Second, per-HOST ceiling for anonymous writes that land on one academy
# (Lane B4): caps a flood spread across many client IPs against a single
# academy's inbox. Checked only after the per-IP limit passes, so one client
# cannot spend the host's whole budget. Keyed on the host the tenant
# resolver reads (``x-forwarded-host`` else ``host``), normalised. In
# production ``single_academy`` mode every host maps to one academy, so a
# client rotating Host headers still meets its own per-IP limit first.
_PER_HOST_LIMITS: dict[tuple[str, str], tuple[int, int]] = {
    ("POST", "/api/v2/public/trial-requests"): (100, 600),
}

# Anonymous GETs whose last path segment is a secret (L5B certificate share
# links): one (limit, window) and ONE bucket per client for the whole prefix,
# so a client walking tokens shares a single budget instead of one per token.
_PREFIX_LIMITS: dict[tuple[str, str], tuple[int, int]] = {
    ("GET", "/api/v2/public/certificates/"): (60, 60),
    # iPhones poll from the phone, but Google and Outlook fetch every
    # subscribed feed from a small shared IP pool, so this per-IP ceiling is
    # high. Guessing stays hopeless: each link carries a 32-char HMAC.
    # shortcut: one fixed ceiling; allowlist provider ranges if 429s appear.
    ("GET", "/api/v2/calendar-feed/"): (600, 60),
}

_PROXY_AUTH_HEADER = "x-cm-proxy-auth"

# Authenticated parent endpoints where every accepted request creates a real
# Stripe Checkout/Portal session. Limited per authenticated user (issue #546):
# a scripted parent looping one of these would otherwise burn the platform-wide
# Stripe API budget and break checkout for every academy. Exact-match POSTs;
# the invoice-pay retry path carries an id and is matched structurally in
# `_is_stripe_session_path`.
_STRIPE_SESSION_PATHS = {
    "/api/v2/parent/checkout/start",
    "/api/v2/parent/autopay/start",
    "/api/v2/parent/billing/portal",
    "/api/v2/parent/invoices/pay-balance",
}

_INVOICE_PAY_PREFIX = "/api/v2/parent/invoices/"
_INVOICE_PAY_SUFFIX = "/pay"


def _is_stripe_session_path(method: str, path: str) -> bool:
    if method != "POST":
        return False
    if path in _STRIPE_SESSION_PATHS:
        return True
    # POST /api/v2/parent/invoices/{invoice_id}/pay
    return (
        path.startswith(_INVOICE_PAY_PREFIX)
        and path.endswith(_INVOICE_PAY_SUFFIX)
        and len(path) > len(_INVOICE_PAY_PREFIX) + len(_INVOICE_PAY_SUFFIX)
    )


def request_host(request: Request) -> str:
    """The host the tenant resolver reads, lower-cased, port and trailing dot dropped.

    ``x-forwarded-host`` counts only when the request carries the proxy shared
    secret, the same rule the tenant resolver applies. A direct caller cannot
    otherwise name another academy's host and spend its per-host ceiling.
    """
    forwarded = request.headers.get("x-forwarded-host") if _from_trusted_proxy(request) else None
    raw = forwarded or request.headers.get("host") or ""
    host = raw.split(",")[0].strip().lower()
    if host.startswith("["):  # IPv6 literal
        host = host.split("]")[0] + "]"
    else:
        host = host.split(":")[0]
    return host.rstrip(".") or "unknown"


def _from_trusted_proxy(request: Request) -> bool:
    secret = configured_proxy_secret(request)
    if secret is None:
        # No secret configured (local dev, tests): there is no proxy to
        # distinguish from, so keep the forwarded host as before.
        return True
    return presents_proxy_secret(request, secret)


def _rate_key_for_ip(address: str) -> str:
    """One key per IPv4 address, one per IPv6 /64.

    A single subscriber routinely holds a whole /64, so keying on the full
    IPv6 address would hand it 2**64 separate buckets.
    """
    try:
        parsed = ipaddress.ip_address(address.strip())
    except ValueError:
        return address
    if isinstance(parsed, ipaddress.IPv6Address):
        if parsed.ipv4_mapped is not None:
            return str(parsed.ipv4_mapped)
        return str(ipaddress.ip_network((parsed, 64), strict=False))
    return str(parsed)


class InMemoryRateLimitMiddleware(BaseHTTPMiddleware):
    """Process-local fixed-window limiter for unauthenticated public writes.

    Client keying (behind Fly + the Cloudflare-hosted BFF proxy,
    ``request.client.host`` is the proxy hop, not the end client):

    1. If the request carries ``x-cm-proxy-auth`` matching the configured
       proxy shared secret → trust ``CF-Connecting-IP`` (the end-client IP
       Cloudflare stamped; the BFF proxy forwards it unchanged).
    2. Else → ``Fly-Client-IP`` (stamped by Fly's edge; unforgeable by the
       client, correct for direct-to-Fly hits).
    3. Else → ``request.client.host`` (local dev/tests), else ``"unknown"``.

    A direct client without the secret is keyed by its own Fly-Client-IP no
    matter what headers it forges.
    """

    def __init__(
        self,
        app,
        *,
        limit: int = 20,
        window_seconds: int = 60,
        max_buckets: int = 10_000,
        clock: Clock | None = None,
        proxy_shared_secret: str | None = None,
    ) -> None:
        super().__init__(app)
        self._limit = limit
        self._window_seconds = window_seconds
        self._max_buckets = max_buckets
        self._clock = clock or time.monotonic
        self._proxy_shared_secret = proxy_shared_secret
        # key -> (window_started_at, count, window_seconds)
        self._buckets: dict[tuple[str, str], tuple[float, int, int]] = {}

    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        limit_window = self._limit_for(request)
        if limit_window is None:
            return await call_next(request)
        limit, window_seconds = limit_window

        now = self._clock()
        self._evict_expired(now)
        path = self._prefix_for(request) or request.url.path
        client_bucket = (self._client_key(request), path)
        counted = {client_bucket}
        retry_after = self._hit(client_bucket, limit, window_seconds, now)
        if retry_after is None:
            host_limit = _PER_HOST_LIMITS.get((request.method.upper(), path))
            if host_limit is not None:
                host_bucket = ("host:" + request_host(request), path)
                counted.add(host_bucket)
                retry_after = self._hit(host_bucket, host_limit[0], host_limit[1], now)
        self._evict_over_capacity(keep=counted)
        if retry_after is None:
            return await call_next(request)

        return JSONResponse(
            status_code=429,
            content={
                "error": {
                    "code": "rate_limit_exceeded",
                    "message": "Too many requests. Please try again later.",
                    "details": {"retry_after_seconds": retry_after},
                }
            },
            headers={"Retry-After": str(retry_after)},
        )

    def _hit(self, key: tuple[str, str], limit: int, window_seconds: int, now: float) -> int | None:
        """Count one request against ``key``; the Retry-After seconds when over."""
        window_started_at, count, _ = self._buckets.get(key, (now, 0, window_seconds))
        elapsed = now - window_started_at
        if elapsed >= window_seconds:
            window_started_at = now
            count = 0
            elapsed = 0.0
        count += 1
        self._buckets[key] = (window_started_at, count, window_seconds)
        if count <= limit:
            return None
        return max(1, ceil(window_seconds - elapsed))

    @staticmethod
    def _prefix_for(request: Request) -> str | None:
        method = request.method.upper()
        for prefix_method, prefix in _PREFIX_LIMITS:
            if method == prefix_method and request.url.path.startswith(prefix):
                return prefix
        return None

    def _limit_for(self, request: Request) -> tuple[int, int] | None:
        prefix = self._prefix_for(request)
        if prefix is not None:
            return _PREFIX_LIMITS[(request.method.upper(), prefix)]
        method_path = (request.method.upper(), request.url.path)
        override = _PATH_LIMIT_OVERRIDES.get(method_path)
        if override is not None:
            return override
        if method_path in _PUBLIC_WRITE_PATHS:
            return (self._limit, self._window_seconds)
        if (
            request.method.upper() == "PATCH"
            and request.url.path.startswith("/api/v2/parent/onboarding/")
            and not request.url.path.endswith("/status")
        ):
            return (self._limit, self._window_seconds)
        return None

    def _client_key(self, request: Request) -> str:
        # Truthy check: an empty-string secret must never validate (an empty
        # x-cm-proxy-auth header would pass compare_digest against it).
        if presents_proxy_secret(request, self._proxy_shared_secret):
            cf_connecting_ip = request.headers.get("cf-connecting-ip")
            if cf_connecting_ip:
                return _rate_key_for_ip(cf_connecting_ip)
        fly_client_ip = request.headers.get("fly-client-ip")
        if fly_client_ip:
            return _rate_key_for_ip(fly_client_ip)
        if request.client is not None:
            return _rate_key_for_ip(request.client.host)
        return "unknown"

    def _evict_expired(self, now: float) -> None:
        expired = [
            key
            for key, (window_started_at, _, window_seconds) in self._buckets.items()
            if now - window_started_at >= window_seconds
        ]
        for key in expired:
            self._buckets.pop(key, None)

    def _evict_over_capacity(self, keep: Collection[tuple[str, str]] = ()) -> None:
        overflow = len(self._buckets) - self._max_buckets
        if overflow <= 0:
            return
        # Least-hit first, then oldest: a flood of one-request keys must not
        # push out (and so reset) a bucket that is busy counting real traffic.
        # The buckets this request just counted are never the ones dropped.
        coldest = sorted(
            (item for item in self._buckets.items() if item[0] not in keep),
            key=lambda item: (item[1][1], item[1][0]),
        )
        for key, _ in coldest[:overflow]:
            self._buckets.pop(key, None)


class StripeSessionRateLimitMiddleware(BaseHTTPMiddleware):
    """Process-local fixed-window limiter for Stripe-session-creating routes.

    Keyed by the authenticated user (``request.state.auth_claims.user_id``),
    so it must run *after* ``TenancyMiddleware`` has attached claims — wire it
    with ``app.add_middleware`` **before** the tenancy middleware (Starlette
    ordering: last added runs first). Requests without claims are passed
    through untouched: the route's own auth dependency answers 401 before any
    Stripe call is made, so they cannot burn Stripe budget.

    Same process-local caveat as `InMemoryRateLimitMiddleware` (GAPS.md #3):
    scaling beyond one machine multiplies the effective limit per user by the
    machine count, which still caps volumetric abuse.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        limit: int = 10,
        window_seconds: int = 60,
        max_buckets: int = 10_000,
        clock: Clock | None = None,
    ) -> None:
        super().__init__(app)
        self._limit = limit
        self._window_seconds = window_seconds
        self._max_buckets = max_buckets
        self._clock = clock or time.monotonic
        # (user_id, path) -> (window_started_at, count)
        self._buckets: dict[tuple[str, str], tuple[float, int]] = {}

    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if not _is_stripe_session_path(request.method.upper(), request.url.path):
            return await call_next(request)

        claims = getattr(request.state, "auth_claims", None)
        user_id = getattr(claims, "user_id", None)
        if not user_id:
            return await call_next(request)

        key = (user_id, request.url.path)
        now = self._clock()
        self._evict_expired(now)
        window_started_at, count = self._buckets.get(key, (now, 0))
        elapsed = now - window_started_at
        if elapsed >= self._window_seconds:
            window_started_at = now
            count = 0
            elapsed = 0.0

        count += 1
        self._buckets[key] = (window_started_at, count)
        self._evict_over_capacity()
        if count <= self._limit:
            return await call_next(request)

        retry_after = max(1, ceil(self._window_seconds - elapsed))
        return JSONResponse(
            status_code=429,
            content={
                "error": {
                    "code": "rate_limit_exceeded",
                    "message": "Too many requests. Please try again later.",
                    "details": {"retry_after_seconds": retry_after},
                }
            },
            headers={"Retry-After": str(retry_after)},
        )

    def _evict_expired(self, now: float) -> None:
        expired = [
            key
            for key, (window_started_at, _) in self._buckets.items()
            if now - window_started_at >= self._window_seconds
        ]
        for key in expired:
            self._buckets.pop(key, None)

    def _evict_over_capacity(self) -> None:
        overflow = len(self._buckets) - self._max_buckets
        if overflow <= 0:
            return
        oldest = sorted(self._buckets.items(), key=lambda item: item[1][0])
        for key, _ in oldest[:overflow]:
            self._buckets.pop(key, None)
