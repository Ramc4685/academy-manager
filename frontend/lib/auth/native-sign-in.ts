/**
 * Google and Apple sign-in inside the iOS/Android app shell (see mobile/).
 *
 * Google refuses OAuth inside embedded webviews (`disallowed_useragent`), so in
 * the app the provider's native SDK signs the user in and we hand its ID token
 * to the web Firebase SDK. The browser path never reaches this module.
 *
 * Detection reads the `window.Capacitor` global the native shell injects, so
 * the web bundle never loads Capacitor code.
 */

import {
  GoogleAuthProvider,
  OAuthProvider,
  type AuthCredential,
} from "firebase/auth";

export type NativePlatform = "ios" | "android";
export type NativeProvider = "google" | "apple";

interface CapacitorGlobal {
  isNativePlatform?: () => boolean;
  getPlatform?: () => string;
  isPluginAvailable?: (name: string) => boolean;
}

function capacitor(): CapacitorGlobal | undefined {
  if (typeof window === "undefined") return undefined;
  return (window as unknown as { Capacitor?: CapacitorGlobal }).Capacitor;
}

export function nativePlatform(): NativePlatform | null {
  const cap = capacitor();
  if (!cap?.isNativePlatform?.()) return null;
  const platform = cap.getPlatform?.();
  return platform === "ios" || platform === "android" ? platform : null;
}

/**
 * True only inside the app shell when that build ships the named native
 * plugin. Older app builds without it keep the web behaviour instead of failing.
 */
export function hasNativePlugin(name: string): boolean {
  return nativePlatform() !== null && capacitor()?.isPluginAvailable?.(name) === true;
}

/** Set by mobile/capacitor.config.ts only in builds that bundle their Firebase config. */
const NATIVE_AUTH_MARKER = "CourtMastrNativeAuth/1";

/**
 * The plugin alone is not enough: a build without GoogleService-Info.plist has it
 * but cannot sign in (TestFlight 1.0 (4) is one), so also require the build marker.
 */
export function canUseNativeSignIn(): boolean {
  return (
    hasNativePlugin("FirebaseAuthentication") &&
    window.navigator?.userAgent?.includes(NATIVE_AUTH_MARKER) === true
  );
}

/**
 * Google is offered everywhere except an app build that cannot sign in natively:
 * the web fallback there leaves the app for Safari and never completes.
 */
export function shouldOfferGoogleSignIn(): boolean {
  return nativePlatform() === null || canUseNativeSignIn();
}

/** Sign in with Apple is offered on iOS, where App Review requires it alongside Google. */
export function shouldOfferAppleSignIn(): boolean {
  return nativePlatform() === "ios" && canUseNativeSignIn();
}

interface NativeSignInResult {
  credential?: { idToken?: string; accessToken?: string; nonce?: string } | null;
  /** With skipNativeAuth the plugin fills only `displayName`, from Apple's credential. */
  user?: { displayName?: string | null } | null;
}

/**
 * The name Apple handed over with this authorization, or null.
 *
 * Apple sends the user's name only on the FIRST authorization (and only if they
 * chose to share it); it is never in the ID token. App Review (Guideline 4)
 * forbids asking for it again, so the caller must keep it.
 */
export function appleDisplayName(result: NativeSignInResult): string | null {
  const raw = result.user?.displayName;
  if (typeof raw !== "string") return null;
  const name = raw.replace(/\s+/g, " ").trim();
  return name ? name : null;
}

export function toFirebaseCredential(
  provider: NativeProvider,
  result: NativeSignInResult
): AuthCredential {
  const idToken = result.credential?.idToken;
  if (!idToken) {
    throw new Error(
      `${provider === "google" ? "Google" : "Apple"} sign-in did not return a token. Please try again.`
    );
  }
  if (provider === "google") {
    return GoogleAuthProvider.credential(idToken, result.credential?.accessToken);
  }
  return new OAuthProvider("apple.com").credential({
    idToken,
    rawNonce: result.credential?.nonce,
  });
}

export interface NativeSignIn {
  credential: AuthCredential;
  /** Apple only, first authorization only; see appleDisplayName. */
  displayName: string | null;
}

export async function nativeSignIn(provider: NativeProvider): Promise<NativeSignIn> {
  const { FirebaseAuthentication } = await import("@capacitor-firebase/authentication");
  // skipNativeAuth: the web SDK owns the session (cookies, BFF bridge); the
  // native SDK only collects the provider token.
  const result =
    provider === "google"
      ? await FirebaseAuthentication.signInWithGoogle({ skipNativeAuth: true })
      : await FirebaseAuthentication.signInWithApple({ skipNativeAuth: true });
  return {
    credential: toFirebaseCredential(provider, result),
    displayName: provider === "apple" ? appleDisplayName(result) : null,
  };
}

export async function nativeCredential(provider: NativeProvider): Promise<AuthCredential> {
  return (await nativeSignIn(provider)).credential;
}

/** Firebase provider id for Sign in with Apple. */
export const APPLE_PROVIDER_ID = "apple.com";

/**
 * True when the signed-in account is linked to Sign in with Apple. Apple
 * already supplied (or deliberately withheld) the name and vouches for the
 * email, so such an account must never be required to type either.
 */
export function isAppleAccount(
  user: { providerData?: ReadonlyArray<{ providerId: string }> } | null | undefined
): boolean {
  return user?.providerData?.some((p) => p.providerId === APPLE_PROVIDER_ID) ?? false;
}
