# Online registration no longer gives a free first month when a class has nothing scheduled

PR: TBD

## What changed
- A first-month quote that found no class in its month priced it at $0, and checkout then marked that month as settled. On 2026-09-01 two families got September free this way. The quote now looks up to 12 months ahead. If the class has classes in a later month (it starts later, or this month is all holidays), the $0 quote stands as before and the monthly run bills from the first real month. If nothing is scheduled ahead either, the quote is refused with `Billing.NoClassesScheduled` (409) and nothing is stored. The error says "This class has no sessions scheduled in <month> or later. Fix the class schedule before families register.", and the admin "Add to roster" dialog shows it instead of its generic price error.
- The parent review step says registration isn't open yet and disables "Continue to checkout". It never shows the staff wording. A class priced at $0, or a quote reduced to $0 by a discount, still registers for free.

## Deploy notes
None. No migration and no settings change.

## Risk / rollback
- If a class's schedule cannot be read, parents now get a "contact the academy" message instead of a free month. Staff fix it on the class schedule.
- A partial month (the schedule shows 1 of 4 classes) still prices only what is scheduled. Billing Health (#1278) is the backstop there.
- Rollback: revert the PR.
