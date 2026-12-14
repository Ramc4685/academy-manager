import { registerPublicParent } from "@/lib/api/registration";
import { selfRegisterDisplayName, shouldSelfRegister } from "@/lib/auth/login-error";

type SignedInUser = Parameters<typeof shouldSelfRegister>[1] & {
  displayName?: string | null;
};

/**
 * Post-login's "no account yet" branch: register the parent when the sign-in
 * qualifies (verified email + password, or Sign in with Apple), forwarding the
 * Apple-supplied name so nobody is asked to type it (App Review Guideline 4).
 * Resolves true when it registered; false means the caller handles `err`.
 */
export async function selfRegisterIfEligible(
  err: unknown,
  user: SignedInUser,
  register: typeof registerPublicParent = registerPublicParent,
): Promise<boolean> {
  if (!shouldSelfRegister(err, user)) return false;
  await register({ displayName: selfRegisterDisplayName(user) });
  return true;
}
