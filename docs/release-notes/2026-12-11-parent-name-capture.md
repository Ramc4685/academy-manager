# Capture parent names, stop overwriting them, flag missing ones

PR: #1274

## What changed
- The email sign-up form asks for "Your name" (required, 2–120 characters, at least one letter). The name is saved on the Firebase account and becomes the parent's name. Google and Apple sign-up are unchanged.
- A later sign-up no longer overwrites a real parent name already on file (for example a roster name staff entered). It only fills a name that is blank or just the email. A name equal to the email counts as no name everywhere.
- Families list: a family whose name is blank or just the email shows "Name missing" with an "Add name" button, and a new "Name missing" view lists them. Where the roster has a real name, the list now shows it instead of the email.
- The family page title, the Billing header and the Details tab show "Name missing". The title and the Details tab offer "Add name" (or "Edit name" on Details). Saving uses the existing audited admin user edit with the reason "Corrected parent name". Email stays read-only there. The buttons show only to admin-persona staff, and only for families with a login account; front desk and billing staff see the label without the button.
- Staff name edits now drop control and invisible characters, like the sign-up name.
- The billing-setup invite no longer stores an internal parent id as the parent's name.

## Deploy notes
None. No migration and no data change. Existing email-only names stay until staff add them or the repair script (separate PR) runs, so emails to those families still say "Hi <email>".

## Risk / rollback
- If the sign-up name step fails, Firebase account creation already happened; the parent sees the error and signs in, and the name stays editable by staff.
- Rollback is a plain revert. Names already captured stay; nothing is migrated.
