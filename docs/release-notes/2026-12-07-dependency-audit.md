# Dependency audit fixes for 2026-12-07 advisories

PR: #1265

## What changed
Clears the advisories published 2026-12-07 that turned the CI dependency audit red on every PR. Frontend: new pnpm overrides move cross-spawn 7.0.6 to 7.1.2 (via eslint), websocket-driver 0.7.5 to 0.8.3 (via firebase > @firebase/database > faye-websocket, which also lifts websocket-extensions to 0.3.0), and ws 8.21.0/8.22.2 to 8.23.1 (via miniflare and puppeteer-core). Backend: filelock 4.2.10 to 4.3.0. No application code changed and no new audit ignores were added. Also fixes a calendar-bound unit test (`test_ai_usage`) that stamped rows with a fixed November 2026 date and began failing on 1 December.

## Deploy notes
None. No env vars, migrations or config changes.

## Risk / rollback
Low. cross-spawn, ws and filelock are dev or build-time only here. websocket-driver runs only in firebase's Node Realtime Database transport, which the app does not use in the browser. Roll back by reverting this PR.
