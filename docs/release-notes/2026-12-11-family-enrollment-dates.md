# Family page shows when each child joined, started billing and left

PR: #1275

## What changed
- Each class on a family's Billing tab now has a muted line: "Joined Sep 3 · Billing from Oct 1", or just "Joined Sep 3" when billing started the same day. The year shows only for dates outside the current year.
- A scheduled end-of-month drop adds "Leaving on <date>". Paused classes keep "resumes <date>".
- Classes a child has left read "Joined … · Left …". They are dimmed, show their price as "was $X/mo" and sort after the child's live classes.
- The family header reads "N students · Family since Mon YYYY", from the earliest class any child joined, left classes included.
- Dates are academy-local days. A date that was never recorded is left out rather than guessed.
- The family billing response gains optional `enrolled_on`, `billing_start_on`, `ended_on` and `leaving_on` on each enrollment. This is read-only, with no new endpoint.

## Deploy notes
None. No migration. Older enrollments with no `enrolled_at` fall back to the row's `created_at`. Rows with neither show no date line.

## Risk / rollback
- Read-only display. Billing, invoicing and autopay are untouched.
- Rollback is a plain revert.
