# academy-hub

PR: https://github.com/Ramc4685/academy-manager/pull/1262

## What changed
New academy picker at `academy.courtmastr.com/app`: search the academy directory, open the Demo Academy, paste an invite link, and come back to the last-chosen academy automatically (with a "Choose another academy" escape and an opt-out toggle). In app builds that carry the `CourtMastrHub/1` user-agent marker, signed-out `/post-login` now lands on the hub instead of one academy's login (an academy you are still signed in to opens straight to your home), and "Switch academy" appears on tenant login, the 404 page, the admin sidebar account area and the coach and parent profile pages. Each academy row shows its host under the name. Academy logos fall back to the monogram when they fail to load and are requested without a referrer.

## Deploy notes
None for this PR alone. The hub reads a built-in mock directory (BLNO, Demo) until the backend `GET /api/v2/public/directory` lands; flip `USE_DIRECTORY_MOCK` in `frontend/lib/api/academy-directory.ts` then. Installed app builds without the `CourtMastrHub/1` user-agent marker keep today's behaviour (in-app `/login`, no "Switch academy" links), because they open other hosts in Safari. The hub path turns on only in a native build that appends the marker and allows navigation to `*.courtmastr.com`.

## Risk / rollback
Web users see only the new `/app` page on the product host; tenant hosts 404 there and every "Switch academy" link is hidden outside the app. Every forward target is validated (https, no credentials or port, exactly one label under `courtmastr.com`), so the hub is not an open redirect. Roll back by reverting the PR.
