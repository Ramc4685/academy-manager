import { redirect } from "next/navigation";

import { publicPageBrand } from "@/lib/public-page/metadata";
import { loadPublicAcademyPage } from "@/lib/public-page/server-fetch";

import LoginPage from "./login-client";

/**
 * Row 15: server wrapper so the login header can show the academy's name and
 * mark on an academy host (`CourtMastr` on the platform host, unchanged).
 * Shares the same cached per-request read `/` and its metadata use.
 */
export default async function Login({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const { result } = await loadPublicAcademyPage();
  // Existing redirects and auth callbacks carry state on the original host.
  if (result.kind === "platform" && Object.keys(await searchParams).length === 0) {
    redirect("/app");
  }
  const academy = publicPageBrand(result);
  return (
    <LoginPage
      academyName={academy?.name ?? null}
      logoUrl={academy?.logo_url ?? null}
      brandColor={academy?.brand_color ?? null}
    />
  );
}
