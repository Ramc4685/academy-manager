import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  signInWithCredential: vi.fn(),
  updateProfile: vi.fn(),
  nativeSignIn: vi.fn(),
  auth: { currentUser: null as unknown, authStateReady: vi.fn() },
}));

vi.mock("firebase/app", () => ({
  getApps: () => [{}],
  initializeApp: vi.fn(),
}));

vi.mock("firebase/auth", async (importOriginal) => ({
  ...(await importOriginal<typeof import("firebase/auth")>()),
  getAuth: () => mocks.auth,
  signInWithCredential: mocks.signInWithCredential,
  updateProfile: mocks.updateProfile,
}));

vi.mock("@/lib/auth/native-sign-in", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/auth/native-sign-in")>()),
  nativeSignIn: mocks.nativeSignIn,
}));

import { currentUserIsAppleAccount, signInWithApple } from "./firebase";

describe("signInWithApple (App Review Guideline 4)", () => {
  beforeEach(() => {
    mocks.signInWithCredential.mockReset();
    mocks.updateProfile.mockReset();
    mocks.nativeSignIn.mockReset();
  });

  it("keeps Apple's first-authorization name on the Firebase profile", async () => {
    const user = { displayName: null };
    mocks.nativeSignIn.mockResolvedValue({ credential: {}, displayName: "Jane Appleseed" });
    mocks.signInWithCredential.mockResolvedValue({ user });
    mocks.updateProfile.mockResolvedValue(undefined);

    const result = await signInWithApple();

    expect(mocks.updateProfile).toHaveBeenCalledWith(user, { displayName: "Jane Appleseed" });
    expect(result.displayName).toBe("Jane Appleseed");
  });

  it("still signs in and returns the name when the profile write fails", async () => {
    mocks.nativeSignIn.mockResolvedValue({ credential: {}, displayName: "Jane Appleseed" });
    mocks.signInWithCredential.mockResolvedValue({ user: { displayName: null } });
    mocks.updateProfile.mockRejectedValue(new Error("network"));

    const result = await signInWithApple();

    expect(result.displayName).toBe("Jane Appleseed");
  });

  it("falls back to a name stored by an earlier Apple sign-in", async () => {
    mocks.nativeSignIn.mockResolvedValue({ credential: {}, displayName: null });
    mocks.signInWithCredential.mockResolvedValue({ user: { displayName: "Jane Appleseed" } });

    const result = await signInWithApple();

    expect(mocks.updateProfile).not.toHaveBeenCalled();
    expect(result.displayName).toBe("Jane Appleseed");
  });

  it("treats a blank stored name as no name", async () => {
    mocks.nativeSignIn.mockResolvedValue({ credential: {}, displayName: null });
    mocks.signInWithCredential.mockResolvedValue({ user: { displayName: "  " } });

    expect((await signInWithApple()).displayName).toBeNull();
  });

  it("returns no name when Apple sent none and none is stored", async () => {
    mocks.nativeSignIn.mockResolvedValue({ credential: {}, displayName: null });
    mocks.signInWithCredential.mockResolvedValue({ user: { displayName: null } });

    expect((await signInWithApple()).displayName).toBeNull();
  });
});

describe("currentUserIsAppleAccount", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    mocks.auth.currentUser = null;
  });

  it("waits for Firebase to restore its user before checking the provider", async () => {
    // Cold app open: the BFF cookie authenticated the API, Firebase is still restoring.
    vi.stubGlobal("window", {});
    mocks.auth.authStateReady.mockImplementation(async () => {
      mocks.auth.currentUser = { providerData: [{ providerId: "apple.com" }] };
    });

    await expect(currentUserIsAppleAccount()).resolves.toBe(true);
  });

  it("is false for a non-Apple account", async () => {
    vi.stubGlobal("window", {});
    mocks.auth.authStateReady.mockImplementation(async () => {
      mocks.auth.currentUser = { providerData: [{ providerId: "password" }] };
    });

    await expect(currentUserIsAppleAccount()).resolves.toBe(false);
  });

  it("is false during SSR", async () => {
    await expect(currentUserIsAppleAccount()).resolves.toBe(false);
  });
});
