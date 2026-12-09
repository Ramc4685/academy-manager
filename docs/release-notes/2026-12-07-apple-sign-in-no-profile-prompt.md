# apple-sign-in-no-profile-prompt

PR: #1263

## What changed
Parents who register with Sign in with Apple are no longer asked to type their name or confirm their email (App Store Guideline 4 rejection, build 1.0 (6)). The name Apple shares on first sign-in is sent with `POST /register/parent` (optional `display_name`), saved on the account and prefilled into onboarding; on the parent step an Apple account sees "Signed in with Apple as ..." with an optional edit, and only the phone is required. Apple registrations stamp `email_confirmed_at`. Re-registering no longer overwrites a real account name with the email fallback. Sign in with Apple on the login screen now creates the parent account (Google still shows "no account"). Older Apple accounts are marked email-confirmed on their next profile read, only when the verified token's email matches the stored one. The waiver signer name is prefilled whenever the parent's name is known (still editable), and the review screen shows "Signed in with Apple" instead of a blank name. Forwarded names and the token `name` claim are cleaned (control/format characters dropped, 120-char cap) and, for Apple, only fill a blank name.

## Deploy notes
None. No migration, no env vars. Backend and frontend both deploy; the iOS shell loads the web app, so no native rebuild is needed for the fix itself.

## Risk / rollback
Low. Email/password and Google keep the required name fields. If wrong, Apple parents may see a blank name on staff screens (they can add it in My profile). Accepted by the owner: a rostered parent who signs in with Apple using Hide My Email on the login screen gets a new, empty family; staff merge the rare duplicate. Roll back by reverting the PR; the new request field is optional, so old clients and the new backend stay compatible.
