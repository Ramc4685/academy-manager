import { describe, expect, it } from "vitest";

import { isParentNameMissing } from "@/lib/format/parent-name";

describe("isParentNameMissing", () => {
  it("treats blank and email-only names as missing", () => {
    expect(isParentNameMissing(null, "a@example.com")).toBe(true);
    expect(isParentNameMissing("  ", "a@example.com")).toBe(true);
    expect(isParentNameMissing("A@Example.com ", "a@example.com")).toBe(true);
  });

  it("keeps a real name", () => {
    expect(isParentNameMissing("Avery Quinn", "a@example.com")).toBe(false);
    expect(isParentNameMissing("Avery Quinn", null)).toBe(false);
  });
});
