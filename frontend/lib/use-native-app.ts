"use client";

import { useSyncExternalStore } from "react";

import { nativePlatform } from "@/lib/auth/native-sign-in";

const noSubscribe = () => () => {};

export const isNativeApp = (): boolean => nativePlatform() !== null;

/** Appended to the native user agent only by app builds that can open the hub in-app. */
const ACADEMY_HUB_MARKER = "CourtMastrHub/1";

/**
 * True only in an app build that allows navigation to the hub host. Older
 * installed builds pin `server.url` to one academy and open other hosts in
 * Safari, so they keep the in-app /login and show no "Switch academy" links.
 */
export const canUseAcademyHub = (): boolean =>
  isNativeApp() && window.navigator?.userAgent?.includes(ACADEMY_HUB_MARKER) === true;

/** `canUseAcademyHub` for render; false on the server so first paint matches the web. */
export function useCanUseAcademyHub(): boolean {
  return useSyncExternalStore(noSubscribe, canUseAcademyHub, () => false);
}

/**
 * True inside the iOS/Android app shell, where a CSV download or
 * `window.print()` goes nowhere, so those actions are hidden there.
 * False on the server, so the first paint matches the web build.
 */
export function useIsNativeApp(): boolean {
  return useSyncExternalStore(noSubscribe, isNativeApp, () => false);
}
