import { describe, expect, it } from "vitest";

import { directoryPath } from "./academy-directory";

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
