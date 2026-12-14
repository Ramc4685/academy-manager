import { existsSync } from "node:fs";

import type { CapacitorConfig } from "@capacitor/cli";

// Spike: the shell loads the deployed Next.js app instead of bundling it,
// because the frontend renders on the server (OpenNext on Workers).
// MOBILE_SERVER_URL picks the target at `cap sync`; default is the local dev
// server (iOS simulator shares the Mac's localhost; Android: `adb reverse tcp:3001 tcp:3001`).
const serverUrl = process.env.MOBILE_SERVER_URL ?? "http://localhost:3001";
// Store builds set MOBILE_RELEASE=1 so a forgotten MOBILE_SERVER_URL fails the sync
// instead of shipping an app pointed at localhost over cleartext.
if (process.env.MOBILE_RELEASE === "1" && !serverUrl.startsWith("https://")) {
  throw new Error(`MOBILE_RELEASE builds need an https MOBILE_SERVER_URL, got ${serverUrl}`);
}
// server.url stays the bare origin: iOS treats any full-page load whose URL does not
// start with server.url as external and opens it in Safari (sign-out did exactly that
// when the path lived here).
const origin = new URL(serverUrl).origin;
const HUB_HOST = "academy.courtmastr.com";
const BLNO_HOST = "blno-academy.courtmastr.com";
const DEMO_HOST = "demo-academy.courtmastr.com";
const IN_APP_ACADEMY_HOSTS = [HUB_HOST, BLNO_HOST, DEMO_HOST];
const hasProductionHub = IN_APP_ACADEMY_HOSTS.some((host) => origin === `https://${host}`);

const ACADEMY_HUB_MARKER = "CourtMastrHub/1";
const NATIVE_AUTH_MARKER = "CourtMastrNativeAuth/1";

// Keep local builds pointed at their own login. Native Google/Apple has its
// own capability, based on the Firebase config bundled into the build.
function appUserAgent(configFile: string): string | undefined {
  const markers = [];
  if (hasProductionHub) markers.push(ACADEMY_HUB_MARKER);
  if (existsSync(configFile)) markers.push(NATIVE_AUTH_MARKER);
  return markers.join(" ") || undefined;
}

const config: CapacitorConfig = {
  appId: "com.courtmastr.academy",
  appName: "Academy",
  webDir: "www",
  // Matches the manifest theme so launch and overscroll never flash white.
  backgroundColor: "#0a0a0a",
  server: {
    url: origin,
    // Not `/` (the marketing landing on the product host): /post-login sends signed-in
    // users to their home and signed-out users to the academy picker in production.
    // iOS refuses to start unless www/post-login exists locally, even though the
    // page itself comes from the server; www/post-login/ is that placeholder.
    appStartPath: "/post-login",
    cleartext: serverUrl.startsWith("http://"),
    // Exact hosts only. These academy hosts also appear in WKAppBoundDomains
    // so iOS keeps its service worker. Other academy hosts open in the browser.
    allowNavigation: [
      "checkout.stripe.com",
      ...(hasProductionHub ? IN_APP_ACADEMY_HOSTS : [DEMO_HOST]),
    ],
  },
  plugins: {
    // The web Firebase SDK owns the session; the native SDKs only collect the
    // Google/Apple token (frontend/lib/auth/native-sign-in.ts).
    FirebaseAuthentication: {
      skipNativeAuth: true,
      providers: ["google.com", "apple.com"],
    },
    // Off until the person turns on app lock (frontend/lib/auth/native-biometric.ts).
    // On, it hides the app-switcher snapshot; Android's FLAG_SECURE also blocks screenshots.
    PrivacyScreen: { enable: false, preventScreenshots: false },
  },
  ios: {
    appendUserAgent: appUserAgent("ios/App/App/GoogleService-Info.plist"),
    // Service workers in WKWebView need App-Bound Domains (WKAppBoundDomains in Info.plist).
    limitsNavigationsToAppBoundDomains: true,
  },
  android: {
    appendUserAgent: appUserAgent("android/app/google-services.json"),
  },
  // Both Capawesome Firebase plugins' READMEs require this to avoid a SwiftPM
  // package identity collision (capawesome-team/capacitor-firebase#959).
  experimental: {
    ios: {
      spm: {
        packageOptions: {
          "@capacitor-firebase/authentication": { symlink: true },
          "@capacitor-firebase/messaging": { symlink: true },
          "@capgo/capacitor-native-biometric": { symlink: true },
          "@capacitor-community/privacy-screen": { symlink: true },
        },
      },
    },
  },
};

export default config;
