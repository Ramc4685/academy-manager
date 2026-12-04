import { afterEach, describe, expect, it, vi } from "vitest";

import {
  buildProxyHeaders,
  buildProxyResponseHeaders,
  buildUpstreamPath,
} from "./proxy-headers";

describe("buildProxyHeaders proxy auth", () => {
  afterEach(() => {
    vi.unstubAllEnvs();
  });

  it("strips an inbound x-cm-proxy-auth header so clients cannot inject it", () => {
    vi.stubEnv("BFF_PROXY_SHARED_SECRET", "");
    const inbound = new Headers({ "x-cm-proxy-auth": "client-forged" });

    const headers = buildProxyHeaders(inbound, "https:");

    expect(headers.get("x-cm-proxy-auth")).toBeNull();
  });

  it("sets x-cm-proxy-auth from the server-held secret when configured", () => {
    vi.stubEnv("BFF_PROXY_SHARED_SECRET", "server-secret");
    const inbound = new Headers({ "x-cm-proxy-auth": "client-forged" });

    const headers = buildProxyHeaders(inbound, "https:");

    expect(headers.get("x-cm-proxy-auth")).toBe("server-secret");
  });

  it("forwards CF-Connecting-IP unchanged", () => {
    vi.stubEnv("BFF_PROXY_SHARED_SECRET", "server-secret");
    const inbound = new Headers({ "cf-connecting-ip": "203.0.113.10" });

    const headers = buildProxyHeaders(inbound, "https:");

    expect(headers.get("cf-connecting-ip")).toBe("203.0.113.10");
  });
});

describe("buildProxyHeaders identity", () => {
  it("never promotes the identity cookie to a bearer token", () => {
    const inbound = new Headers({
      cookie: "__cm_identity=stolen-token; theme=dark",
    });

    const headers = buildProxyHeaders(inbound, "https:");

    expect(headers.get("authorization")).toBeNull();
    expect(headers.get("x-courtmastr-auth")).toBeNull();
    expect(headers.get("cookie")).toBe("theme=dark");
  });

  it("bridges the identity header the page script sent", () => {
    const inbound = new Headers({ "x-courtmastr-identity": "tok" });

    const headers = buildProxyHeaders(inbound, "https:");

    expect(headers.get("authorization")).toBe("Bearer tok");
    expect(headers.get("x-courtmastr-identity")).toBeNull();
  });

  it("drops client-sent internal tenant headers", () => {
    vi.stubEnv("BFF_PROXY_SHARED_SECRET", "server-secret");
    const inbound = new Headers({
      "x-internal-tenant-id": "acad_other",
      "X-Internal-Academy-Id": "acad_other",
    });

    const headers = buildProxyHeaders(inbound, "https:");

    expect(headers.get("x-internal-tenant-id")).toBeNull();
    expect(headers.get("x-internal-academy-id")).toBeNull();
    vi.unstubAllEnvs();
  });
});

describe("request id propagation", () => {
  it("mints a request id when none is inbound and forwards it on the response", () => {
    const outbound = buildProxyHeaders(new Headers(), "https:");
    const requestId = outbound.get("x-request-id");

    expect(requestId).toMatch(/^[A-Za-z0-9._-]{1,128}$/);

    const response = buildProxyResponseHeaders(new Headers(), requestId);
    expect(response.get("x-request-id")).toBe(requestId);
  });

  it("prefers the upstream echo over the minted id and drops an invalid echo", () => {
    expect(
      buildProxyResponseHeaders(
        new Headers({ "x-request-id": "from-backend" }),
        "minted",
      ).get("x-request-id"),
    ).toBe("from-backend");
    expect(
      buildProxyResponseHeaders(
        new Headers({ "x-request-id": "bad value" }),
        "minted",
      ).get("x-request-id"),
    ).toBe("minted");
  });

  it("mints distinct ids per request", () => {
    const a = buildProxyHeaders(new Headers(), "https:").get("x-request-id");
    const b = buildProxyHeaders(new Headers(), "https:").get("x-request-id");
    expect(a).not.toBe(b);
  });

  it("drops upstream content-encoding and content-length (body is re-streamed decoded)", () => {
    const response = buildProxyResponseHeaders(
      new Headers({
        "content-encoding": "gzip",
        "content-length": "123",
        "content-type": "application/json",
      }),
    );
    expect(response.get("content-encoding")).toBeNull();
    expect(response.get("content-length")).toBeNull();
    expect(response.get("content-type")).toBe("application/json");
  });
});

describe("buildUpstreamPath", () => {
  it("keeps ordinary API paths, encoding each segment", () => {
    expect(
      buildUpstreamPath(["admin", "invoices", "01JABCDEF", "charge"]),
    ).toBe("/api/v2/admin/invoices/01JABCDEF/charge");
    expect(buildUpstreamPath(["calendar-feed", "tok_en-123.ics"])).toBe(
      "/api/v2/calendar-feed/tok_en-123.ics",
    );
    expect(buildUpstreamPath(["me", "devices", "fcm:tok+en@x"])).toBe(
      "/api/v2/me/devices/fcm%3Atok%2Ben%40x",
    );
  });

  it("refuses dot and empty segments, including ones padded with tabs or newlines", () => {
    for (const path of [
      ["..", "..", "openapi.json"],
      ["admin", "."],
      ["admin", ""],
      [".\t.", ".\t.", "docs"],
      [".\n.", "docs"],
    ]) {
      expect(buildUpstreamPath(path)).toBeNull();
    }
  });

  it("cannot be steered out of /api/v2/ or into a query by a decoded segment", () => {
    const origin = "https://api.example.test";
    for (const path of [
      ["../../openapi.json"],
      ["admin", "users?role=owner"],
      ["admin", "a#b"],
      ["admin", "..%2F..%2Fdocs"],
      ["admin", "a\\b"],
    ]) {
      const built = buildUpstreamPath(path);
      expect(built).not.toBeNull();
      const url = new URL(built as string, origin);
      expect(url.origin).toBe(origin);
      expect(
        url.pathname.startsWith("/api/v2/admin") ||
          url.pathname.startsWith("/api/v2/..%2F"),
      ).toBe(true);
      expect(url.search).toBe("");
      expect(url.hash).toBe("");
    }
  });
});
