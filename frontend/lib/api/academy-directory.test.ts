import { describe, expect, it } from "vitest";

import { MOCK_DIRECTORY, directoryPath, searchMockDirectory } from "./academy-directory";
import { academyLoginUrl } from "@/lib/academy-hub/targets";

describe("directoryPath", () => {
  it("builds the backend query string", () => {
    expect(directoryPath({})).toBe("/public/directory");
    expect(directoryPath({ q: "  blno ", limit: 20, cursor: "c1" })).toBe(
      "/public/directory?q=blno&limit=20&cursor=c1",
    );
  });

  it("encodes search text", () => {
    expect(directoryPath({ q: "a&b=c" })).toBe("/public/directory?q=a%26b%3Dc");
  });
});

describe("mock directory", () => {
  it("lists BLNO and Demo, and every host is an allowed target", () => {
    expect(searchMockDirectory({}).items.map((a) => a.slug)).toEqual(["blno", "demo-academy"]);
    for (const academy of MOCK_DIRECTORY) {
      expect(academy.host).toBe(`${academy.slug}.courtmastr.com`);
      expect(academyLoginUrl(academy.host)).not.toBeNull();
    }
  });

  it("filters by name or slug only, like the backend", () => {
    expect(searchMockDirectory({ q: "BLNO acad" }).items.map((a) => a.slug)).toEqual(["blno"]);
    expect(searchMockDirectory({ q: "demo-academy" }).items.map((a) => a.slug)).toEqual(["demo-academy"]);
    expect(searchMockDirectory({ q: "bloomington" }).items).toEqual([]);
    expect(searchMockDirectory({ q: "nothing-matches" }).items).toEqual([]);
  });
});
