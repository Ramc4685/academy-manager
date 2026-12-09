import { describe, expect, it } from "vitest";

import {
  academyLoginUrl,
  isCourtmastrSubdomain,
  readLastAcademy,
  safeAcademyUrl,
  writeLastAcademy,
} from "./targets";

describe("safeAcademyUrl", () => {
  it.each([
    "https://blno-academy.courtmastr.com/login",
    "https://demo-academy.courtmastr.com/auth/invite?token=abc",
    "HTTPS://BLNO-Academy.CourtMastr.com/",
  ])("accepts a courtmastr academy URL: %s", (raw) => {
    expect(safeAcademyUrl(raw)).not.toBeNull();
  });

  it.each([
    ["path trick", "https://evil.com/.courtmastr.com"],
    ["suffix trick", "https://courtmastr.com.evil.com/login"],
    ["lookalike", "https://evilcourtmastr.com/"],
    ["javascript scheme", "javascript:alert(1)"],
    ["javascript with host-looking text", "javascript://blno.courtmastr.com/%0aalert(1)"],
    ["protocol-relative", "//evil.com/login"],
    ["protocol-relative to courtmastr", "//blno-academy.courtmastr.com/login"],
    ["plain http", "http://blno-academy.courtmastr.com/login"],
    ["data URL", "data:text/html,<script>alert(1)</script>"],
    ["relative path", "/login"],
    ["credentials", "https://blno-academy.courtmastr.com@evil.com/"],
    ["userinfo on allowed host", "https://user:pass@blno-academy.courtmastr.com/"],
    ["backslash", "https://evil.com\\@blno-academy.courtmastr.com/"],
    ["single backslash scheme", "https:\\\\evil.com"],
    ["port", "https://blno-academy.courtmastr.com:8443/"],
    ["nested subdomain", "https://a.b.courtmastr.com/"],
    ["bare apex", "https://courtmastr.com/"],
    ["trailing dot", "https://blno-academy.courtmastr.com./"],
    ["IP address", "https://127.0.0.1/"],
    ["leading whitespace scheme", " javascript:alert(1)"],
    ["empty", ""],
    ["custom domain", "https://club.example.org/login"],
  ])("rejects %s", (_label, raw) => {
    expect(safeAcademyUrl(raw)).toBeNull();
  });

  it("rejects non-strings", () => {
    expect(safeAcademyUrl(null)).toBeNull();
    expect(safeAcademyUrl({ toString: () => "https://blno.courtmastr.com" })).toBeNull();
  });

});

describe("isCourtmastrSubdomain", () => {
  it("needs exactly one valid label", () => {
    expect(isCourtmastrSubdomain("blno-academy.courtmastr.com")).toBe(true);
    expect(isCourtmastrSubdomain("-bad.courtmastr.com")).toBe(false);
    expect(isCourtmastrSubdomain(".courtmastr.com")).toBe(false);
    expect(isCourtmastrSubdomain("courtmastr.com")).toBe(false);
  });
});

describe("academyLoginUrl", () => {
  it("builds the tenant login URL", () => {
    expect(academyLoginUrl("blno-academy.courtmastr.com")).toBe(
      "https://blno-academy.courtmastr.com/login?from=hub",
    );
  });

  it("refuses a host that smuggles a path or another host", () => {
    expect(academyLoginUrl("evil.com/x.courtmastr.com")).toBeNull();
    expect(academyLoginUrl("evil.com#.courtmastr.com")).toBeNull();
    expect(academyLoginUrl("evil.com?.courtmastr.com")).toBeNull();
    expect(academyLoginUrl("x.courtmastr.com@evil.com")).toBeNull();
  });

  it("refuses a host that smuggles a query or fragment", () => {
    expect(academyLoginUrl("blno.courtmastr.com/login?next=//evil.com")).toBeNull();
    expect(academyLoginUrl("blno.courtmastr.com/login#x")).toBeNull();
  });
});

describe("last academy storage", () => {
  function memoryStorage() {
    const data = new Map<string, string>();
    return {
      getItem: (k: string) => data.get(k) ?? null,
      setItem: (k: string, v: string) => void data.set(k, v),
      removeItem: (k: string) => void data.delete(k),
    };
  }

  it("round-trips a valid choice", () => {
    const s = memoryStorage();
    writeLastAcademy(s, { host: "blno-academy.courtmastr.com", name: "BLNO", autoOpen: true });
    expect(readLastAcademy(s)).toEqual({
      host: "blno-academy.courtmastr.com",
      name: "BLNO",
      autoOpen: true,
    });
  });

  it("repairs the BLNO host saved by the original picker", () => {
    const s = memoryStorage();
    writeLastAcademy(s, { host: "blno.courtmastr.com", name: "BLNO", autoOpen: true });
    expect(readLastAcademy(s)).toEqual({
      host: "blno-academy.courtmastr.com",
      name: "BLNO",
      autoOpen: true,
    });
  });

  it("drops a tampered host and junk", () => {
    const s = memoryStorage();
    s.setItem("cm.hub.lastAcademy", JSON.stringify({ host: "evil.com", name: "x", autoOpen: true }));
    expect(readLastAcademy(s)).toBeNull();
    s.setItem(
      "cm.hub.lastAcademy",
      JSON.stringify({ host: "a.b.courtmastr.com", name: "x", autoOpen: true }),
    );
    expect(readLastAcademy(s)).toBeNull();
    s.setItem("cm.hub.lastAcademy", "{not json");
    expect(readLastAcademy(s)).toBeNull();
  });

  it("clears the choice", () => {
    const s = memoryStorage();
    writeLastAcademy(s, { host: "blno-academy.courtmastr.com", name: "BLNO", autoOpen: false });
    writeLastAcademy(s, null);
    expect(readLastAcademy(s)).toBeNull();
  });
});
