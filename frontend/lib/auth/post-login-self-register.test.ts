import { describe, expect, it, vi } from "vitest";

import { selfRegisterIfEligible } from "./post-login-self-register";

const notFound = Object.assign(new Error("Request failed"), {
  status: 401,
  code: "Auth.NotAuthenticated",
  details: { reason: "Identity.UserNotFound" },
});

describe("post-login self-registration", () => {
  it("registers a new Sign in with Apple user and forwards Apple's name", async () => {
    const register = vi.fn().mockResolvedValue({});
    const registered = await selfRegisterIfEligible(
      notFound,
      { emailVerified: true, displayName: "Jane Appleseed", providerData: [{ providerId: "apple.com" }] },
      register,
    );
    expect(registered).toBe(true);
    expect(register).toHaveBeenCalledWith({ displayName: "Jane Appleseed" });
  });

  it("registers an Apple user who withheld their name without asking for it", async () => {
    const register = vi.fn().mockResolvedValue({});
    await selfRegisterIfEligible(
      notFound,
      { emailVerified: true, displayName: null, providerData: [{ providerId: "apple.com" }] },
      register,
    );
    expect(register).toHaveBeenCalledWith({ displayName: null });
  });

  it("keeps the no-account error for Google", async () => {
    const register = vi.fn();
    const registered = await selfRegisterIfEligible(
      notFound,
      { emailVerified: true, displayName: "G", providerData: [{ providerId: "google.com" }] },
      register,
    );
    expect(registered).toBe(false);
    expect(register).not.toHaveBeenCalled();
  });

  it("propagates a registration failure to the caller", async () => {
    const register = vi.fn().mockRejectedValue(new Error("boom"));
    await expect(
      selfRegisterIfEligible(
        notFound,
        { emailVerified: true, providerData: [{ providerId: "apple.com" }] },
        register,
      ),
    ).rejects.toThrow("boom");
  });
});
