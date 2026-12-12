# Registration checkout payments now show on the family's bill

PR: TBD

## What changed
- When a parent pays the first month at online registration, approving the registration now records that month: the checkout payment becomes a ledger payment, a paid first-month invoice is written at the amount charged, and the payment is allocated to it. Before this, Stripe took the money but the family page showed $0 paid and no invoice for that month. The same happens when a paid registration that was waitlisted is activated from a waitlist offer.
- Each child's checkout pays only that child's month, so sibling registrations are never cross-allocated. Approving twice, or a re-delivered Stripe webhook, finds the month already recorded and writes nothing new. If the month already has an invoice, the payment is allocated to it instead of creating a second one.
- A refund of a recorded checkout now also shows on the first-month invoice.
- Each recording leaves a "Registration payment recorded" row in the billing audit log.
- New `scripts/prod/repair_registration_checkout_payments.py` finds paid registration checkouts that never reached the ledger. It is read-only by default and writes its proposals to a CSV outside the repository. `--apply` records only the rows that map to exactly one billed enrollment, match their quote, were not refunded, and have no invoice yet for that month. Everything else is listed for a person to decide.

## Deploy notes
No migration. After deploy, run the repair script read-only against production, have the owner review the list, and run `--apply --i-know-this-is-production` only with the owner's approval.

## Risk / rollback
- The recording runs after the enrollment is created and never blocks approval. A failure is logged as `registration_checkout_ledger_failed`, and the repair script can record that payment later.
- The payment is made allocatable before any invoice is written, so a failure part-way never leaves an open invoice for a month the family already paid.
- Rollback: revert the PR. Invoices already recorded stay correct (paid, balance zero).
