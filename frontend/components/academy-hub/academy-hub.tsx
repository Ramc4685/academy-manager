"use client";

import { useEffect, useRef, useState, type ReactNode, type SyntheticEvent } from "react";
import { keepPreviousData, useInfiniteQuery } from "@tanstack/react-query";

import { AcademyMark, Button, Card, EmptyState, ErrorNotice } from "@/components/ds";
import { BrandLockup } from "@/components/marketing/brand-lockup";
import { searchAcademyDirectory, type DirectoryAcademy } from "@/lib/api/academy-directory";
import {
  DEMO_ACADEMY_HOST,
  academyLoginUrl,
  readLastAcademy,
  safeAcademyUrl,
  writeLastAcademy,
  type LastAcademy,
} from "@/lib/academy-hub/targets";
import { queryKeys } from "@/lib/query/keys";

const PAGE_SIZE = 10;
const SEARCH_DEBOUNCE_MS = 250;
/** The directory API's own limit on `q`. */
const SEARCH_MAX_CHARS = 64;
/** Long enough to read "Opening…" and press "Choose another academy". */
const AUTO_OPEN_DELAY_MS = 1500;

function storage(): Storage | undefined {
  try {
    return typeof window === "undefined" ? undefined : window.localStorage;
  } catch {
    // Blocked storage throws on access; the hub then just forgets choices.
    return undefined;
  }
}

function useDebounced<T>(value: T, delay: number): T {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const id = window.setTimeout(() => setDebounced(value), delay);
    return () => window.clearTimeout(id);
  }, [value, delay]);
  return debounced;
}

/**
 * The academy picker at `academy.courtmastr.com/app`. Choosing an academy
 * leaves for that academy's own host (sessions are per origin); every target
 * goes through `safeAcademyUrl`.
 */
export function AcademyHub() {
  const [query, setQuery] = useState("");
  const debouncedQuery = useDebounced(query.trim(), SEARCH_DEBOUNCE_MS);
  const [last, setLast] = useState<LastAcademy | null>(null);
  const [autoOpening, setAutoOpening] = useState(false);
  const [rememberChoice, setRememberChoice] = useState(true);
  const autoTimer = useRef<number | null>(null);

  const directory = useInfiniteQuery({
    queryKey: queryKeys.hub.directory(debouncedQuery),
    queryFn: ({ pageParam }) =>
      searchAcademyDirectory({ q: debouncedQuery, limit: PAGE_SIZE, cursor: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.next_cursor,
    // Keep the last results on screen while a new search loads, so the list doesn't flicker.
    placeholderData: keepPreviousData,
  });
  const academies = directory.data?.pages.flatMap((p) => p.items) ?? [];

  useEffect(() => {
    const stored = readLastAcademy(storage());
    setLast(stored);
    const switching = new URLSearchParams(window.location.search).get("switch") === "1";
    const target = stored ? academyLoginUrl(stored.host) : null;
    if (!stored?.autoOpen || switching || !target) return;
    setAutoOpening(true);
    // replace, so Back from the academy returns past the hub instead of re-forwarding.
    autoTimer.current = window.setTimeout(() => window.location.replace(target), AUTO_OPEN_DELAY_MS);
    return () => {
      if (autoTimer.current !== null) window.clearTimeout(autoTimer.current);
    };
  }, []);

  function cancelAutoOpen() {
    if (autoTimer.current !== null) window.clearTimeout(autoTimer.current);
    autoTimer.current = null;
    setAutoOpening(false);
    if (last) {
      const next = { ...last, autoOpen: false };
      writeLastAcademy(storage(), next);
      setLast(next);
    }
  }

  function setAutoOpen(autoOpen: boolean) {
    if (!last) return;
    const next = { ...last, autoOpen };
    writeLastAcademy(storage(), next);
    setLast(next);
  }

  function forgetLast() {
    writeLastAcademy(storage(), null);
    setLast(null);
  }

  function open(host: string, name: string, autoOpen = rememberChoice) {
    const target = academyLoginUrl(host);
    if (!target) return;
    writeLastAcademy(storage(), { host, name, autoOpen });
    window.location.assign(target);
  }

  if (autoOpening && last) {
    return (
      <HubShell>
        <Card data-testid="hub-auto-open" className="text-center shadow-sm">
          <div aria-live="polite">
            <p className="text-sm text-rally-muted">Opening</p>
            <p className="mt-1 font-display text-xl font-bold text-rally-ink">{last.name}</p>
            <p className="text-sm text-rally-muted">{last.host}</p>
          </div>
          <Button
            variant="secondary"
            size="lg"
            data-testid="hub-auto-open-cancel"
            onClick={cancelAutoOpen}
            className="mt-5"
          >
            Choose another academy
          </Button>
        </Card>
      </HubShell>
    );
  }

  return (
    <HubShell>
      {last && (
        <Card p={16} data-testid="hub-last-academy" className="shadow-sm">
          <p className="text-xs font-semibold uppercase tracking-wide text-rally-muted">Last used</p>
          <div className="mt-2 flex items-center gap-3">
            <button
              type="button"
              onClick={() => open(last.host, last.name, last.autoOpen)}
              className="flex min-h-touch min-w-0 flex-1 items-center gap-3 rounded-md text-left"
            >
              <AcademyMark name={last.name} size={40} />
              <AcademyName name={last.name} host={last.host} />
            </button>
            <Button variant="ghost" size="lg" data-testid="hub-forget-last" onClick={forgetLast}>
              Forget
            </Button>
          </div>
          <label className="mt-3 flex min-h-touch items-center gap-2 text-sm text-rally-ink">
            <input
              type="checkbox"
              data-testid="hub-auto-open-toggle"
              checked={last.autoOpen}
              onChange={(e) => setAutoOpen(e.target.checked)}
              className="h-4 w-4"
            />
            Open this academy automatically
          </label>
        </Card>
      )}

      <Card p={16} className="shadow-sm">
        <label htmlFor="hub-search" className="font-display text-lg font-bold text-rally-ink">
          Find your academy
        </label>
        <input
          id="hub-search"
          type="search"
          data-testid="hub-search"
          autoComplete="off"
          maxLength={SEARCH_MAX_CHARS}
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Academy name"
          className="mt-3 block min-h-touch w-full rounded-md border border-rally-line px-3 text-base text-rally-ink focus:outline-none focus:ring-2 focus:ring-rally-cobalt-600"
        />
        <DirectoryResults
          academies={academies}
          status={directory.status}
          retrying={directory.isRefetching}
          onRetry={() => void directory.refetch()}
          onOpen={(a) => open(a.host, a.name)}
        />
        {debouncedQuery && !directory.isPlaceholderData && directory.hasNextPage && (
          <Button
            variant="secondary"
            size="lg"
            full
            onClick={() => void directory.fetchNextPage()}
            disabled={directory.isFetchingNextPage}
            className="mt-3"
          >
            {directory.isFetchingNextPage ? "Loading…" : "Show more"}
          </Button>
        )}
        <label className="mt-3 flex min-h-touch items-center gap-2 text-sm text-rally-muted">
          <input
            type="checkbox"
            data-testid="hub-remember-choice"
            checked={rememberChoice}
            onChange={(e) => setRememberChoice(e.target.checked)}
            className="h-4 w-4"
          />
          Open my academy automatically next time
        </label>
      </Card>

      <section
        data-testid="hub-demo-card"
        className="rounded-xl bg-rally-night p-4 text-white shadow-sm"
      >
        <p className="font-display text-lg font-bold">Just looking?</p>
        <p className="mt-1 text-sm text-white/70">
          Explore a sample academy with classes, attendance and skills already filled in.
        </p>
        <a
          href={academyLoginUrl(DEMO_ACADEMY_HOST) ?? undefined}
          data-testid="hub-demo-link"
          className="mt-3 inline-flex min-h-touch items-center rounded-md bg-rally-volt-400 px-4 text-sm font-semibold text-rally-ink hover:bg-rally-volt-300"
        >
          Explore the demo academy
        </a>
      </section>

      <InviteLinkForm />
    </HubShell>
  );
}

function HubShell({ children }: { children: ReactNode }) {
  return (
    <main className="min-h-dvh bg-rally-paper font-body text-rally-ink pt-[env(safe-area-inset-top,0px)]">
      <div className="mx-auto flex w-full max-w-md flex-col gap-4 px-4 py-8">
        <BrandLockup tone="light" academyName={null} />
        <h1 className="sr-only">Choose your academy</h1>
        {children}
      </div>
    </main>
  );
}

/** Name with the host under it, so a look-alike academy name can't pass for the real one. */
function AcademyName({ name, host }: { name: string; host: string }) {
  return (
    <span className="min-w-0 flex-1">
      <span className="block truncate font-semibold text-rally-ink">{name}</span>
      <span className="block truncate text-sm text-rally-muted">{host}</span>
    </span>
  );
}

interface DirectoryResultsProps {
  academies: DirectoryAcademy[];
  status: "pending" | "error" | "success";
  retrying: boolean;
  onRetry: () => void;
  onOpen: (academy: DirectoryAcademy) => void;
}

function DirectoryResults({ academies, status, retrying, onRetry, onOpen }: DirectoryResultsProps) {
  if (status === "pending") {
    return <p className="mt-4 text-sm text-rally-muted">Loading academies…</p>;
  }
  if (status === "error") {
    return (
      <ErrorNotice
        className="mt-4"
        message="We couldn't load the academy list."
        onRetry={onRetry}
        retrying={retrying}
      />
    );
  }
  if (academies.length === 0) {
    return (
      <EmptyState
        compact
        data-testid="hub-no-results"
        title="No academy matches that search"
        description="Ask your academy for an invite link."
      />
    );
  }
  return (
    <ul data-testid="hub-results" className="mt-3 divide-y divide-rally-line">
      {academies.map((academy) => (
        <li key={academy.slug}>
          <button
            type="button"
            data-testid={`hub-academy-${academy.slug}`}
            onClick={() => onOpen(academy)}
            className="flex min-h-touch w-full items-center gap-3 py-3 text-left hover:bg-rally-paper"
          >
            <AcademyMark name={academy.name} logoUrl={academy.logo_url} size={40} />
            <AcademyName name={academy.name} host={academy.host} />
            <span aria-hidden="true" className="text-rally-muted">
              ›
            </span>
          </button>
        </li>
      ))}
    </ul>
  );
}

function InviteLinkForm() {
  const [expanded, setExpanded] = useState(false);
  const [link, setLink] = useState("");
  const [error, setError] = useState<string | null>(null);

  function submit(e: SyntheticEvent<HTMLFormElement>) {
    e.preventDefault();
    const url = safeAcademyUrl(link);
    if (!url) {
      setError("That isn't a CourtMastr academy link. Check the link in your invite email.");
      return;
    }
    window.location.assign(url.toString());
  }

  if (!expanded) {
    return (
      <button
        type="button"
        data-testid="hub-invite-toggle"
        onClick={() => setExpanded(true)}
        className="min-h-touch rounded-md text-sm font-semibold text-rally-cobalt-600 hover:underline"
      >
        I have an invite link
      </button>
    );
  }

  return (
    <Card p={16} className="shadow-sm">
      <form noValidate onSubmit={submit} data-testid="hub-invite-form">
        <label htmlFor="hub-invite-link" className="font-semibold text-rally-ink">
          Paste your invite link
        </label>
        <input
          id="hub-invite-link"
          type="url"
          inputMode="url"
          autoComplete="off"
          data-testid="hub-invite-input"
          value={link}
          onChange={(e) => {
            setLink(e.target.value);
            setError(null);
          }}
          placeholder="https://your-academy.courtmastr.com/…"
          aria-invalid={error ? true : undefined}
          aria-describedby={error ? "hub-invite-error" : undefined}
          className="mt-2 block min-h-touch w-full rounded-md border border-rally-line px-3 text-base text-rally-ink focus:outline-none focus:ring-2 focus:ring-rally-cobalt-600"
        />
        {error && (
          <p
            id="hub-invite-error"
            data-testid="hub-invite-error"
            role="alert"
            className="mt-2 text-sm text-status-red-800"
          >
            {error}
          </p>
        )}
        <Button type="submit" size="lg" full className="mt-3">
          Open invite
        </Button>
      </form>
    </Card>
  );
}
