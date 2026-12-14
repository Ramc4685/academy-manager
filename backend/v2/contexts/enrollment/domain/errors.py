"""Enrollment domain errors."""

from __future__ import annotations

from backend.v2.shared.http.errors import DomainError


class SessionNotFound(DomainError):
    code = "Enrollment.SessionNotFound"
    status_code = 404


class SessionCancelled(DomainError):
    code = "Enrollment.SessionCancelled"
    status_code = 409


class PayoutPeriodFrozen(DomainError):
    """The coach's payout period covering this date is approved or paid (#787).

    Cancelling the date clears ``is_payable``, which is a payroll input the
    frozen snapshot will never re-read — the coach stays paid for a class
    the academy now says did not happen, with nothing flagging the
    mismatch. The owner reopens the payout period first.
    """

    code = "Enrollment.PayoutPeriodFrozen"
    status_code = 409


class DuplicateSessionSeries(DomainError):
    code = "Enrollment.DuplicateSessionSeries"
    status_code = 409


class CopyRosterRefused(DomainError):
    """A roster copy would enroll the same students twice at the same time.

    Copying students into a class that meets when the source meets (or into a
    one-off class) double-books them and bills them twice for one slot.
    """

    code = "Enrollment.CopyRosterRefused"
    status_code = 409


class AcademyTimezoneUnset(DomainError):
    """No timezone could be resolved for the tenant, so we refuse to guess.

    Session instants are computed from a wall-clock start_time plus a zone, and
    occurrence synthesis, monthly invoices and payroll all re-derive from the
    persisted zone. A wrong guess silently corrupts all three, so writes fail
    closed rather than defaulting.
    """

    code = "Enrollment.AcademyTimezoneUnset"
    status_code = 422


class SessionNotAssigned(DomainError):
    """The session exists but is not assigned to the requesting coach for the requested date."""

    code = "Enrollment.SessionNotAssigned"
    status_code = 403


class StudentNotEnrolled(DomainError):
    code = "Enrollment.StudentNotEnrolled"
    status_code = 409


class StudentNotFound(DomainError):
    code = "Enrollment.StudentNotFound"
    status_code = 404


class StudentParentNotFound(DomainError):
    code = "Enrollment.StudentParentNotFound"
    status_code = 404


class StudentParentInactive(DomainError):
    code = "Enrollment.StudentParentInactive"
    status_code = 409


class StudentParentInvalidRole(DomainError):
    code = "Enrollment.StudentParentInvalidRole"
    status_code = 409


class StudentParentChangeBlocked(DomainError):
    """The child's live money cannot follow them to the new parent (#785).

    Raised before anything is written, so a refusal never leaves the family
    half-moved. The two blockers are the cases where rewriting ``parent_id`` in
    Mongo would silently diverge from money already in flight under the old
    parent's Stripe customer: an open invoice with a Stripe twin, and an
    enrollment still on active autopay (the saved card belongs to the old
    parent and must never be re-pointed at someone else). The admin settles or
    stops those first; the message names the blocking ids.
    """

    code = "Enrollment.StudentParentChangeBlocked"
    status_code = 409


class CapacityExceeded(DomainError):
    code = "Enrollment.CapacityExceeded"
    status_code = 409


class SessionNotEnrollable(DomainError):
    """The session exists but its status does not accept new enrollments.

    Distinct from `CapacityExceeded` on purpose: a cancelled or completed
    session also fails the atomic `try_reserve_seat` predicate, and reporting
    that as "session full" sent admins hunting for a capacity problem that
    was not there (issue #610).
    """

    code = "Enrollment.SessionNotEnrollable"
    status_code = 409


class SeatCounterDrift(DomainError):
    """`reserved_seats` says full while the roster is under capacity.

    Reported, never auto-reconciled. `reserved_seats` is a shared counter that
    every enrollment path increments *before* writing its row, so being ahead
    of the active-enrollment count is a legitimate transient state during an
    in-flight parent checkout. A repair write here would clobber a live
    reservation and oversell the session; reconciliation is an explicit ops
    action.
    """

    code = "Enrollment.SeatCounterDrift"
    status_code = 409


class StudentAlreadyOnRoster(DomainError):
    """This student already holds an active or paused enrollment here.

    There is no unique (session, student) index — prod already carries
    duplicate active rows — so this is enforced by an application pre-check
    plus a `DuplicateKeyError` backstop, not by the database.
    """

    code = "Enrollment.StudentAlreadyOnRoster"
    status_code = 409


class EnrollmentAlreadyConfirmed(DomainError):
    code = "Enrollment.AlreadyConfirmed"
    status_code = 409


class EnrollmentNotFound(DomainError):
    code = "Enrollment.NotFound"
    status_code = 404


class EnrollmentNotWithdrawable(DomainError):
    """Withdrawal needs an ``active`` or ``paused`` row (issue #670).

    A row that is already withdrawn or cancelled has had its seat released,
    its future invoices voided and its credit decision recorded; running the
    withdraw again would decrement the seat counter under the real roster
    and could stack a second credit decision on the first. Reported as a
    conflict, never silently ignored, so a second tab or a stale roster
    learns the row already moved on.
    """

    code = "Enrollment.NotWithdrawable"
    status_code = 409


class EnrollmentMovedConcurrently(DomainError):
    """The row left its class between the read and the move (another request moved it)."""

    code = "Enrollment.MovedConcurrently"
    status_code = 409


class EnrollmentNotTransferable(DomainError):
    """Only an active or paused enrollment can be moved to another session.

    A cancelled or withdrawn row holds no seat and is not attending: moving it
    would consume a seat on the target session, release the old seat a second
    time, and (since issue #669) bill the family a proration for classes they
    will not attend.
    """

    code = "Enrollment.NotTransferable"
    status_code = 409


class WaitlistEmpty(DomainError):
    code = "Enrollment.WaitlistEmpty"
    status_code = 404


class OccurrenceNotFound(DomainError):
    code = "Enrollment.OccurrenceNotFound"
    status_code = 404


class OccurrenceAlreadyCancelled(DomainError):
    """This dated class was already called off (issue #671)."""

    code = "Enrollment.OccurrenceAlreadyCancelled"
    status_code = 409


class OccurrenceNotCancellable(DomainError):
    """The class has already started, finished, or its session is cancelled.

    A past class is history: attendance, payroll and billing all already
    treat it as having happened, so it can only be corrected by hand.
    """

    code = "Enrollment.OccurrenceNotCancellable"
    status_code = 409


class ClosureRangeInvalid(DomainError):
    """An academy closure range that is backwards, in the past or too far out."""

    code = "Enrollment.ClosureRangeInvalid"
    status_code = 422


class WaitlistOfferNotFound(DomainError):
    """No offer with that id belongs to this family (issue #828).

    Deliberately the same answer for "no such entry" and "somebody else's
    entry": a confirm link is a guessable id, and a 403 on a stranger's offer
    would confirm that the entry exists.
    """

    code = "Enrollment.WaitlistOfferNotFound"
    status_code = 404


class WaitlistOfferExpired(DomainError):
    """The three-day confirmation window closed; the seat went to the next
    family on the list (issue #828)."""

    code = "Enrollment.WaitlistOfferExpired"
    status_code = 409


class WaitlistOfferNotOpen(DomainError):
    """The entry is not an open offer — still waiting, skipped or removed."""

    code = "Enrollment.WaitlistOfferNotOpen"
    status_code = 409


class WaitlistOfferSeatUnavailable(DomainError):
    """A seatless offer (X2) could not get its seat at confirm time: the held
    family came back, or the policy changed. The family goes back to the head
    of the waitlist rather than losing their place."""

    code = "Enrollment.WaitlistOfferSeatUnavailable"
    status_code = 409


class ProgramNotFound(DomainError):
    """No program with that id in the caller's academy (Lane B1).

    Same answer for "no such program" and "another academy's program", so a
    guessed id never confirms that a row exists elsewhere.
    """

    code = "Enrollment.ProgramNotFound"
    status_code = 404


class InvalidProgram(DomainError):
    """Program input failed server-side validation (blank name, over a size
    cap, an age band whose minimum is above its maximum)."""

    code = "Enrollment.InvalidProgram"
    status_code = 422


class InvalidClassPublicFields(DomainError):
    """Per-class public-page fields failed validation (unknown price period
    or coach display option, over a size cap, a bad age band)."""

    code = "Enrollment.InvalidClassPublicFields"
    status_code = 422


class OccurrenceNotPast(DomainError):
    """A date that has not happened yet is called off, not credited as missed (#1207)."""

    code = "Enrollment.OccurrenceNotPast"
    status_code = 409


class MissedClassScheduleChanged(DomainError):
    """Billing never laid out this date, so it cannot price the credits (#1207)."""

    code = "Enrollment.MissedClassScheduleChanged"
    status_code = 409


class MissedClassHadAttendance(DomainError):
    """Students were marked present, so the class ran and cannot be credited (#1207)."""

    code = "Enrollment.MissedClassHadAttendance"
    status_code = 409


class PayFirstUnavailable(DomainError):
    """A pay-first roster add cannot price the class (2026-12-08).

    A class with no fee set (``amount_cents`` None) would price the first
    month at $0 and seat the child free, which is the leak pay-first closes.
    Staff set the class price, or add the child as free on purpose.
    """

    code = "Enrollment.PayFirstUnavailable"
    status_code = 409


class StudentPaymentPending(DomainError):
    """The student already has an unpaid seat hold on this class."""

    code = "Enrollment.StudentPaymentPending"
    status_code = 409
