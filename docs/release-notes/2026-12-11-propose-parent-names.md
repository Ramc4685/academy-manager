# Repair script for parent names stored as emails

PR: #1276

## What changed
- New `scripts/prod/propose_parent_names.py` finds parent accounts whose name is blank or just their login email, and proposes a real name from the academy's own records. In order of preference: the registration form, a waiver signature, the student's guardian name (trusted only when the roster's parent email is the account's), an import row, the account holder's own family contact row, and (with `--firebase`) the Firebase display name. Stripe is not used. Parents are found the way the family index finds them, so a parent whose account was created at another academy is included.
- It is read-only by default and writes a CSV of proposals to a path outside the repository.
- `--apply` writes a name only when the registration form, waiver and guardian sources give one full name that they all agree on, and only while the stored name is still blank or the email. Writes go through the staff edit path, so each one leaves a `user.edited` audit row with the reason "Corrected parent name".

## Deploy notes
None. This is an operator script with no app change and no migration. Run it against production only after the parent-name capture release is deployed, and only with `--i-know-this-is-production`.

## Risk / rollback
- It never overwrites a real name. The stored name is re-read just before each write.
- To undo a write, use the `before` value on its audit row and restore the name through the staff edit.
