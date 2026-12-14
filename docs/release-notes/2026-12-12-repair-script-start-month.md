# The registration repair script finds the enrollment when no application is left

PR: #1279

## What changed
- `scripts/prod/repair_registration_checkout_payments.py` mapped a paid checkout to its enrollment only through the registration application or a waitlist hold. Production keeps no application row once a registration is approved, so the read-only run on 2026-12-12 matched none of the five stuck checkouts. When neither exists, the script now falls back to the family's active enrollment that started in the paid month and had that month marked paid at registration. It prefers the class that was paid for; a single match in another class is used and noted as "class changed after checkout", and several matches go to review.

## Deploy notes
No migration. Ship this together with #1277, then re-run the script read-only against production before any `--apply`.

## Risk / rollback
- Script only; nothing runs on its own. Every row is still checked against the existing clean-row rules (one enrollment, matching quote, no refund, no invoice for that month), and `--apply` still records only the payment ids named.
- Rollback: revert the PR.
