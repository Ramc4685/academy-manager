"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";

import {
  completeGoogleRedirectSignIn,
  onAuthChange,
  signInWithApple,
  signInWithEmail,
  signInWithGoogle,
  signOutCurrent,
} from "@/lib/auth/firebase";
import { toAuthErrorMessage } from "@/lib/auth/auth-error";
import { loginErrorMessage } from "@/lib/auth/login-error";
import { shouldOfferAppleSignIn, shouldOfferGoogleSignIn } from "@/lib/auth/native-sign-in";
import { requestPasswordReset } from "@/lib/api/password-reset";
import { registerPublicParent } from "@/lib/api/registration";
import {
  clearPendingParentRegistration,
  consumePendingParentRegistration,
} from "@/lib/auth/parent-registration-continuation";
import { clearBffIdentityCookie } from "@/lib/api/auth-bridge-cookie";
import { clearPersonaHintCookie } from "@/lib/auth/persona-hint-cookie";
import { postLoginHandOff } from "@/lib/auth/persona-route-guard";
import { BrandLockup } from "@/components/marketing/brand-lockup";
import { isNativeApp } from "@/lib/use-native-app";
import { SwitchAcademyLink } from "@/components/academy-hub/switch-academy-link";
import { DEMO_ACADEMY_HOST, FROM_HUB_PARAM, FROM_HUB_VALUE } from "@/lib/academy-hub/targets";

// Self-hosted: a CSS gradient, not a hotlinked third-party image, so the
// hero never breaks when the CSP moves from Report-Only to enforced.
const HERO_GRADIENT =
  "linear-gradient(135deg, var(--rally-ink, #0f172a) 0%, var(--rally-night, #1e293b) 55%, var(--rally-volt, #facc15) 150%)";

interface AcademyBrandProps {
  academyName: string | null;
  logoUrl?: string | null;
  brandColor?: string | null;
}

function LoginPageContent({ academyName, logoUrl, brandColor }: AcademyBrandProps) {
  const router = useRouter();
  const searchParams = useSearchParams();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [loading, setLoading] = useState(false);
  const [googleLoading, setGoogleLoading] = useState(false);
  const [appleLoading, setAppleLoading] = useState(false);
  const [resetLoading, setResetLoading] = useState(false);
  const [hydrated, setHydrated] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  // Every sign-in route hands the deep link on, not only the still-signed-in bounce.
  const handOff = postLoginHandOff(searchParams.get("returnTo")) as Parameters<
    typeof router.push
  >[0];

  useEffect(() => {
    setHydrated(true);
    let cancelled = false;
    clearBffIdentityCookie();

    // `returnTo` means the edge persona gate bounced us here (#451). The
    // Firebase session outlives the hourly identity cookie, so a still
    // signed-in visitor must not be asked to retype their password: hand
    // them back to /post-login, which re-stamps the cookies and routes them.
    // /post-login is outside the gate's matcher, so this cannot loop. The deep
    // link rides along so post-login can land them on the page they asked for
    // instead of their persona home.
    let unsubscribeBounce: (() => void) | undefined;
    // The academy hub's forward (`?from=hub`) gets the same bounce, so a
    // returning app user lands home instead of on the form.
    if (searchParams.get("returnTo") || searchParams.get(FROM_HUB_PARAM) === FROM_HUB_VALUE) {
      unsubscribeBounce = onAuthChange((user) => {
        if (!cancelled && user) {
          router.replace(handOff);
        }
      });
    }

    if (searchParams.get("deleted") === "1") {
      setNotice("Your account has been deleted and you are signed out.");
    }

    const prefillEmail = searchParams.get("email");
    if (prefillEmail) {
      setEmail(prefillEmail);
      // `activate=1` is the digest's link for a parent who has never set a
      // password; "an account already exists, sign in" would strand them.
      setNotice(
        searchParams.get("activate") === "1"
          ? "First time signing in? Press \u201cForgot password?\u201d and we\u2019ll email you a link to set your password."
          : "An account already exists for this email. Sign in to continue.",
      );
    }

    // A bounce back from post-login / a persona guard carries the backend's
    // reason code (issue #425) so the parent sees why sign-in failed instead
    // of a blank form.
    const bounceMessage = loginErrorMessage(searchParams.get("error"));
    if (bounceMessage) setError(bounceMessage);

    completeGoogleRedirectSignIn()
      .then((user) => {
        if (!cancelled && user) {
          router.push(handOff);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setError(toAuthErrorMessage(err, "Google sign-in failed. Please try again."));
        }
      });

    return () => {
      cancelled = true;
      unsubscribeBounce?.();
    };
  }, [router]);

  async function handleEmailSubmit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setLoading(true);
    setError(null);
    setNotice(null);
    try {
      clearBffIdentityCookie();
      clearPersonaHintCookie();
      const user = await signInWithEmail(email, password);
      if (consumePendingParentRegistration(user.email)) {
        if (!user.emailVerified) {
          await signOutCurrent();
          setError("Verify your email, then sign in again to continue registration.");
          return;
        }
        await registerPublicParent();
        clearPendingParentRegistration();
        router.push("/parent/onboarding");
        return;
      }
      router.push(handOff);
    } catch (err) {
      setError(toAuthErrorMessage(err, "Sign-in failed. Please try again."));
    } finally {
      setLoading(false);
    }
  }

  async function handleGoogle() {
    setGoogleLoading(true);
    setError(null);
    setNotice(null);
    try {
      clearBffIdentityCookie();
      clearPersonaHintCookie();
      const user = await signInWithGoogle();
      if (user) router.push(handOff);
    } catch (err) {
      setError(toAuthErrorMessage(err, "Google sign-in failed. Please try again."));
    } finally {
      setGoogleLoading(false);
    }
  }

  async function handleApple() {
    setAppleLoading(true);
    setError(null);
    setNotice(null);
    try {
      clearBffIdentityCookie();
      clearPersonaHintCookie();
      await signInWithApple();
      router.push(handOff);
    } catch (err) {
      setError(toAuthErrorMessage(err, "Apple sign-in failed. Please try again."));
    } finally {
      setAppleLoading(false);
    }
  }

  async function handlePasswordReset() {
    const trimmedEmail = email.trim();
    setError(null);
    setNotice(null);

    if (!trimmedEmail) {
      setError("Enter your email first, then request a password reset.");
      return;
    }

    setResetLoading(true);
    try {
      await requestPasswordReset(trimmedEmail);
      setNotice("If that email exists, we have sent a reset link.");
    } catch (err) {
      setError(toAuthErrorMessage(err, "Password reset failed. Please try again."));
    } finally {
      setResetLoading(false);
    }
  }

  const busy = !hydrated || loading || googleLoading || appleLoading || resetLoading;
  // After hydration only: the app shell is detected from a window global.
  const offerApple = hydrated && shouldOfferAppleSignIn();
  const offerGoogle = !hydrated || shouldOfferGoogleSignIn();
  // The store builds open one academy's host; app reviewers need a way into the demo academy.
  const offerDemo =
    hydrated && isNativeApp() && window.location.hostname !== DEMO_ACADEMY_HOST;

  return (
    <main className="min-h-dvh bg-slate-50 font-body text-slate-950">
      <div className="flex min-h-dvh">
        <section className="relative hidden w-1/2 overflow-hidden bg-slate-900 lg:block">
          <div
            aria-hidden="true"
            className="absolute inset-0 bg-cover bg-center"
            style={{ backgroundImage: HERO_GRADIENT }}
          />
          <div className="absolute inset-0 bg-slate-900/55" />

          <div className="relative flex h-full min-h-dvh flex-col justify-between p-12 text-white">
            <BrandLockup tone="dark" academyName={academyName} logoUrl={logoUrl} brandColor={brandColor} />

            <div>
              <h1 className="font-display text-4xl font-bold leading-[1.05] lg:text-5xl">
                Run a premium academy.{" "}
                <span className="text-yellow-400">Powered by precision.</span>
              </h1>
              <p className="mt-4 max-w-md leading-relaxed text-white/80">
                Sessions, students, payments, payouts, attendance, and profit - all in one
                professional dashboard.
              </p>
            </div>
          </div>
        </section>

        <section className="flex flex-1 items-center justify-center bg-slate-50 p-6 pt-[calc(1.5rem+env(safe-area-inset-top,0px))]">
          <div className="w-full max-w-md">
            <div className="mb-8 lg:hidden">
              <BrandLockup tone="light" academyName={academyName} logoUrl={logoUrl} brandColor={brandColor} />
            </div>

            <div>
              <h2 className="font-display text-3xl font-bold leading-none text-slate-900 md:text-4xl">
                Sign in
              </h2>
              <p className="mt-2 text-sm text-slate-600">
                Welcome back. Enter your credentials.
              </p>
            </div>

            <form onSubmit={handleEmailSubmit} className="mt-8 space-y-5" data-testid="login-form">
              <Field
                id="email"
                label="Email"
                type="email"
                autoComplete="email"
                placeholder="you@example.com"
                value={email}
                onChange={setEmail}
              />
              <div>
                <Field
                  id="password"
                  label="Password"
                  type="password"
                  autoComplete="current-password"
                  placeholder="••••••••"
                  value={password}
                  onChange={setPassword}
                />
                <div className="mt-1.5 text-right">
                  <button
                    type="button"
                    className="text-xs font-medium text-blue-600 transition hover:underline focus-visible:outline-blue-600 disabled:cursor-not-allowed disabled:opacity-60"
                    disabled={busy}
                    onClick={handlePasswordReset}
                  >
                    {resetLoading ? "Sending reset..." : "Forgot password?"}
                  </button>
                </div>
              </div>

              {notice ? (
                <p
                  role="status"
                  className="rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm font-medium text-emerald-800"
                >
                  {notice}
                </p>
              ) : null}

              {error ? (
                <p
                  role="alert"
                  className="rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm font-medium text-red-700"
                >
                  {error}
                </p>
              ) : null}

              <button
                type="submit"
                disabled={busy}
                data-testid="login-submit"
                className="flex min-h-touch w-full items-center justify-center rounded-md bg-blue-600 px-4 text-sm font-medium text-white shadow-sm transition hover:bg-blue-500 disabled:cursor-not-allowed disabled:opacity-50"
              >
                {loading ? "Signing in..." : "Sign in"}
              </button>
            </form>

            {offerGoogle && (
              <>
                <div className="mt-5 flex items-center gap-3 text-xs uppercase text-slate-400">
                  <div className="h-px flex-1 bg-slate-200" />
                  <span>or</span>
                  <div className="h-px flex-1 bg-slate-200" />
                </div>

                <button
                  type="button"
                  disabled={busy}
                  onClick={handleGoogle}
                  data-testid="login-google"
                  className="mt-5 flex min-h-touch w-full items-center justify-center rounded-md border border-slate-200 bg-white px-4 text-sm font-medium text-slate-800 shadow-sm transition hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-50"
                >
                  {googleLoading ? "Connecting..." : "Continue with Google"}
                </button>
              </>
            )}

            {offerApple && (
              <button
                type="button"
                disabled={busy}
                onClick={handleApple}
                data-testid="login-apple"
                className="mt-3 flex min-h-touch w-full items-center justify-center rounded-md bg-black px-4 text-sm font-semibold text-white shadow-sm transition hover:bg-neutral-800 disabled:cursor-not-allowed disabled:opacity-50"
              >
                {appleLoading ? "Connecting..." : "Continue with Apple"}
              </button>
            )}

            <p className="mt-6 text-center text-sm text-slate-600">
              New parent?{" "}
              <Link
                href="/register"
                className="font-medium text-blue-600 transition hover:underline"
                data-testid="link-register"
              >
                Register your child →
              </Link>
            </p>

            {offerDemo && (
              <p className="mt-3 text-center text-sm text-slate-600">
                <a
                  href={`https://${DEMO_ACADEMY_HOST}/login`}
                  className="font-medium text-blue-600 transition hover:underline"
                  data-testid="link-demo-academy"
                >
                  Explore the demo academy
                </a>
              </p>
            )}

            <SwitchAcademyLink className="mt-3 block text-center text-sm font-medium text-blue-600 transition hover:underline" />
          </div>
        </section>
      </div>
    </main>
  );
}

export default function LoginPage(props: AcademyBrandProps) {
  return (
    <Suspense fallback={null}>
      <LoginPageContent {...props} />
    </Suspense>
  );
}


function Field({
  id,
  label,
  type,
  autoComplete,
  placeholder,
  value,
  onChange,
}: {
  id: string;
  label: string;
  type: string;
  autoComplete: string;
  placeholder: string;
  value: string;
  onChange: (value: string) => void;
}) {
  return (
    <div>
      <label htmlFor={id} className="block text-sm font-medium text-slate-700">
        {label}
      </label>
      <input
        id={id}
        name={id}
        type={type}
        autoComplete={autoComplete}
        required
        value={value}
        onChange={(e) => onChange(e.target.value)}
        placeholder={placeholder}
        data-testid={`login-${id}`}
        className="mt-1.5 min-h-touch w-full rounded-md border border-slate-200 bg-white px-3 text-sm font-medium text-slate-900 shadow-sm transition placeholder:text-slate-400 hover:border-slate-300 focus:border-blue-600 focus:outline-none focus:ring-2 focus:ring-blue-100"
      />
    </div>
  );
}
