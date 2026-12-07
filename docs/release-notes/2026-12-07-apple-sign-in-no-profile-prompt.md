# apple-sign-in-no-profile-prompt

PR: TBD

## What changed
Parents who register with Sign in with Apple are no longer asked to type their name or confirm their email (App Store Guideline 4 rejection, build 1.0 (6)). The name Apple shares on first sign-in is sent with `POST /register/parent` (optional `display_name`), saved on the account and prefilled into onboarding; on the parent step an Apple account sees "Signed in with Apple as ..." with an optional edit, and only the phone is required. Apple registrations stamp `email_confirmed_at`. Re-registering no longer overwrites a real account name with the email fallback.

## Deploy notes
None. No migration, no env vars. Backend and frontend both deploy; the iOS shell loads the web app, so no native rebuild is needed for the fix itself.

## Risk / rollback
Low. Email/password and Google keep the required name fields. If wrong, Apple parents may see a blank name on staff screens (they can add it in My profile). Roll back by reverting the PR; the new request field is optional, so old clients and the new backend stay compatible.
