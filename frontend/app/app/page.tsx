import type { Metadata } from "next";
import { headers } from "next/headers";
import { notFound } from "next/navigation";

import { brand } from "@/lib/brand";
import { AcademyHub } from "@/components/academy-hub/academy-hub";
import { isPlatformProductHost } from "@/lib/public-page/host";

export const metadata: Metadata = {
  title: `Choose your academy | ${brand.productName}`,
  robots: { index: false },
};

/**
 * The academy picker. It lives only on the product host
 * (academy.courtmastr.com/app); a tenant host has no hub, so `/app` there is
 * the ordinary 404.
 */
export default async function AcademyHubPage() {
  const host = (await headers()).get("host");
  if (!isPlatformProductHost(host, process.env)) notFound();
  return <AcademyHub />;
}
