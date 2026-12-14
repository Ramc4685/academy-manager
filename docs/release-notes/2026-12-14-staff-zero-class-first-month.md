# Staff roster adds no longer freeze a free first month when a class has nothing scheduled

PR: #1290

## What changed
- When staff added a student ("send payment link" or "enroll free") to a class with no date in that month, the monthly billing path saved the first month as priced at $0 (ratio 0/0). Every later run replayed that $0, so the month stayed free even after staff fixed the schedule, and "Bill this month" said there was no monthly price to bill. Now a first month with no scheduled class is left unbilled and unpriced. Once the schedule has dates, the next monthly run or "Bill this month" prices it normally.
- First-month records already saved at 0/0 by older runs are no longer read as the month's price, so those months price normally too once their schedule is fixed.
- A class with no dates is skipped for that one student. It never stops the monthly run for the rest of the academy. A class priced at $0 with dates on its schedule still bills $0, as before.
- The "Add to roster" dialog keeps Add enabled when it shows the schedule error. Adding the student no longer gives the month away, and staff can still set up a roster before the schedule is ready.

## Deploy notes
No migration and no settings change. Billing can still change without staff doing anything. A student added earlier this month to a class that had no dates has a stale $0 record, and staff told the family nothing was due. If the class now has dates, the first daily new-enrollment run after deploy invoices that month from the join date and emails the family, or sends the autopay pre-charge notice. Before deploying, check who that affects with a read-only count. Count `billing_calculation_snapshots` rows where `calculation_type` is `FIRST_MONTH_PRORATION`, `status` is `CONSUMED`, `proration_ratio` is `"0/0"`, `enrollment_id` is set, and `billing_period_label` is the current month.

## Risk / rollback
- Staff adds and parent registration now behave differently on purpose. A parent's zero-quote month stays closed even if dates are added later, because checkout marks it settled. A staff-added month with no dates stays open and is billed once a date appears. Don't change one to match the other.
- If the month's regular run already happened before the schedule was fixed, use "Bill this month".
- Rollback: revert the PR.
