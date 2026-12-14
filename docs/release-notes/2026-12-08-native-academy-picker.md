# Native academy picker

PR: TBD

## What changed

New iOS and Android builds open the academy picker on a signed-out launch and let users choose another academy from app sign-in and account screens. BLNO and Demo can open in the app. Other academy domains open in the system browser.

## Deploy notes

Run `pnpm sync:release` in `mobile/` before building both native packages so Android compiles the patched Capacitor dependency. The picker requires an updated native build. The app still starts on the BLNO origin to preserve existing sessions.

## Risk / rollback

Check signed-in BLNO relaunch, signed-out launch, Demo sign-in, and switching back to BLNO on both platforms. Revert the native configuration and Android dependency patch in the next build to restore the previous sign-in entry and navigation.
