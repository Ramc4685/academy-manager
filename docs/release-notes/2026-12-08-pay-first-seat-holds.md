# Pay first, then join the class

PR: #1273

## What changed
- Adding a student to a roster now holds the seat until the family pays. The family gets the first month's invoice (prorated from today) with a pay link. The student goes on the roster within 5 minutes of payment. Unpaid after 48 hours, the seat is freed, the invoice is voided and the seat is offered to the next waitlist family.
- The roster add has three options. "Send payment link" is the default. "Record payment" is for money taken at the desk: it records the payment and seats the student at once. "Free seat" (owner only) seats the student now and marks them Not billed.
- Confirming a waitlist offer works the same way: the seat is held and the family is sent to pay the first month. A family that already paid that month at online checkout is not charged again.
- A class with no price set refuses "Send payment link" and "Record payment". Set the price first, or add a free seat.
- A month with nothing left to bill (no classes left) seats the student at once. The monthly run bills the next month as usual.
- A trial marked "Came" now gets one email the next morning inviting the family to register and pay the first month. It is skipped when the family already registered or the child is already on that class. It respects the academy's trial nudges switch and the family's email preferences.
- The class roster lists seats waiting on payment (child, first-month amount, when the link expires) with a Cancel link button. Cancelling closes the family's Stripe page even if it is open, voids the invoice and frees the seat. If the family has already paid or is mid-payment, the cancel is refused with that reason and the seat stays. Pay balance now also marks every invoice it collects, so an expiry or autopay never acts on an invoice the parent is paying.

- Safety rules: a hold whose payment is still settling (bank debit) is never expired; the invoice is voided before the seat is freed, so a payment that just landed stops the expiry. A child seated another way while a link was out is never given a second row: the hold closes and the payment is logged for a refund. A hold that spans billing day bills the new month at activation. "Record payment" checks the amount staff took against the first month and frees the seat if the record fails.
- A held seat never reclaims another family's held seat (no SeatBroker for unpaid holds).
- A hold is never expired while the family has the Stripe payment page open, and a settling bank debit is never hidden by a failed pay-link attempt. A checkout payment counts only for the child whose registration paid it, never a sibling in the same class. A free seat or a plain add is refused while a payment link is out for that child.

## Defaults to confirm
- Seat hold window: 48 hours (`PAYMENT_HOLD_WINDOW`).
- Coach roster add stays blocked; coaches cannot add students.
- No class suspension for non-payment yet. A partly paid hold is never expired automatically; staff see it in the held list.
- Copy-class roster copies still seat students directly. The monthly run bills them.

## Deploy notes
- Migration 0251 creates the `pending_seats` collection and its indexes.
- New scheduler job `process_pending_seats`, every 5 minutes.

## Risk / rollback
- A held seat counts against capacity, like a waitlist offer. A class full of unpaid holds shows as full until they expire.
- Watch the `enrollment.pending_seat_paid_but_already_enrolled` log: each one is a paid first month to refund.
- Rollback is a plain revert. Open holds then stay in `pending_seats` with their seats counted; cancel them first, or release seats by hand.
