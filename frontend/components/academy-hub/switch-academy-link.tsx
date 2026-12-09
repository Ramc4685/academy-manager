"use client";

import { ACADEMY_HUB_SWITCH_URL } from "@/lib/academy-hub/targets";
import { useCanUseAcademyHub } from "@/lib/use-native-app";

interface SwitchAcademyLinkProps {
  className?: string;
}

/**
 * "Switch academy", shown only in an app build that can open the hub
 * (`canUseAcademyHub`): on the web each academy is its own site, so there is
 * nothing to switch. Lands on the hub
 * with auto-open off, or the hub would send the visitor straight back.
 */
export function SwitchAcademyLink({ className = "" }: SwitchAcademyLinkProps) {
  if (!useCanUseAcademyHub()) return null;
  return (
    <a href={ACADEMY_HUB_SWITCH_URL} data-testid="switch-academy-link" className={className}>
      Switch academy
    </a>
  );
}
