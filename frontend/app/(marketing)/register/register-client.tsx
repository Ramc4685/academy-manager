"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import {
  cleanName,
  clearRegisterDraft,
  loadRegisterDraft,
  NAME_HINT,
  NAME_MAX_LENGTH,
  nameRuleError,
  PASSWORD_RULE,
  passwordRuleError,
  saveRegisterDraft,
  sessionDraftStorage,
} from "@/lib/auth/register-form";

import { captureReferralCode } from "@/lib/referral-capture";

import {
  registerPublicParent,
  sendParentVerificationEmail,
} from "@/lib/api/registration";
import { shouldOfferAppleSignIn, shouldOfferGoogleSignIn } from "@/lib/auth/native-sign-in";
import { rememberPendingParentRegistration } from "@/lib/auth/parent-registration-continuation";
import {
  completeGoogleRedirectSignIn,
  registerWithEmail,
  signInWithApple,
  signInWithGoogle,
  signOutCurrent,
  verificationRequestToken,
} from "@/lib/auth/firebase";
import type { User } from "@/lib/auth/firebase";
import {
  existingAccountEmailFromCredentialConflict,
  isEmailAlreadyInUseError,
  toAuthErrorMessage,
} from "@/lib/auth/auth-error";
import { BrandLockup } from "@/components/marketing/brand-lockup";

// Self-hosted: a CSS gradient, not a hotlinked third-party image, so the
// hero never breaks when the CSP moves from Report-Only to enforced.
const HERO_GRADIENT =
  "linear-gradient(135deg, var(--rally-ink, #0f172a) 0%, var(--rally-night, #1e293b) 55%, var(--rally-volt, #facc15) 150%)";

interface AcademyBrandProps {
  academyName: string | null;
  logoUrl?: string | null;
  brandColor?: string | null;
}

export default function RegisterPage({ academyName, logoUrl, brandColor }: AcademyBrandProps) {
  const router = useRouter();
  const [name, setName] = useState("");
  const [nameError, setNameError] = useState<string | null>(null);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [loading, setLoading] = useState(false);
  const [googleLoading, setGoogleLoading] = useState(false);
  const [appleLoading, setAppleLoading] = useState(false);
  const [hydrated, setHydrated] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [pendingVerificationUser, setPendingVerificationUser] =
    useState<User | null>(null);
  const [verificationLoading, setVerificationLoading] = useState(false);
  const [passwordError, setPasswordError] = useState<string | null>(null);

  function changeName(value: string) {
    setName(value);
    if (nameError && !nameRuleError(value)) setNameError(null);
  }

  function changeEmail(value: string) {
    setEmail(value);
    saveRegisterDraft(sessionDraftStorage(), value);
  }

  function changePassword(value: string) {
    setPassword(value);
    // Clear a shown error as soon as the rule is met; never nag while typing.
    if (passwordError && !passwordRuleError(value)) setPasswordError(null);
  }

  useEffect(() => {
    setHydrated(true);
    // S23: the email survives a reload; the password never is stored.
    const draftEmail = loadRegisterDraft(sessionDraftStorage());
    if (draftEmail) setEmail((current) => current || draftEmail);
    captureReferralCode(window.location.search);
    let cancelled = false;

    completeGoogleRedirectSignIn()
      .then(async (user) => {
        if (!cancelled && user) {
          await registerPublicParent();
          if (!cancelled) {
            router.push("/parent/onboarding");
          }
        }
      })
      .catch((err) => {
        if (!cancelled && !redirectToLoginOnGoogleConflict(err)) {
          setError(toAuthErrorMessage(err, "Google registration failed."));
        }
      });

    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [router]);

  async function finishParentRegistration(displayName?: string | null) {
    await registerPublicParent({ displayName });
    router.push("/parent/onboarding");
  }

  /**
   * A Google attempt on an email that already has a password account throws
   * `auth/account-exists-with-different-credential`. Send the parent to
   * sign-in (email prefilled when Firebase provides it) instead of leaving
   * them stuck on the register form.
   */
  function redirectToLoginOnGoogleConflict(err: unknown): boolean {
    const existingEmail = existingAccountEmailFromCredentialConflict(err);
    if (existingEmail === null) return false;
    router.push(existingEmail ? `/login?email=${encodeURIComponent(existingEmail)}` : "/login");
    return true;
  }

  async function handleGoogle() {
    setGoogleLoading(true);
    setError(null);
    setNotice(null);
    setPendingVerificationUser(null);
    try {
      const user = await signInWithGoogle();
      if (user) await finishParentRegistration();
    } catch (err) {
      if (redirectToLoginOnGoogleConflict(err)) return;
      setError(toAuthErrorMessage(err, "Google registration failed."));
    } finally {
      setGoogleLoading(false);
    }
  }

  async function handleApple() {
    setAppleLoading(true);
    setError(null);
    setNotice(null);
    setPendingVerificationUser(null);
    try {
      // Apple's name rides along so onboarding never asks for it (Guideline 4).
      const { displayName } = await signInWithApple();
      await finishParentRegistration(displayName);
    } catch (err) {
      if (redirectToLoginOnGoogleConflict(err)) return;
      setError(toAuthErrorMessage(err, "Apple registration failed."));
    } finally {
      setAppleLoading(false);
    }
  }

  async function handleEmailSubmit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const nameIssue = nameRuleError(name);
    setNameError(nameIssue);
    const ruleError = passwordRuleError(password);
    setPasswordError(ruleError);
    if (nameIssue || ruleError) return;
    setLoading(true);
    setError(null);
    setNotice(null);
    setPendingVerificationUser(null);
    const trimmedEmail = email.trim();
    try {
      const user = await registerWithEmail(trimmedEmail, password, cleanName(name));
      rememberPendingParentRegistration(trimmedEmail);
      clearRegisterDraft(sessionDraftStorage());
      setPassword("");
      await sendVerificationAndSignOut(user);
    } catch (err) {
      if (isEmailAlreadyInUseError(err)) {
        router.push(`/login?email=${encodeURIComponent(trimmedEmail)}`);
        return;
      }
      setError(toAuthErrorMessage(err, "Registration failed. Please try again."));
    } finally {
      setLoading(false);
    }
  }

  async function sendVerificationAndSignOut(user: User) {
    try {
      // No `if (token)` guard: a missing token is a failure, not a reason to
      // skip the send and still show "Verification email sent".
      const token = await verificationRequestToken(user);
      await sendParentVerificationEmail(token);
    } catch {
      setPendingVerificationUser(user);
      setNotice(
        "Account created, but we could not send the verification email. Try sending it again below."
      );
      return;
    }

    setPendingVerificationUser(null);
    setNotice("Verification email sent. Confirm your email, then sign in to continue registration.");
    try {
      await signOutCurrent();
    } catch {
      // The account and verification email are already complete; sign-out is best effort.
    }
  }

  async function handleResendVerification() {
    if (!pendingVerificationUser) return;
    setVerificationLoading(true);
    setError(null);
    try {
      await sendVerificationAndSignOut(pendingVerificationUser);
    } catch (err) {
      setError(toAuthErrorMessage(err, "Verification email could not be sent. Please try again."));
    } finally {
      setVerificationLoading(false);
    }
  }

  const busy = !hydrated || loading || googleLoading || appleLoading || verificationLoading;
  // After hydration only: the app shell is detected from a window global.
  const offerApple = hydrated && shouldOfferAppleSignIn();
  const offerGoogle = !hydrated || shouldOfferGoogleSignIn();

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
                Start your child&apos;s academy journey.{" "}
                <span className="text-yellow-400">Built for serious training.</span>
              </h1>
              <p className="mt-4 max-w-md leading-relaxed text-white/80">
                Register, choose a session, and manage payments from one parent portal.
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
                Register your child
              </h2>
              <p className="mt-2 text-sm text-slate-600">
                Continue with Google for the fastest setup. Email signup requires verification before onboarding.
              </p>
            </div>

            {offerGoogle && (
              <button
                type="button"
                disabled={busy}
                onClick={handleGoogle}
                data-testid="register-google"
                className="mt-8 flex min-h-touch w-full items-center justify-center gap-3 rounded-md border border-blue-700 bg-blue-700 px-4 text-sm font-semibold text-white shadow-sm transition hover:bg-blue-600 disabled:cursor-not-allowed disabled:opacity-50"
              >
                <span className="flex size-6 items-center justify-center rounded-full bg-white text-sm font-bold text-blue-700">
                  G
                </span>
                <span>{googleLoading ? "Connecting..." : "Continue with Google"}</span>
                {!googleLoading && (
                  <span className="rounded-full bg-white/15 px-2 py-0.5 text-[11px] uppercase">
                    Recommended
                  </span>
                )}
              </button>
            )}

            {offerApple && (
              <button
                type="button"
                disabled={busy}
                onClick={handleApple}
                data-testid="register-apple"
                className="mt-3 flex min-h-touch w-full items-center justify-center rounded-md bg-black px-4 text-sm font-semibold text-white shadow-sm transition hover:bg-neutral-800 disabled:cursor-not-allowed disabled:opacity-50"
              >
                {appleLoading ? "Connecting..." : "Continue with Apple"}
              </button>
            )}

            <div className="mt-5 flex items-center gap-3 text-xs uppercase text-slate-600">
              <div className="h-px flex-1 bg-slate-200" />
              <span>Or sign up with email</span>
              <div className="h-px flex-1 bg-slate-200" />
            </div>

            <form onSubmit={handleEmailSubmit} className="mt-5 space-y-5" data-testid="register-form">
              <Field
                id="name"
                label="Your name"
                type="text"
                autoComplete="name"
                placeholder="First and last name"
                value={name}
                onChange={changeName}
                onBlur={() => name && setNameError(nameRuleError(name))}
                maxLength={NAME_MAX_LENGTH}
                hint={NAME_HINT}
                error={nameError}
              />
              <Field
                id="email"
                label="Email"
                type="email"
                autoComplete="email"
                placeholder="you@example.com"
                value={email}
                onChange={changeEmail}
              />
              <Field
                id="password"
                label="Password"
                type="password"
                autoComplete="new-password"
                placeholder="••••••••"
                value={password}
                onChange={changePassword}
                onBlur={() => password && setPasswordError(passwordRuleError(password))}
                hint={PASSWORD_RULE}
                error={passwordError}
              />

              {notice ? (
                <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm font-medium text-emerald-800">
                  <p role="status">{notice}</p>
                  {pendingVerificationUser ? (
                    <button
                      type="button"
                      onClick={handleResendVerification}
                      disabled={busy}
                      className="mt-3 rounded-md border border-emerald-300 bg-white px-3 py-2 text-xs font-semibold text-emerald-900 transition hover:bg-emerald-100 disabled:cursor-not-allowed disabled:opacity-50"
                    >
                      {verificationLoading ? "Sending..." : "Send verification email"}
                    </button>
                  ) : null}
                </div>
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
                data-testid="register-submit"
                className={`flex min-h-touch w-full items-center justify-center rounded-md px-4 text-sm font-medium shadow-sm transition disabled:cursor-not-allowed disabled:opacity-50 ${
                  // Secondary beside a social button so the two choices read apart (usability study).
                  offerGoogle || offerApple
                    ? "border border-slate-300 bg-white text-slate-900 hover:bg-slate-50"
                    : "bg-blue-600 text-white hover:bg-blue-500"
                }`}
              >
                {loading ? "Creating account..." : "Create account"}
              </button>
            </form>

            <p className="mt-6 text-center text-sm text-slate-600">
              Already registered?{" "}
              <Link
                href="/login"
                className="font-medium text-blue-600 transition hover:underline"
              >
                Sign in
              </Link>
            </p>
          </div>
        </section>
      </div>
    </main>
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
  onBlur,
  hint,
  error,
  maxLength,
}: {
  id: string;
  label: string;
  type: string;
  autoComplete: string;
  placeholder: string;
  value: string;
  onChange: (value: string) => void;
  onBlur?: () => void;
  /** Shown under the field before typing (S23: the password rule). */
  hint?: string;
  error?: string | null;
  maxLength?: number;
}) {
  const describedBy = error ? `${id}-error` : hint ? `${id}-hint` : undefined;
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
        onBlur={onBlur}
        maxLength={maxLength}
        aria-invalid={error ? true : undefined}
        aria-describedby={describedBy}
        placeholder={placeholder}
        data-testid={`register-${id}`}
        className="mt-1.5 min-h-touch w-full rounded-md border border-slate-200 bg-white px-3 text-sm font-medium text-slate-900 shadow-sm transition placeholder:text-slate-400 hover:border-slate-300 focus:border-blue-600 focus:outline-none focus:ring-2 focus:ring-blue-100"
      />
      {error ? (
        <p id={`${id}-error`} role="alert" className="mt-1.5 text-sm text-red-700" data-testid={`register-${id}-error`}>
          {error}
        </p>
      ) : hint ? (
        <p id={`${id}-hint`} className="mt-1.5 text-sm text-slate-600" data-testid={`register-${id}-hint`}>
          {hint}
        </p>
      ) : null}
    </div>
  );
}
