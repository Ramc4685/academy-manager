"""Rate-limit keys a caller must not be able to multiply or redirect."""

from __future__ import annotations

from types import SimpleNamespace

from starlette.requests import Request

from backend.v2.shared.http.rate_limit import (
    InMemoryRateLimitMiddleware,
    _rate_key_for_ip,
    request_host,
)


def _request(headers: dict[str, str], *, secret: str | None) -> Request:
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/v2/public/trial-requests",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
        "app": SimpleNamespace(state=SimpleNamespace(proxy_shared_secret=secret)),
        "client": ("10.0.0.1", 1234),
    }
    return Request(scope)


def test_ipv6_addresses_in_one_slash_64_share_a_key() -> None:
    first = _rate_key_for_ip("2001:db8:1:2:aaaa::1")
    second = _rate_key_for_ip("2001:db8:1:2:bbbb::9")

    assert first == second == "2001:db8:1:2::/64"
    assert _rate_key_for_ip("2001:db8:1:3::1") != first


def test_ipv4_and_mapped_ipv4_keep_one_key_per_address() -> None:
    assert _rate_key_for_ip("203.0.113.7") == "203.0.113.7"
    assert _rate_key_for_ip("::ffff:203.0.113.7") == "203.0.113.7"
    assert _rate_key_for_ip("not-an-ip") == "not-an-ip"


def test_forwarded_host_is_ignored_without_the_proxy_secret() -> None:
    request = _request(
        {"host": "api.example.test", "x-forwarded-host": "victim.courtmastr.com"},
        secret="s3cret",
    )

    assert request_host(request) == "api.example.test"


def test_forwarded_host_counts_with_the_proxy_secret() -> None:
    request = _request(
        {
            "host": "api.example.test",
            "x-forwarded-host": "Tenant.courtmastr.com:443",
            "x-cm-proxy-auth": "s3cret",
        },
        secret="s3cret",
    )

    assert request_host(request) == "tenant.courtmastr.com"


def test_forwarded_host_is_kept_when_no_secret_is_configured() -> None:
    request = _request({"host": "localhost", "x-forwarded-host": "blno.localhost"}, secret=None)

    assert request_host(request) == "blno.localhost"


def test_a_flood_of_single_hit_keys_does_not_evict_a_busy_bucket() -> None:
    limiter = InMemoryRateLimitMiddleware(app=lambda *_: None, max_buckets=5)
    busy = ("host:tenant", "/p")
    for _ in range(50):
        limiter._hit(busy, 100, 600, now=0.0)
    for index in range(20):
        key = (f"ip-{index}", "/p")
        limiter._hit(key, 10, 600, now=float(index + 1))
        limiter._evict_over_capacity(keep={key})
        assert key in limiter._buckets

    assert limiter._buckets[busy][1] == 50
    assert len(limiter._buckets) == 5


def test_the_bucket_just_counted_survives_even_when_it_is_the_coldest() -> None:
    limiter = InMemoryRateLimitMiddleware(app=lambda *_: None, max_buckets=2)
    for name in ("a", "b"):
        for _ in range(5):
            limiter._hit((name, "/p"), 100, 600, now=0.0)
    fresh = ("fresh", "/p")
    limiter._hit(fresh, 10, 600, now=1.0)

    limiter._evict_over_capacity(keep={fresh})

    assert fresh in limiter._buckets
    assert len(limiter._buckets) == 2
