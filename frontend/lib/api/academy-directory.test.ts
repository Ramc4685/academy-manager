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
    expect(searchMockDirectory({}).items.map((a) => a.slug)).toEqual(["blno", "demo"]);
    for (const academy of MOCK_DIRECTORY) expect(academyLoginUrl(academy.host)).not.toBeNull();
  });

  it("filters by name or city", () => {
    expect(searchMockDirectory({ q: "bloomington" }).items.map((a) => a.slug)).toEqual(["blno"]);
    expect(searchMockDirectory({ q: "nothing-matches" }).items).toEqual([]);
  });
});
