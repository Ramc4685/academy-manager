/**
 * A parent name that is blank or just the email is "missing": the email was
 * the old sign-up fallback, never a name (mirrors the backend's
 * `real_parent_name`).
 */
export const NAME_MISSING = "Name missing";
export const EDIT_NAME_REASON = "Corrected parent name";

export function isParentNameMissing(
  name: string | null | undefined,
  email: string | null | undefined,
): boolean {
  const cleaned = (name ?? "").trim().toLowerCase();
  return !cleaned || cleaned === (email ?? "").trim().toLowerCase();
}
