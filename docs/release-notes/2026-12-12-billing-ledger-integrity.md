# Billing Health flags family bills that look wrong

PR: TBD

## What changed
- Billing Health has a new card that lists the families whose bills look wrong, each linking to that family's Billing tab. It finds three gaps:
  - **A settled payment over an hour old that pays no invoice.** Its family page shows $0 paid. This includes checkouts from before ledger payments existed.
  - **A first month that was priced and consumed at checkout for an enrollment, with no paid payment and no sent or paid invoice.** Quotes from abandoned checkouts carry no enrollment and are ignored.
  - **A billed enrollment with no invoice this month.** This is checked only once the month's billing run has written invoices. Not-billed students, such as coaches' children, are never flagged.
- The daily ops digest counts these gaps across every academy and flags the digest when any exist.

## Deploy notes
No migration and no new indexes. The check reads existing collections on page load and once a day for the digest.

## Risk / rollback
- The check is read-only. If it fails, the card says the check could not run, and the rest of Billing Health is unaffected.
- Rollback: revert the PR.
