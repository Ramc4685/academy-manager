# academy-directory-api

PR: #1261

## What changed
A new anonymous endpoint, `GET /api/v2/public/directory?q=&limit=&cursor=`,
lists the academies that chose to appear in the CourtMastr app's academy
picker: name, logo, sport, city and the host to open. It answers the same on
every host (it never resolves a tenant), shows only academies that are listed,
published and active, and is rate limited at 60 requests per client per
minute. City is always empty for now, because academies don't record a
city yet. Academy owners get a new "List in the CourtMastr app" switch under
Settings > Public page; admins see it but cannot change it. New academies are
hidden by default.

## Deploy notes
Migration `0250_public_page_directory_listed` runs with the release command:
it lists the Demo Academy and BLNO, touching only rows that have no choice
yet. Every other academy is left as it is, and a missing switch reads as hidden. An academy appears only while its public page is
published, so check that Demo and BLNO have Publish page on.

## Risk / rollback
New read-only route plus one new public-page switch; existing routes are
unchanged apart from the tenancy middleware letting this one path through
without a tenant. Rollback is a plain revert; the stored
`public_page.directory_listed` keys are ignored by older code.
