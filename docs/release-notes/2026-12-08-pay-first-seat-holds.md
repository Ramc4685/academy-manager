# Pay first, then join the class

PR: TBD

## What changed
- Adding a student to a roster now holds the seat until the family pays. The family gets the first month's invoice (prorated from today) with a pay link. The student goes on the roster within 5 minutes of payment. Unpaid after 48 hours, the seat is freed, the invoice is voided and the seat is offered to the next waitlist family.
- The roster add has three options. "Send payment link" is the default. "Record payment" is for money taken at the desk: it records the payment and seats the student at once. "Free seat" (owner only) seats the student now and marks them Not billed.
- Confirming a waitlist offer works the same way: the seat is held and the family is sent to pay the first month. A family that already paid that month at online checkout is not charged again.
- A class with no price set refuses "Send payment link" and "Record payment". Set the price first, or add a free seat.
- A month with nothing left to bill (no classes left) seats the student at once. The monthly run bills the next month as usual.
- A trial marked "Came" now gets one email the next morning inviting the family to register and pay the first month. It is skipped when the family already registered or the child is already on that class. It respects the academy's trial nudges switch and the family's email preferences.
- Admins can list a class's held seats and cancel a payment link (`GET /admin/sessions/{id}/pending-seats`, `POST /admin/pending-seats/{id}/cancel`).

## Defaults to confirm
- Seat hold window: 48 hours (`PAYMENT_HOLD_WINDOW`).
- Coach roster add stays blocked; coaches cannot add students.
- No class suspension for non-payment yet. A partly paid hold is never expired automatically; staff see it in the held list.
- Copy-class roster copies still seat students directly. The monthly run bills them.

## Deploy notes
- Migration 0250 creates the `pending_seats` collection and its indexes.
- New scheduler job `process_pending_seats`, every 5 minutes.

## Risk / rollback
- A held seat counts against capacity, like a waitlist offer. A class full of unpaid holds shows as full until they expire.
- A family paying after the hold expired pays a voided invoice's pay link only if Stripe lets them; the void closes it. Watch for paid-but-unseated reports.
- Rollback is a plain revert. Open holds then stay in `pending_seats` with their seats counted; cancel them first, or release seats by hand.
