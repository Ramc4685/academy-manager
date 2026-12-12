# Billing Health flags family bills that look wrong

PR: #1278

## What changed
- Billing Health has a new card that lists the families whose bills look wrong, each linking to that family's Billing tab. It finds three gaps:
  - **A settled payment over an hour old that pays no invoice.** Its family page shows $0 paid. This includes checkouts from before ledger payments existed. Payments are left off while their registration waits for approval or a waitlist offer, or for its refund to finish. So is a checkout whose money became withdrawal credit.
  - **A first month quoted at registration and never paid or invoiced.** An active, billed enrollment whose start month was marked paid at registration, where the family's checkout quote for that month was priced above $0, no payment settled for it, and no sent, paid or voided invoice records the month. A paid checkout that never reached an invoice is listed once, as a payment that pays no invoice, not again here; a free (zero-quote) first month is never listed. Checkout quotes never record their enrollment, so the family and month link them.
  - **A billed enrollment with no invoice this month.** This is checked only once the academy's monthly run for its own local month has succeeded, using the run's own skip rules. Not-billed students, such as coaches' children, are never flagged. The dashboard's "no invoice" count shares these rules, so it no longer counts a re-added child whose month the earlier enrollment already holds.
- Each kind of gap shows up to 50 rows, so a backlog of one kind never hides the others.
- The daily ops digest shows the count across active academies (suspended and cancelled ones are skipped). It is a standing count, so it appears in the body but does not mark the digest as needing attention.

## Deploy notes
No migration and no new indexes. The card loads once when Billing Health opens, through a new owner-only `GET /api/v2/admin/billing/ledger-integrity`, and does not poll; the digest computes it once a day. Expect pre-ledger checkouts on the card until they are repaired.

## Risk / rollback
- The check is read-only. If it fails, the card says it could not run and the rest of Billing Health is unaffected; in the digest, one academy's failure is logged and the others are still counted.
- Rollback: revert the PR.
