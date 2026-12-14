# clear-email-confirmation-on-admin-edit

PR: #1264

## What changed
When staff change a user's email in the admin directory, the old email confirmation is now cleared, so the new address no longer shows as confirmed until the user confirms it themselves. Re-saving the same address (including a casing-only change) keeps the confirmation, and a failed Firebase update restores it along with the old email.

## Deploy notes
None. No migration; existing records that were retyped before this fix keep their stale confirmation.

## Risk / rollback
Low. `email_confirmed_at` only feeds profile completeness, not authorization; the worst case is a parent seeing a "confirm your email" prompt again. Roll back by reverting the PR.
