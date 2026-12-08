/**
 * Public academy directory for the hub (`GET /api/v2/public/directory`).
 *
 * The backend endpoint is being built in parallel; until it lands the hub
 * reads `MOCK_DIRECTORY`. Flip `USE_DIRECTORY_MOCK` to false once it merges.
 */

import { apiFetch } from "@/lib/api/client";

export interface DirectoryAcademy {
  slug: string;
  name: string;
  logo_url: string | null;
  sport: string | null;
  city: string | null;
  host: string;
}

export interface DirectoryPage {
  items: DirectoryAcademy[];
  next_cursor: string | null;
}

export interface DirectoryQuery {
  q?: string;
  limit?: number;
  cursor?: string | null;
}

// shortcut: mock until the backend directory endpoint merges; then set false.
export const USE_DIRECTORY_MOCK = true;

/** Lane A's rule: the host is always `<slug>.courtmastr.com`. */
const mockAcademy = (slug: string, name: string, city: string | null): DirectoryAcademy => ({
  slug,
  name,
  logo_url: null,
  sport: "Badminton",
  city,
  host: `${slug}.courtmastr.com`,
});

export const MOCK_DIRECTORY: DirectoryAcademy[] = [
  mockAcademy("blno", "BLNO Academy", "Bloomington, IL"),
  mockAcademy("demo-academy", "Demo Academy", null),
];

export function directoryPath({ q, limit, cursor }: DirectoryQuery): string {
  const params = new URLSearchParams();
  if (q?.trim()) params.set("q", q.trim());
  if (limit) params.set("limit", String(limit));
  if (cursor) params.set("cursor", cursor);
  const qs = params.toString();
  return `/public/directory${qs ? `?${qs}` : ""}`;
}

export function searchMockDirectory({ q }: DirectoryQuery): DirectoryPage {
  const needle = (q ?? "").trim().toLowerCase();
  // Like the backend: name and slug only, never city or sport.
  const items = MOCK_DIRECTORY.filter((a) =>
    [a.name, a.slug].some((field) => field.toLowerCase().includes(needle)),
  );
  return { items, next_cursor: null };
}

export async function searchAcademyDirectory(query: DirectoryQuery): Promise<DirectoryPage> {
  if (USE_DIRECTORY_MOCK) return searchMockDirectory(query);
  return apiFetch<DirectoryPage>(directoryPath(query), { authToken: null });
}
