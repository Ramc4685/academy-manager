/**
 * Pure logic behind the admin "Public page" settings panel (Lane B5).
 *
 * Kept out of the component so vitest (node environment) can pin the rules:
 * which keys a Save sends, which privacy links are accepted before the
 * server sees them, where "View page" points, and which classes the per-class
 * list shows.
 */

import type {
  AdminClassPublicProfileView,
  AdminProgramView,
  AdminPublicPageSettingsView,
  PublicCoachDisplay,
  PublicPricePeriod,
  UpdateAdminPublicPageSettingsRequest,
} from "@/lib/api/admin";
import { DEFAULT_SEATS_LEFT_THRESHOLD } from "@/lib/public-page/format";
import { isPlatformProductHost } from "@/lib/public-page/host";
import { parseTheme, type PublicPageTheme } from "@/lib/public-page/theme";

export const PRICE_PERIOD_LABEL: Record<PublicPricePeriod, string> = {
  month: "Per month",
  class: "Per class",
  term: "Per term",
};

export const COACH_DISPLAY_LABEL: Record<PublicCoachDisplay, string> = {
  full_name: "Full name",
  first_name: "First name only",
  hidden: "Hidden",
};

export interface PublicPageForm {
  published: boolean;
  directory_listed: boolean;
  show_price: boolean;
  show_availability: boolean;
  price_period_default: PublicPricePeriod;
  trials_open: boolean;
  theme: PublicPageTheme;
  seats_left_threshold: number;
  self_book_trials: boolean;
  trial_guest_cap: number;
  // The privacy notice link is NOT part of this form any more: it moved to
  // Academy profile > Legal links (Settings overhaul Phase 4 PR 13). It is
  // still stored at `public_page.privacy_notice_url`; a Save here never sends it.
}

export const SEATS_THRESHOLD_MAX = 20;
export const TRIAL_GUEST_CAP_MAX = 5;
export const DEFAULT_TRIAL_GUEST_CAP = 2;

/** A whole number 0 to 20 from what was typed; junk reads as 0; the field keeps its last number while blank. */
export function parseSeatsThreshold(raw: string): number {
  const n = Math.round(Number(raw));
  if (!Number.isFinite(n)) return 0;
  return Math.min(SEATS_THRESHOLD_MAX, Math.max(0, n));
}

/** Form state from the server view; the domain defaults when nothing loaded yet. */
export function toPublicPageForm(
  view: AdminPublicPageSettingsView | null | undefined
): PublicPageForm {
  return {
    published: view?.published ?? false,
    directory_listed: view?.directory_listed ?? false,
    show_price: view?.show_price ?? true,
    show_availability: view?.show_availability ?? true,
    price_period_default: view?.price_period_default ?? "month",
    trials_open: view?.trials_open ?? true,
    theme: parseTheme(view?.theme),
    seats_left_threshold: view?.seats_left_threshold ?? DEFAULT_SEATS_LEFT_THRESHOLD,
    self_book_trials: view?.self_book_trials ?? false,
    trial_guest_cap: view?.trial_guest_cap ?? DEFAULT_TRIAL_GUEST_CAP,
  };
}

/** Only the keys that changed, so saving one switch can never reset another. */
export function publicPagePayload(
  original: PublicPageForm,
  form: PublicPageForm
): UpdateAdminPublicPageSettingsRequest {
  const payload: UpdateAdminPublicPageSettingsRequest = {};
  if (form.published !== original.published) payload.published = form.published;
  if (form.directory_listed !== original.directory_listed) {
    payload.directory_listed = form.directory_listed;
  }
  if (form.show_price !== original.show_price) payload.show_price = form.show_price;
  if (form.show_availability !== original.show_availability) {
    payload.show_availability = form.show_availability;
  }
  if (form.price_period_default !== original.price_period_default) {
    payload.price_period_default = form.price_period_default;
  }
  if (form.trials_open !== original.trials_open) payload.trials_open = form.trials_open;
  if (form.theme !== original.theme) payload.theme = form.theme;
  if (form.seats_left_threshold !== original.seats_left_threshold) {
    payload.seats_left_threshold = form.seats_left_threshold;
  }
  if (form.self_book_trials !== original.self_book_trials) {
    payload.self_book_trials = form.self_book_trials;
  }
  if (form.trial_guest_cap !== original.trial_guest_cap) {
    payload.trial_guest_cap = form.trial_guest_cap;
  }
  return payload;
}

/**
 * The privacy link is rendered as an href on a public page. The server only
 * accepts http(s); this mirrors it so the Save button can say why up front.
 * Used by Academy profile > Legal links.
 */
export function privacyUrlError(value: string): string | null {
  const trimmed = value.trim();
  if (!trimmed) return null;
  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    return "Enter a full web address starting with https://";
  }
  if (parsed.protocol !== "https:" && parsed.protocol !== "http:") {
    return "Only http:// or https:// links are allowed.";
  }
  if (!parsed.hostname) return "Enter a full web address starting with https://";
  return null;
}

/**
 * Where "View page" points. The academy's own domain when the server knows
 * it; otherwise the current origin, but only when this is not a CourtMastr
 * product host (there `/` is the product landing page, not the academy's).
 * `null` means "no address yet": the panel says so rather than guessing.
 */
export function viewPageHref(
  publicUrl: string | null | undefined,
  location: { origin: string; host: string } | null
): string | null {
  if (publicUrl) return publicUrl;
  if (!location || !location.host) return null;
  if (isPlatformProductHost(location.host, {})) return null;
  return `${location.origin}/`;
}

/**
 * The classes the per-class list shows: every live class, plus any ended or
 * cancelled one still switched on (so it can be switched off). Sorted by
 * title so the list is stable between saves.
 */
export function listableClasses(
  classes: ReadonlyArray<AdminClassPublicProfileView>
): AdminClassPublicProfileView[] {
  return classes
    .filter(
      (row) => row.published || (row.status !== "cancelled" && row.status !== "completed")
    )
    .slice()
    .sort((a, b) =>
      (a.title ?? a.session_id).localeCompare(b.title ?? b.session_id, undefined, {
        sensitivity: "base",
      })
    );
}

export interface ProgramOption {
  value: string;
  label: string;
}

/**
 * The program choices for one class row: every active program, plus the
 * class's current program when it is archived (or no longer listed at all),
 * so a class in an archived program never reads as "No program". Archiving
 * a program keeps the class's program_id on the server.
 */
export function programOptions(
  programs: ReadonlyArray<AdminProgramView>,
  currentProgramId: string | null
): ProgramOption[] {
  const options: ProgramOption[] = programs
    .filter((program) => !program.archived)
    .map((program) => ({ value: program.program_id, label: program.name }));
  if (currentProgramId !== null && !options.some((o) => o.value === currentProgramId)) {
    const current = programs.find((program) => program.program_id === currentProgramId);
    options.push({
      value: currentProgramId,
      label: current ? `${current.name} (archived)` : "Unknown program",
    });
  }
  return options;
}

/**
 * S55: what a new family still cannot find on the public page, in the words
 * the admin acts on. Empty means nothing obvious is missing.
 */
export function publicPageGaps(input: {
  classes: ReadonlyArray<AdminClassPublicProfileView>;
  programs: ReadonlyArray<AdminProgramView>;
  address: string | null | undefined;
  refundPolicyUrl: string | null | undefined;
}): string[] {
  const programs = new Map(input.programs.map((p) => [p.program_id, p]));
  const shown = listableClasses(input.classes).filter(
    (row) => row.published && row.status !== "cancelled" && row.status !== "completed"
  );
  const gaps: string[] = [];
  if (shown.length === 0) gaps.push("No class is shown yet. Switch one on below or on its class page.");
  const unlabelled = shown.filter((row) => {
    const program = row.program_id ? programs.get(row.program_id) : undefined;
    return !(row.level || program?.level) || !(row.age_band || program?.age_band);
  }).length;
  if (unlabelled > 0) {
    gaps.push(
      unlabelled === 1
        ? "1 shown class has no level or no ages, so parents cannot tell if it fits."
        : `${unlabelled} shown classes have no level or no ages, so parents cannot tell if they fit.`
    );
  }
  if (!input.address?.trim()) gaps.push("No address: add it in Academy profile.");
  if (!input.refundPolicyUrl?.trim()) gaps.push("No refund policy link: add it in Academy profile.");
  return gaps;
}
