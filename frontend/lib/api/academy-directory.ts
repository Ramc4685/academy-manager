/** Public academy directory for the hub (`GET /api/v2/public/directory`). */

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

export function directoryPath({ q, limit, cursor }: DirectoryQuery): string {
  const params = new URLSearchParams();
  if (q?.trim()) params.set("q", q.trim());
  if (limit) params.set("limit", String(limit));
  if (cursor) params.set("cursor", cursor);
  const qs = params.toString();
  return `/public/directory${qs ? `?${qs}` : ""}`;
}

export async function searchAcademyDirectory(query: DirectoryQuery): Promise<DirectoryPage> {
  return apiFetch<DirectoryPage>(directoryPath(query), { authToken: null });
}
