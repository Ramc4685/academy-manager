# Security Matrix (Persona × Action)

**Status:** Authoritative. Referenced by [ADR-0005](adr/0005-clean-architecture-lite-monolith.md) and all `interfaces/<persona>/` routes.
**Ticket:** P0-07
**Last reviewed:** 2026-12-07

This matrix defines what each persona can do. **Every BFF route in `backend/v2/interfaces/<persona>/` asserts the relevant cell.** A persona that touches an action outside its column returns **404 Not Found** — never 403 — so the route's existence is not leaked.

Negative tests are mandatory: for every row, a test must assert that the *wrong* persona gets 404. Coverage is tracked at the bottom of this file.

## Conventions

- **Yes** — full access via the persona's BFF.
- **Self only** — access limited to the persona's own resource (e.g., a coach views their own payout, never another coach's).
- **Conditional: …** — access depends on a relationship (e.g., "own child", "assigned sessions").
- **No** — the action is not available to this persona; the BFF returns 404 for the path.

A request returning **404** means "the route does not exist for you," regardless of whether the resource exists.

**Coach supervision (#632).** The coach BFF (`interfaces/coach/`) is a *surface*, not a role: it admits `coach` **and** the academy-scoped supervisor roles `admin` / `owner` via `require_coach_surface()`. A supervisor on that surface sees every session in the academy and passes every "assigned to session" check (`CoachAssignedSessionLookup`), so the Admin column's "Yes" cells for attendance and coaching are exercised through the coach routes. Writes stay attributed to the supervisor's own user id; attendance corrections take the admin path (no 48h window). Parents and students still get 404 on every coach route, and platform roles never grant coach-surface access. Design: `docs/superpowers/specs/2026-09-02-admin-coach-coverage-design.md`.

**Staff money tiers (#553).** Academy roles `billing` and `front_desk` are standalone staff tiers (owner decision 2026-09-22); neither implies `admin`. The predicates live in `backend/v2/shared/auth/staff_tiers.py`. `billing` sees family money amounts and records payments a family already made: `POST /admin/billing/invoices/{id}/record-payment` and `POST /admin/payments/{id}/mark-paid` are guarded by `require_staff_tier("billing")` (owner, admin or billing; `interfaces/admin/staff_tier.py`, route set `STAFF_TIER_ROUTE_PATHS`). `front_desk` sees an "owes money" flag only and has no money write. The People CRM family index reads (`GET /admin/families`, `/admin/families/summary`, `/admin/families/{family_id}/record`) are `require_staff_tier("front_desk")` (owner, admin, billing or front desk; L2b): the server serializes money per caller with `money_visibility.family_money_view`, so owner, admin and billing get amounts and front desk gets `money: null` plus the `owes_money` boolean, never an amount (`tests/interface/test_admin_family_index_staff_tiers.py` walks the raw payload). The balance sort and Overdue filter never apply for front desk. Every other CRM route, the family Billing tab and the money reports stay closed to front desk. Every money-moving route (refund, void, discount, undo-paid, adjustments, fees, card charges) stays `require_owner`. Every other admin route stays `require_persona("admin")`, so a bare `billing` or `front_desk` member gets 404 there. Existing `admin` memberships keep the money capabilities they had (admin is in the billing tier). Granting or revoking `billing`/`front_desk` is owner-only, like `admin`/`owner`. Enforced by `tests/structural/test_money_route_staff_tiers.py` and `tests/interface/test_admin_staff_tier_money_routes.py`. The Staff page (`/admin/users/{id}`) offers the staff tiers to owners only. The academy always keeps one live owner: removing the role, replacing every role or disabling the account of the last active owner membership is refused with 409 `Identity.CannotRemoveLastOwner` (`MongoUserRepository._assert_not_last_owner`; invited or suspended owners do not count). Every grant and revoke writes a `user.role_added`/`user.role_removed` audit row. Enforced by `tests/interface/test_staff_role_assignment.py` and `tests/contract/test_staff_role_assignment_real_mongo.py`.

## Matrix

| Action | Admin | Coach | Parent |
|---|:---:|:---:|:---:|
| **Sessions** | | | |
| View all sessions in academy | Yes | No | No |
| View sessions assigned to me | Yes | Yes | No |
| View sessions my child is enrolled in | Yes | No | Yes |
| Create session | Yes | No | No |
| Edit session | Yes | No | No |
| Cancel session | Yes | No | No |
| Read cover options (who is free) and a class date's cancel preview | Yes | No | No |
| Assign cover for a sick coach (Coach is sick flow) | Yes | No | No |
| Request cover for own class date (I can't make it; inbox message only) | No (admins use Coach is sick) | Assigned only | No |
| **Enrollment** | | | |
| Edit roster (add/remove student) | Yes | No | No |
| Confirm enrollment | Yes | No | Conditional: own child, via Stripe checkout |
| Transfer enrollment between sessions | Yes | No | No |
| Pause enrollment | Yes | No | Conditional: own child |
| Resume enrollment | Yes | No | Conditional: own child |
| **Waitlist** | | | |
| Join waitlist | Yes (on behalf) | No | Conditional: own child |
| View waitlist | Yes | No | Conditional: own child only |
| Promote from waitlist | Yes | No | No |
| Skip / remove from waitlist | Yes | No | No |
| **Attendance** | | | |
| Mark attendance for assigned session | Yes | Conditional: assigned to session | No |
| Edit historical attendance | Yes | No | No |
| View attendance for session | Yes | Conditional: assigned to session | Conditional: own child |
| **Health (D-14)** | | | |
| Read a class date's health notes, emergency contacts and parent phone | Yes (own academy) | Conditional: assigned to that class date (lead, cover or assistant) | No |
| **Coaching** | | | |
| Create lesson plan | Yes | Conditional: assigned sessions | No |
| Edit lesson plan | Yes | Conditional: own plans | No |
| View lesson plan | Yes | Conditional: assigned sessions | No |
| Create progress note for student | Yes | Conditional: assigned students | No |
| View progress notes | Yes | Conditional: assigned students | Conditional: own child |
| Read the academy's levels and lesson plans (`GET /coach/pathway`, S68) | Yes | Yes | No (404) |
| **Payments** | | | |
| View payment history (academy-wide) | Yes | No | No |
| View own payment history | N/A | N/A | Yes |
| Issue refund | Yes | No | No |
| Initiate checkout | N/A | N/A | Conditional: own child |
| Cancel subscription | Yes | No | Conditional: own subscription |
| **Finance** | | | |
| View academy revenue | Yes | No | No |
| View own coach payout | Yes | Self only | No |
| View own classes taught and approved or paid payslips (`GET /coach/profile/pay`, S59) | Own only on this route | Self only: never a draft, rate, per-class amount or revenue | No (404) |
| View coach payouts (any) | Yes | No | No |
| Record expense | Yes | No | No |
| **Identity** | | | |
| Invite user | Yes | No | No |
| Edit own profile | Yes | Yes | Yes |
| Reset own password | Yes | Yes | Yes |
| Change another user's role | Yes | No | No |
| Disable / enable account | Yes | No | No |
| **Comms** | | | |
| Send broadcast announcement | Yes | No | No |
| Send DM to coach | Yes | N/A | Yes |
| Send DM to parent | Yes | Yes (assigned children's parents) | N/A |
| View own messages | Yes | Yes | Yes |
| Send message to the academy (`POST /parent/messages`, D-18) | Reads and replies (every admin and owner sees every family's thread) | No | Yes (own thread only; no thread id accepted from the client; 10/hour, 30/day; 1–1000 chars) |
| **Admin / System** | | | |
| View audit logs | Yes | No | No |
| Trigger waiver re-acknowledgement | Yes | No | No |
| Export academy data | Yes | No | No |
| List or unlist the academy in the cross-academy directory (`directory_listed` on `PATCH /admin/academy/public-page`) | Owner only: an admin who sends it gets 403 (the other public-page switches stay admin) | No (404) | No (404) |

## Implementation Rules

1. **Persona path = persona scope.** A route under `interfaces/coach/` may only assert coach-column cells. A coach route attempting an admin action is a design error caught in code review.
2. **404, never 403.** Use FastAPI dependency: `def require_persona(persona: Literal["coach","admin","parent"])` that raises `HTTPException(404)` on mismatch.
3. **Conditional cells are enforced in the use case, not the route.** A coach calling `mark_attendance` for an unassigned session must be rejected by the `mark_attendance` use case (with a domain error `SessionNotAssigned`), not by an ad-hoc check in the route. This keeps authorization in the domain where it can be tested without HTTP.
4. **No persona escalation through the API.** A user with multiple roles (e.g., a parent who is also a coach) makes requests via the persona BFF appropriate to the action. The auth claim's `roles` field is checked against the persona path.
5. **Negative tests are mandatory.** Each row's "No" cells must have a test asserting 404 for that persona on the relevant route. Coverage is tracked below.

## Coverage Tracking

This section is updated per wave as routes ship.

### Wave 1A (Coach Today)

| Action | Coach has access | Wrong persona returns 404 | Test file |
|---|:---:|:---:|---|
| View sessions assigned to me | ✅ implemented | ☐ | `backend/v2/tests/interface/test_coach_today.py` |
| Mark attendance for assigned session | ✅ implemented | ☐ | `backend/v2/tests/interface/test_coach_attendance.py` |
| View attendance for session (coach: assigned) | ✅ implemented | ☐ | `backend/v2/tests/interface/test_coach_today.py` |

| View own classes taught and released payslips (`GET /coach/profile/pay`) | ✅ implemented (coach id is always the signed-in user) | ✅ | `backend/v2/tests/interface/test_coach_pay_route.py`, `backend/v2/tests/contract/test_coach_pay_summary.py` |
| Read the academy's levels and lesson plans (`GET /coach/pathway`) | ✅ implemented (reference content only, no student data) | ✅ | `backend/v2/tests/interface/test_coach_pathway_route.py` |

(Filled in as W1A-09 lands.)

### Academy inbox (D-18, S61)

| Action | Access implemented | Wrong persona returns 404 | Test file |
|---|:---:|:---:|---|
| Send message to the academy | ✅ parent, own thread | ✅ coach, admin | `backend/v2/tests/interface/test_parent_messages_routes.py` |
| Admin reads and replies to family threads | ✅ every admin; private DMs stay private | n/a | `backend/v2/tests/interface/test_admin_academy_inbox.py`, `backend/v2/tests/contract/test_message_repo_tenant_isolation.py` |

### Health notes (S49, decision D-14)

| Action | Coach has access | Wrong persona returns 404 | Test file |
|---|:---:|:---:|---|
| Read a class date's health notes (`GET /coach/roster-health`) | ✅ assigned only | ✅ unassigned coach, assistant on another class, parent, student, other academy | `backend/v2/tests/interface/test_coach_roster_health.py` |
| Admin Today and its health marker (`GET /admin/today`, `GET /admin/today/roster-health`) | Admin only (own academy) | ✅ coach, parent, front desk, other academy | `backend/v2/tests/interface/test_admin_today.py` |

Health notes are served only by their own routes, sent `Cache-Control: no-store`, excluded from the service worker cache (`frontend/app/sw.test.ts`) and the query persister (`frontend/lib/query/persistence.test.ts`), and never ride on the cached coach Today, sessions or plan payloads (schema test in the same file). They never go into lists, exports, digests, push, emails or AI input.

### Academy directory (academy picker, 2026-12-07)

`GET /api/v2/public/directory?q=&limit=&cursor=` is anonymous and **tenant-independent**: the one public route with no tenant at all. `TenancyMiddleware` passes this exact path through without resolving, checking or exposing a tenant (`TENANT_INDEPENDENT_PATHS` in `shared/auth/middleware.py`), so it answers the same on the product host `academy.courtmastr.com` (also a verified BLNO alias), on a suspended academy's host and on an unknown host. It reads only the platform `academies` collection (`MongoAcademyDirectoryRepository`, deliberately not tenant-scoped) and lists only rows with `public_page.directory_listed`, `public_page.published` and `status == "active"`. Each item is the allow-listed `PublicDirectoryEntryDto` (`slug`, `name`, `logo_url`, `sport`, `city`, `host`): never an id, contact detail, status or setting, enforced by `tests/structural/test_public_page_dto_no_leak.py`. `q` is capped at 64 characters by the route, rejected with 422 if it holds a non-printable character (Mongo refuses a NUL byte in a `$regex`), and escaped (`re.escape`) before it reaches a `$regex`; `limit` is 1 to 50; the cursor is an opaque base64url slug of at most 200 characters, compared as a plain string. Only slug-shaped rows are read, so a legacy slug never empties a page or lands in a cursor. `city` is null until academies carry a city. Rate limited at 60 per client IP per minute. Responses carry `Cache-Control: public, max-age=60`, so an unlisted or paused academy can stay visible in a cached response for up to a minute. ADR-0007 section 6 records the exception. New academies are hidden by default (`directory_listed` false); only an owner can list one.

| Action | Access implemented | Negative cases | Test file |
|---|:---:|:---:|---|
| Read the directory | ✅ anonymous, any host | ✅ unlisted, unpublished and suspended academies never appear; same body on two tenants' hosts and an unknown host; a bearer token is ignored; a NUL in `q` is 422, not a 500 | `backend/v2/tests/interface/test_public_directory_routes.py`, `backend/v2/tests/contract/test_academy_directory_real_mongo.py` (real `mongod`), `backend/v2/tests/interface/test_public_page_rate_limit.py` |
| List or unlist the academy | ✅ owner | ✅ admin 403 whenever the key is sent | `backend/v2/tests/interface/test_admin_public_page_settings_routes.py` |

### Wave 1B, 2, 3 — Not yet started

## Change Process

Adding or modifying a row requires:

1. PR updating this file.
2. PR adding the route or modifying the use case.
3. PR adding negative tests for the affected wrong-persona cells.

A row may not ship to production until all three are merged.
