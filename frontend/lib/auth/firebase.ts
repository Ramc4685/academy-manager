"use client";

/**
 * Modular Firebase auth — only the pieces we use, no full SDK import.
 *
 * Per ADR-0001 (modular imports) and ADR-0004 (PWA-friendly auth).
 */

import { FirebaseApp, getApps, initializeApp } from "firebase/app";
import {
  Auth,
  EmailAuthProvider,
  GoogleAuthProvider,
  applyActionCode,
  confirmPasswordReset,
  connectAuthEmulator,
  createUserWithEmailAndPassword,
  getAuth,
  getRedirectResult,
  onAuthStateChanged,
  reauthenticateWithCredential,
  reauthenticateWithPopup,
  signInWithCredential,
  signInWithEmailAndPassword,
  signInWithPopup,
  signInWithRedirect,
  signOut,
  updateProfile,
  verifyPasswordResetCode,
  type User,
} from "firebase/auth";
import { resolveAuthDomain } from "@/lib/auth/auth-domain";
import { shouldUseRedirectForGoogleSignIn } from "@/lib/auth/google-sign-in-mode";
import {
  canUseNativeSignIn,
  isAppleAccount,
  nativeCredential,
  nativeSignIn,
  shouldOfferAppleSignIn,
  shouldOfferGoogleSignIn,
  type NativeProvider,
} from "@/lib/auth/native-sign-in";
import { getReadyIdToken } from "@/lib/auth/token-readiness";
import { clearBffIdentityCookie } from "@/lib/api/auth-bridge-cookie";
import { clearPersonaHintCookie } from "@/lib/auth/persona-hint-cookie";
import { disableBiometricLock } from "@/lib/auth/native-biometric";
import { stopPushNotifications } from "@/lib/auth/native-push";

const firebaseConfig = {
  apiKey: process.env.NEXT_PUBLIC_FIREBASE_API_KEY,
  authDomain: process.env.NEXT_PUBLIC_FIREBASE_AUTH_DOMAIN,
  projectId: process.env.NEXT_PUBLIC_FIREBASE_PROJECT_ID,
  appId: process.env.NEXT_PUBLIC_FIREBASE_APP_ID,
};

const firebaseAuthEmulatorHost = process.env.NEXT_PUBLIC_FIREBASE_AUTH_EMULATOR_HOST ?? "";
const authProxyEnabled = process.env.NEXT_PUBLIC_FIREBASE_AUTH_PROXY === "1";

let _app: FirebaseApp | null = null;
let _auth: Auth | null = null;
let _emulatorConnected = false;

function app(): FirebaseApp {
  if (_app) return _app;
  const existing = getApps()[0];
  if (existing) {
    _app = existing;
    return _app;
  }
  const authDomain = resolveAuthDomain({
    configuredAuthDomain: firebaseConfig.authDomain,
    proxyEnabled: authProxyEnabled,
    pageHost: typeof window === "undefined" ? undefined : window.location.host,
  });
  _app = initializeApp({ ...firebaseConfig, authDomain } as Record<string, string>);
  return _app;
}

export function auth(): Auth {
  if (_auth) return _auth;
  _auth = getAuth(app());
  if (firebaseAuthEmulatorHost && !_emulatorConnected) {
    connectAuthEmulator(_auth, firebaseAuthEmulatorHost, { disableWarnings: true });
    _emulatorConnected = true;
  }
  return _auth;
}

const E2E_BYPASS = process.env.NEXT_PUBLIC_E2E_AUTH_BYPASS === "1";

declare global {
  interface Window {
    __E2E_FIREBASE__?: {
      verificationFailuresRemaining?: number;
      registeredDisplayName?: string;
    };
  }
}

function fakeE2EUser(email: string, emailVerified = false): User {
  return {
    uid: "e2e-parent",
    email,
    emailVerified,
    getIdToken: async () => "e2e-fake-token",
  } as unknown as User;
}

export async function getIdToken(): Promise<string | null> {
  if (typeof window === "undefined") return null;
  if (E2E_BYPASS) return "e2e-fake-token";
  const firebaseAuth = auth();
  return getReadyIdToken(firebaseAuth, (callback) =>
    onAuthStateChanged(firebaseAuth, callback)
  );
}

export async function signInWithEmail(email: string, password: string): Promise<User> {
  if (E2E_BYPASS) return fakeE2EUser(email, true);
  const { user } = await signInWithEmailAndPassword(auth(), email, password);
  return user;
}

export async function registerWithEmail(
  email: string,
  password: string,
  name: string
): Promise<User> {
  if (E2E_BYPASS) {
    if (typeof window !== "undefined") {
      window.__E2E_FIREBASE__ = { ...window.__E2E_FIREBASE__, registeredDisplayName: name };
    }
    return fakeE2EUser(email);
  }
  const { user } = await createUserWithEmailAndPassword(auth(), email, password);
  // The name rides in the token's `name` claim, which registration reads.
  await updateProfile(user, { displayName: name });
  // Force a fresh token so the claim is present on the very next call.
  await user.getIdToken(true);
  return user;
}

/**
 * Verification email is sent by the backend (Admin SDK generates the Firebase
 * link, our Resend domain delivers it), not by Firebase's client-side
 * `sendEmailVerification` — that shared unbranded sender was confirmed landing
 * in spam in production. This helper only yields the token the caller needs to
 * authenticate that backend call; see `sendParentVerificationEmail`. It lives
 * here rather than calling the API directly because `lib/api/client` imports
 * this module, so the reverse import would be circular.
 *
 * Always resolves to a usable token or throws. It must never resolve to null:
 * the caller's only signal that the send failed is an exception, so a nullish
 * return would let a "no token" case fall straight through to the success
 * branch and tell the parent an email was sent that nothing ever attempted.
 */
export async function verificationRequestToken(user: User): Promise<string> {
  if (E2E_BYPASS) {
    const failuresRemaining =
      typeof window === "undefined"
        ? 0
        : window.__E2E_FIREBASE__?.verificationFailuresRemaining ?? 0;
    if (failuresRemaining > 0 && window.__E2E_FIREBASE__) {
      window.__E2E_FIREBASE__.verificationFailuresRemaining = failuresRemaining - 1;
      throw new Error("E2E verification email failure");
    }
    // Same placeholder `getIdToken` hands out under the bypass. Returning a
    // token (rather than null) is what keeps the e2e run on the real code
    // path: the API call is still made, so the spec can assert it happened.
    return "e2e-fake-token";
  }
  const token = await user.getIdToken();
  if (!token) throw new Error("Could not obtain an auth token for the verification email");
  return token;
}

function googleProvider(): GoogleAuthProvider {
  const provider = new GoogleAuthProvider();
  provider.addScope("profile");
  provider.addScope("email");
  return provider;
}

function shouldUseGoogleRedirect(): boolean {
  if (typeof navigator === "undefined") return false;
  return shouldUseRedirectForGoogleSignIn({
    userAgent: navigator.userAgent,
    maxTouchPoints: navigator.maxTouchPoints ?? 0,
    platform: navigator.platform,
  });
}

// Marks that this tab left for a Google redirect sign-in, so the return
// trip can tell "nothing happened" apart from "the redirect came back
// empty". getRedirectResult() resolving null after a real redirect is how
// blocked third-party storage manifests — without the marker it is a
// silent bounce back to /login with no error for the user or for us.
const GOOGLE_REDIRECT_PENDING_KEY = "am.googleRedirectPending";

function markGoogleRedirectPending(): void {
  try {
    window.sessionStorage.setItem(GOOGLE_REDIRECT_PENDING_KEY, "1");
  } catch {
    // Storage unavailable — lose the diagnostic, not the sign-in.
  }
}

function consumeGoogleRedirectPending(): boolean {
  try {
    const pending =
      window.sessionStorage.getItem(GOOGLE_REDIRECT_PENDING_KEY) === "1";
    window.sessionStorage.removeItem(GOOGLE_REDIRECT_PENDING_KEY);
    return pending;
  } catch {
    return false;
  }
}

async function signInNatively(provider: NativeProvider): Promise<User> {
  const { user } = await signInWithCredential(auth(), await nativeCredential(provider));
  return user;
}

export interface AppleSignInResult {
  user: User;
  /**
   * The name Apple shared, or one an earlier Apple sign-in stored on the
   * Firebase account. Null when the user withheld it: never prompt for it.
   */
  displayName: string | null;
}

/** iOS app only; see shouldOfferAppleSignIn. */
export async function signInWithApple(): Promise<AppleSignInResult> {
  const { credential, displayName } = await nativeSignIn("apple");
  const { user } = await signInWithCredential(auth(), credential);
  // Apple sends the name on the first authorization only. Keep it on the
  // Firebase account too, so a later registration still has it. Best effort:
  // the caller forwards it to the backend either way.
  if (displayName && !user.displayName) {
    try {
      await updateProfile(user, { displayName });
    } catch {
      // Losing the profile write must not lose the sign-in.
    }
  }
  return { user, displayName: displayName ?? (user.displayName?.trim() || null) };
}

/**
 * Whether the signed-in account uses Sign in with Apple, for screens that
 * would otherwise require a name or email (App Review Guideline 4).
 *
 * Waits for Firebase to restore its user first: on a cold app open the API can
 * authenticate through the BFF cookie before `currentUser` is set.
 */
export async function currentUserIsAppleAccount(): Promise<boolean> {
  if (typeof window === "undefined" || E2E_BYPASS) return false;
  try {
    const firebaseAuth = auth();
    await firebaseAuth.authStateReady();
    return isAppleAccount(firebaseAuth.currentUser);
  } catch {
    return false;
  }
}

export async function signInWithGoogle(): Promise<User | null> {
  if (canUseNativeSignIn()) return signInNatively("google");
  const provider = googleProvider();
  if (shouldUseGoogleRedirect()) {
    markGoogleRedirectPending();
    if (E2E_BYPASS) {
      const url = new URL("/__/auth/handler", window.location.origin);
      url.searchParams.set("authType", "signInViaRedirect");
      url.searchParams.set("providerId", "google.com");
      window.location.assign(url.toString());
      return null;
    }
    await signInWithRedirect(auth(), provider);
    return null;
  }
  if (E2E_BYPASS) return fakeE2EUser("google@example.com", true);
  const { user } = await signInWithPopup(auth(), provider);
  return user;
}

export async function completeGoogleRedirectSignIn(): Promise<User | null> {
  if (E2E_BYPASS) return null;
  const wasPending = consumeGoogleRedirectPending();
  const result = await getRedirectResult(auth());
  if (result?.user) return result.user;
  if (wasPending) {
    throw new Error(
      "Google sign-in could not complete on this browser. Please try again, or sign in with your email and password."
    );
  }
  return null;
}

/**
 * Validate a password-reset `oobCode` and return the email it belongs to.
 *
 * Throws for an expired, already-used, or malformed code, which is how
 * `/auth/action` tells those states apart before showing a password form.
 */
export async function verifyPasswordResetCodeValue(oobCode: string): Promise<string> {
  if (E2E_BYPASS) return "e2e-parent@example.com";
  return verifyPasswordResetCode(auth(), oobCode);
}

/**
 * Redeem an email-verification `oobCode` (the link the backend re-hosts on the
 * academy's `/auth/action` page). Works in any browser: it needs no signed-in
 * user, only the code.
 */
export async function applyEmailVerificationCode(oobCode: string): Promise<void> {
  if (E2E_BYPASS) return;
  await applyActionCode(auth(), oobCode);
}

/**
 * Complete a password reset.
 *
 * This hits the same Identity Toolkit `accounts:resetPassword` endpoint as
 * Firebase's own hosted action page, so it keeps that endpoint's side effect of
 * marking the account's email verified — redeeming the code proves the parent
 * controls the mailbox. That side effect is load-bearing: password sign-in is
 * rejected without it by `_require_verified_password_provider_email` in
 * `backend/v2/contexts/identity/application/use_cases/load_auth_claims.py`.
 * Do not swap this for a custom reset endpoint without re-verifying that.
 */
export async function confirmPasswordResetValue(
  oobCode: string,
  newPassword: string
): Promise<void> {
  if (E2E_BYPASS) return;
  await confirmPasswordReset(auth(), oobCode, newPassword);
}

export type ReauthMethod = "password" | "google" | "apple";

/** How the signed-in account can prove itself again, in the order to offer them. */
export function reauthMethods(): ReauthMethod[] {
  if (E2E_BYPASS) return ["password"];
  const ids = new Set(auth().currentUser?.providerData.map((p) => p.providerId) ?? []);
  const methods: ReauthMethod[] = [];
  if (ids.has("password")) methods.push("password");
  if (ids.has("google.com") && shouldOfferGoogleSignIn()) methods.push("google");
  if (ids.has("apple.com") && shouldOfferAppleSignIn()) methods.push("apple");
  return methods;
}

/**
 * Sign in again for a sensitive action (account deletion). The backend checks
 * the ID token's `auth_time`, so the token is force-refreshed afterwards.
 */
export async function reauthenticate(method: ReauthMethod, password = ""): Promise<void> {
  if (E2E_BYPASS) return;
  const user = auth().currentUser;
  if (!user) throw new Error("You are signed out. Sign in again to continue.");
  if (method === "password") {
    if (!user.email) throw new Error("This account has no email address.");
    await reauthenticateWithCredential(user, EmailAuthProvider.credential(user.email, password));
  } else if (canUseNativeSignIn()) {
    await reauthenticateWithCredential(user, await nativeCredential(method));
  } else {
    // shortcut: popup only (no redirect fallback); a browser that blocks the
    // popup shows its error and the person can use the app or another browser.
    await reauthenticateWithPopup(user, googleProvider());
  }
  await user.getIdToken(true);
}

export async function signOutCurrent(): Promise<void> {
  // App shell only (no-op in browsers); needs the session, so it runs first.
  await stopPushNotifications();
  clearBffIdentityCookie();
  // Leave no persona hint behind for the next user of a shared device (#451).
  clearPersonaHintCookie();
  if (!E2E_BYPASS) await signOut(auth());
  // Only once the session is gone: the next person on a shared phone must not
  // inherit this app lock, but a failed sign-out must not drop it either.
  disableBiometricLock();
}

export function onAuthChange(cb: (user: User | null) => void): () => void {
  if (E2E_BYPASS) {
    // E2E mode: synthesise a logged-in fake user immediately. Returns a
    // no-op unsubscribe so the layout's useEffect cleanup works.
    const fakeUser = {
      uid: "e2e-coach",
      email: "coach@example.com",
      getIdToken: async () => "e2e-fake-token",
    } as unknown as User;
    queueMicrotask(() => cb(fakeUser));
    return () => undefined;
  }
  return onAuthStateChanged(auth(), cb);
}

export type { User };
