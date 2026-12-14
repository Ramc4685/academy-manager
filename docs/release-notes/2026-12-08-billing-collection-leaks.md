# Autopay collection: revived ladders and settling debits

PR: #1273

## What changed
Autopay now collects again when an invoice is owed again. A finished ladder
(paid, or stopped because autopay was paused) re-arms once the invoice is
reopened by a bank return or dispute, or once autopay resumes, unless a charge
is still settling. The re-armed ladder uses new PaymentIntent keys. A ladder
waiting on a bank debit now moves on when that debit fails, including a
parent's pay-link debit and failures whose webhook never arrived:
reconciliation asks Stripe about debits that have been parked for 3 days or
more, records the failure under the webhook's key, and sends a Sentry alert
for any debit still unsettled after 5 days. Each parked ladder is looked up
at most once a day, and each debit is alerted on once. A registration checkout paid by
bank debit is no longer marked paid until Stripe confirms the money settled
(`checkout.session.async_payment_succeeded`). If the debit fails, the payment
is marked failed. A ladder whose last charge outcome was unknown (a lost Stripe
response or a technical park) when autopay was turned off is never re-armed:
it stays stopped as `autopay_not_active_outcome_unknown` for staff to check.
A registration checkout event with no `payment_status` is treated as unsettled.

## Deploy notes
None. No migration or env change. Existing `dunning_states` rows have no
`rearm_count` field, so they read as 0 and keep their current keys. Confirm
the Stripe webhook endpoint is subscribed to
`checkout.session.async_payment_succeeded` and
`checkout.session.async_payment_failed`.

## Risk / rollback
Invoices that were left uncollected (returned or disputed after paying, or
with autopay resumed mid-ladder) will be charged on the first tick after
deploy if autopay is active. Expect a one-time batch of charges. Rollback is a
plain revert, but it does not undo charges or failure rows already written:
charges made by re-armed ladders stay charged, and failed attempt rows that
reconciliation recorded stay in the ledger. Re-armed rows keep `rearm_count`,
`settling_checked_at` and `settling_alerted_pis` fields, which older code
ignores.
