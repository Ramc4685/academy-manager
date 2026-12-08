import { beforeEach, describe, expect, it, vi } from "vitest";

import { registerParentBody, registerPublicParent } from "./registration";
import * as client from "./client";

describe("registerPublicParent (Sign in with Apple, App Review Guideline 4)", () => {
  beforeEach(() => vi.restoreAllMocks());

  it("forwards the name Apple supplied so the parent never types it", async () => {
    const spy = vi.spyOn(client, "apiFetch").mockResolvedValue({} as never);

    await registerPublicParent({ displayName: "  Jane Appleseed " });

    expect(spy).toHaveBeenCalledWith(
      "/register/parent",
      expect.objectContaining({ method: "POST", body: JSON.stringify({ display_name: "Jane Appleseed" }) }),
    );
  });

  it("sends an empty body when there is no name (other providers, withheld name)", async () => {
    const spy = vi.spyOn(client, "apiFetch").mockResolvedValue({} as never);

    await registerPublicParent();

    expect(spy).toHaveBeenCalledWith("/register/parent", expect.objectContaining({ body: "{}" }));
  });

  it("drops blank names", () => {
    expect(registerParentBody("   ")).toEqual({});
    expect(registerParentBody(null)).toEqual({});
  });
});
