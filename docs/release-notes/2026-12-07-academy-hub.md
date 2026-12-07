# academy-hub

PR: https://github.com/Ramc4685/academy-manager/pull/1262

## What changed
New academy picker at `academy.courtmastr.com/app`: search the academy directory, open the Demo Academy, paste an invite link, and come back to the last-chosen academy automatically (with a "Choose another academy" escape and an opt-out toggle). Inside the iOS/Android app, signed-out `/post-login` now lands on the hub instead of one academy's login (an academy you are still signed in to opens straight to your home), and "Switch academy" appears on tenant login, the 404 page, the admin sidebar account area and the coach and parent profile pages. Academy logos fall back to the monogram when they fail to load and are requested without a referrer.

## Deploy notes
None for this PR alone. The hub reads a built-in mock directory (BLNO, Demo) until the backend `GET /api/v2/public/directory` lands; flip `USE_DIRECTORY_MOCK` in `frontend/lib/api/academy-directory.ts` then. The app shell only reaches the hub after the native release (`server.url`, `allowNavigation` for `*.courtmastr.com`). Optional `NEXT_PUBLIC_ACADEMY_HUB_URL` overrides the hub address (default `https://academy.courtmastr.com/app`).

## Risk / rollback
Web users see only the new `/app` page on the product host; tenant hosts 404 there and every "Switch academy" link is hidden outside the app. Every forward target is validated (https, no credentials or port, directory host or one label under `courtmastr.com`), so the hub is not an open redirect. Roll back by reverting the PR.
