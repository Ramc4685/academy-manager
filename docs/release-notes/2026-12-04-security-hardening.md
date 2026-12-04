# security-hardening

PR: #1257

## What changed
A security pass across the API, the web proxy, the mobile shell and the seed
data.

- Admins can no longer change the sign-in email of a person who also belongs to
  another academy or holds a platform role; that edit was a route to taking
  over the person's access elsewhere. The admin sees a 409 with an explanation.
- The web proxy no longer treats the `__cm_identity` cookie as a login. The
  cookie is now only a "signed in" marker for page routing; API calls are
  authenticated by the header the page sends. This closes cross-subdomain
  request forgery between academy sites. The proxy also refuses path segments
  that would reach outside `/api/v2/` and never forwards `x-internal-*` headers.
- The API rejects request bodies over 8 MB before reading them, keys rate
  limits per IPv6 /64, ignores a forwarded host that does not come from our
  proxy, and no longer serves `/docs`, `/redoc` or `/openapi.json` in
  production.
- Error tracking no longer receives request bodies, the proxy token headers or
  device tokens in paths. Anonymous "academy not available" responses no longer
  include the internal academy id or reason, and failed login invites return a
  generic message.
- Production refuses to boot if `FIREBASE_AUTH_EMULATOR_HOST` is set.
- Parent onboarding fields are length-bounded; payroll and payout spreadsheets
  can no longer carry formulas built from session titles.
- The backend container runs as a non-root user. The Android app no longer
  allows OS backups of its data.
- Seed scripts, tests and docs use synthetic families instead of real ones.
- Dependencies: `websocket-driver`, `glob` and `minimatch` are pinned to
  patched releases (frontend and mobile); `numpy`, `pandas` and `passlib` are
  removed from the backend image.

## Deploy notes
No migration and no new environment variable. Check before approving the
deploy that the Fly app has no `FIREBASE_AUTH_EMULATOR_HOST` secret
(`fly secrets list`), or the new image will refuse to start. The first boot is
also the first as a non-root user: watch the release command and the health
check. Signed-in users keep working; their old identity cookie is simply
ignored and replaced on the next API call. The Android backup change ships
with the next store build.

## Risk / rollback
The proxy change is the widest: if any page relied on the cookie instead of
the header, its API calls would return 401. All calls go through `apiFetch`,
which sends the header, and the unit tests cover the proxy. A client sending
more than 8 MB in one request now gets 413 (the largest legitimate upload is a
5 MB photo). Rollback is a plain revert and redeploy.
