# Staff roster adds no longer freeze a free first month when a class has nothing scheduled

PR: TBD

## What changed
- When staff added a student ("send payment link" or "enroll free") to a class with no date in that month, the monthly billing path saved the first month as priced at $0 (ratio 0/0). Every later run replayed that $0, so the month stayed free even after staff fixed the schedule, and "Bill this month" said there was no monthly price to bill. Now a first month with no scheduled class is left unbilled and unpriced. Once the schedule has dates, the next monthly run or "Bill this month" prices it normally.
- First-month records already saved at 0/0 by older runs are no longer read as the month's price, so those months price normally too once their schedule is fixed.
- A class with no dates is skipped for that one student. It never stops the monthly run for the rest of the academy. A class priced at $0 with dates on its schedule still bills $0, as before.
- The "Add to roster" dialog keeps Add enabled when it shows the schedule error. Adding the student no longer gives the month away, and staff can still set up a roster before the schedule is ready.

## Deploy notes
None. No migration and no settings change.

## Risk / rollback
- Students added before this release to a class with no dates that month have a stale $0 record. After deploy and a schedule fix, the next run bills that month from the student's join date. If the monthly run for that month has already happened, use "Bill this month".
- Rollback: revert the PR.
