# Registration checkout payments now show on the family's bill

PR: #1277

## What changed
- When a parent pays the first month at online registration, approving the registration now records that month: the checkout's own ledger payment is made allocatable, a first-month invoice is written at the amount charged, and the payment pays it. Before this, Stripe took the money but the family page showed $0 paid and no invoice for that month. The same happens when a paid registration that was waitlisted is activated from a waitlist offer.
- Each child's checkout pays only that child's month, so sibling registrations are never cross-allocated. When a parent retried checkout, an older attempt is used only if the newest one never took money. Approving again finds the month already recorded and writes nothing new.
- A month that already has an invoice at a different amount, a partly refunded payment, or a checkout from before ledger payments existed is not recorded automatically; it is logged and listed by the repair script for a person to decide.
- A refund of a recorded checkout now also shows on the first-month invoice.
- Each recording leaves a "Registration payment recorded" row in the billing audit log.
- New `scripts/prod/repair_registration_checkout_payments.py` finds paid registration checkouts that never reached the ledger. It is read-only by default and writes its proposals to a CSV outside the repository. A row is clean only when it maps to exactly one billed enrollment, matches its quote, was not refunded, is the only paid checkout for that month, and that child has no invoice yet for the month (by enrollment or by student, so hand-made drafts are seen). `--apply` records only the clean rows named with `--payment-id`, and always requires `--i-know-this-is-production`.

## Deploy notes
No migration. After deploy, run the repair script read-only against production, have the owner review the list, and run `--apply` with the approved `--payment-id` values only with the owner's approval.

## Risk / rollback
- The recording runs after the enrollment is created and never blocks approval. A failure is logged as `registration_checkout_ledger_failed`, and the repair script finds that payment later.
- The payment is allocated while the new invoice is still a draft, so a failure part-way leaves a draft, which is never emailed or charged, and a retry finishes it under the same keys.
- The payment's unapplied balance is derived from its own allocations and refunds, so recording twice cannot create money.
- Rollback: revert the PR. Invoices already recorded stay correct (paid, balance zero).
