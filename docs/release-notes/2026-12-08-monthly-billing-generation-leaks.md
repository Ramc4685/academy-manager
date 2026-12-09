# Monthly invoice generation: first-month billing and revenue leaks

PR: #1273

## What changed
- New enrollments are billed for their first month even when they join after billing day. A daily sweep invoices rows created this month that have no invoice yet. A registration approved in a later month than it started is billed when it is approved. Staff roster adds and confirmed waitlist offers are left to the sweep.
- A first month is counted from the day the student joined, not the day the invoice runs. Before, a Dec 2 joiner billed on Dec 15 paid half the month, and on Dec 29 paid nothing. Checkout quotes are unchanged: a parent signing up mid-month still pays only for classes ahead.
- A first month that was priced but never invoiced (a failed write, or a "Bill this month" that stopped partway) is now charged the price already worked out, not $0.
- A gear-only invoice no longer stops the month's tuition from being billed. "Bill this month" now fills in a blank draft for the month instead of refusing. A blank draft still stops the monthly run (an admin opened it to fill in), but the row now shows in the dashboard's "no invoice" count.
- One enrollment that fails to bill is logged with its id and counted (`failed_rows`). The rest of the academy is still billed, and the month stays unrecorded so the failed row is tried again every day until the month ends, including runs after billing day.
- A student resumed from a pause or back from a hold after billing day is billed for the rest of that month by the daily sweep (new `resumed_at` stamp on the enrollment). A month that was already invoiced is not billed twice.

- Risk review fixes: "Bill this month" checks every invoice for the month (a newer gear invoice no longer hides the month's tuition) and honours the same skips as the monthly run (Not billed, paused, deferred, cancelling, `skip_periods`). A tuition line typed "fee" holds the month again. The full monthly run applies the drop/re-add and paid-at-checkout guards too, and never bills a month before the row existed. A prior-month catch-up with failed rows is recorded instead of retried all month. A bad row now fails alone during classification as well. A resume into a month whose invoice was voided is logged for staff instead of billed.

## Owner decision needed
- On the 1st and 2nd of each month the daily sweep also covers the prior month. Rows created last month with no invoice for it (staff roster adds, confirmed waitlist offers, copy-class and imported rows; not registrations approved in the month they started) get that month billed, emailed and autopaid. A deploy on the 1st or 2nd back-bills last month this way. Money taken by hand on an invoice not tied to the student is not seen and would be charged again. Count those rows before deploying, or say if the prior-month sweep should be dropped.

## Deploy notes
None. No migration: `resumed_at` is only written on new resumes, so pauses resumed before this deploy are not billed back.

## Risk / rollback
Invoice amounts for first months go up for late runs (correct, but families may notice). Revert this change if the daily sweep bills rows it should not; invoices it created can be voided by hand.
