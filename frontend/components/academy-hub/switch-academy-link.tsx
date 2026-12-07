"use client";

import { ACADEMY_HUB_SWITCH_URL } from "@/lib/academy-hub/targets";
import { useIsNativeApp } from "@/lib/use-native-app";

interface SwitchAcademyLinkProps {
  className?: string;
}

/**
 * "Switch academy", shown only inside the iOS/Android app: on the web each
 * academy is its own site, so there is nothing to switch. Lands on the hub
 * with auto-open off, or the hub would send the visitor straight back.
 */
export function SwitchAcademyLink({ className = "" }: SwitchAcademyLinkProps) {
  if (!useIsNativeApp()) return null;
  return (
    <a href={ACADEMY_HUB_SWITCH_URL} data-testid="switch-academy-link" className={className}>
      Switch academy
    </a>
  );
}
