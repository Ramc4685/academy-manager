# Academy discovery and web sign-in

## Current behavior

The product host is also a verified BLNO alias. Its sign-in page opens the BLNO login flow. The academy hub at /app uses a built-in list even though the anonymous directory is live. The directory requires active status, a published class page and an owner listing opt-in.

## Proposed behavior

1. Connect the existing hub to the anonymous directory. Show ten entries on arrival. Search the entire eligible directory by name or slug after a short delay. Offer more results by cursor when search matches exceed ten. Keep the demo and invite links available even when the directory has an outage.
2. Default new academies to listed in both creation paths. An academy appears only when active and routable, regardless of class-page publication. Keep the owner’s listing switch. Academies created under the previous policy retain their publication requirement until the owner explicitly changes directory listing. Only directory fields are public.
3. Send plain product-host /login visits to /app. Give the homepage a Find your academy link that opens the picker without automatic navigation. Keep tenant-host sign-in and existing query-bearing sign-in URLs, including return paths and error recovery, on their current flow. Keep the BLNO alias and existing protected URLs, callbacks, invoices and invite routes in place. The plain shared-host login bookmark now shows the picker. Selecting BLNO uses its canonical academy address.

## Files and verification

- Directory client and hub, plus the existing hub browser spec. Test ordinary browsing, the initial cap, search beyond the initial list, signed-out API access and safe academy destinations.
- Academy bootstrap and platform tenant creation, directory repository and owner settings. Test creation, active vs. provisioning, owner opt-out, and a listed academy with its class page unpublished. Check cursor pagination and hidden records against MongoDB.
- Login server wrapper and platform landing page. Test shared-host login and homepage discovery, tenant-host login, and a shared-host sign-in carrying a BLNO return path. Reuse existing deep-link handling for BLNO.
- Add a release note. Before production approval, verify a signed-out BLNO deep link, a signed-in BLNO bookmark, an invite, a payment return and Demo sign-in on the deployed staging build. The directory response can be cached up to 60 seconds. Rollback is a code revert. No domain, login provider, billing, or database migration is required.

## Verification completed locally

- 165 focused backend tests passed, including real MongoDB coverage for creation defaults, owner visibility, pagination and searching a 121-academy directory.
- 47 frontend unit tests and 15 Chromium browser tests passed. The browser tests cover the directory UI against synthetic API responses.
- Frontend type checking and the production build passed.

## Staging verification

Verified against an isolated local SaaS staging stack with the production frontend build, real MongoDB and Firebase Auth Emulator. Chromium used the academy hostnames through a loopback HTTPS gateway. All accounts, links and payment records were created for the test.

- The shared sign-in opened the picker. A new academy created through bootstrap appeared in live search and opened its own login.
- The homepage link reached the picker. The Demo owner signed in from the picker and reached the Demo dashboard.
- The BLNO admin bookmark preserved the original host and path when opened signed out and signed in.
- A BLNO login invite on the shared host was redeemed. Its password continuation stayed on the original host and the account signed in. BLNO Forgot password generated a new emulator action code. Reset and sign-in succeeded on the canonical BLNO host.
- The BLNO checkout return preserved its application ID across sign-in and loaded a seeded pending-approval status from the backend. Invoice paid and cancelled links both opened BLNO Payments with their original query parameters.

Staging email delivery was disabled. Payment checks used existing return URL shapes and seeded records without running Stripe Checkout or delivering webhooks. Production was not modified or used for these tests.
