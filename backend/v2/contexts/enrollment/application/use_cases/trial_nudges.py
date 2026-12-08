"""Trial nudges (AI strategy Phase 1, item 3): templated, no model.

Two daily, academy-local jobs over ``trial_requests``, each sending one
email per trial at most once (``send_once`` over the ``trial_nudge_sends``
claim, the win-back pattern):

* ``SendTrialReminders`` (``send_trial_reminders``, 16:00 local): an
  ``approved`` trial whose assigned date is tomorrow on the academy's clock
  gets a reminder the afternoon before. The claim is per assigned date, so a
  trial re-approved onto a new date after a cancellation is reminded again
  for that date. A cancelled date is skipped. Known limit of a once-a-day
  job: a trial approved for tomorrow after the 16:00 tick gets no reminder.
* ``SendTrialNoShowFollowUps`` (``send_trial_no_show_follow_ups``, 10:00
  local): a trial marked "Didn't come" gets one re-engagement email a few
  days later, unless the family has since booked another trial or
  registered (``linked_application_id``). The same job sends a trial marked
  "Came" one invitation to register and pay (pay-first, 2026-12-08), the
  morning after, unless the family registered or the child is already on
  that class's roster. A trial is one free class: without this nothing
  told a family who came that the next class needs a registration.

Both respect the academy's ``notifications.trial_nudges_enabled`` switch,
read with a default of on like win-back. The parent is a user, so the mail
goes through the ordinary gated user send path.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from functools import partial
from typing import Protocol

from backend.v2.contexts.enrollment.domain.models import SessionOccurrence
from backend.v2.contexts.enrollment.domain.self_service import TrialRequest
from backend.v2.shared.comms.claimed_send import (
    SendClaimRepository,
    SendResult,
    send_once,
    sent_count,
)
from backend.v2.shared.time import ensure_utc

#: A "Didn't come" is followed up after this long...
NO_SHOW_FOLLOW_UP_AFTER = timedelta(days=3)
#: ...and never for an outcome older than this (a job that was off for weeks
#: must not mail every no-show in history when it comes back).
NO_SHOW_LOOKBACK = timedelta(days=30)

#: A "Came" is followed up once this long has passed (the next morning's run).
ATTENDED_FOLLOW_UP_AFTER = timedelta(hours=12)
#: ...and only for a "Came" this recent, so the first run after deploy does
#: not mail every family who ever came to a trial.
ATTENDED_LOOKBACK = timedelta(days=7)

TRIAL_REMINDER_KEY = "trial_reminder"
TRIAL_NO_SHOW_KEY = "trial_no_show"
TRIAL_ATTENDED_KEY = "trial_attended"


def reminder_nudge_key(occurrence_id: str) -> str:
    return f"{TRIAL_REMINDER_KEY}:{occurrence_id}"


class TrialSource(Protocol):
    async def list_by_status(self, status: str | None) -> list[TrialRequest]: ...

    async def list_for_parent(self, parent_user_id: str) -> list[TrialRequest]: ...


class TrialOccurrenceLookup(Protocol):
    async def get_many(self, occurrence_ids: list[str]) -> list[SessionOccurrence]: ...


class TrialNudgeSwitch(Protocol):
    async def is_enabled(self, academy_id: str) -> bool: ...


class TrialNudgeNotifier(Protocol):
    async def trial_reminder(self, *, trial: TrialRequest, local_start: datetime) -> SendResult: ...

    async def trial_no_show(self, *, trial: TrialRequest) -> SendResult: ...

    async def trial_attended(self, *, trial: TrialRequest) -> SendResult: ...


class TrialRosterCheck(Protocol):
    async def is_on_roster(self, session_id: str, student_id: str) -> bool: ...


class SendTrialReminders:
    def __init__(
        self,
        *,
        trials: TrialSource,
        occurrences: TrialOccurrenceLookup,
        send_repo: SendClaimRepository,
        notifier: TrialNudgeNotifier,
        switch: TrialNudgeSwitch,
    ) -> None:
        self._trials = trials
        self._occurrences = occurrences
        self._send_repo = send_repo
        self._notifier = notifier
        self._switch = switch

    async def execute(self, *, academy_id: str, local_now: datetime) -> int:
        """Run for ONE academy inside its tenant scope. ``local_now`` is on
        the academy's clock (``run_local_daily_job``), so "tomorrow" is the
        academy's tomorrow."""
        if not await self._switch.is_enabled(academy_id):
            return 0
        tomorrow = local_now.date() + timedelta(days=1)
        # Website guests (no account) are not reminded here: this path mails
        # the parent user. shortcut: guest reminders belong to L9 PR B.
        trials = [
            t
            for t in await self._trials.list_by_status("approved")
            if t.assigned_occurrence_id and t.parent_user_id
        ]
        occurrences = {
            o.occurrence_id: o
            for o in await self._occurrences.get_many(
                sorted({str(t.assigned_occurrence_id) for t in trials})
            )
        }
        results: list[SendResult | None] = []
        for trial in trials:
            occurrence = occurrences.get(str(trial.assigned_occurrence_id))
            if occurrence is None or occurrence.status == "cancelled":
                continue
            local_start = ensure_utc(occurrence.start_at).astimezone(local_now.tzinfo)
            if local_start.date() != tomorrow:
                continue
            results.append(
                await send_once(
                    self._send_repo,
                    academy_id=academy_id,
                    subject_id=trial.request_id,
                    nudge_key=reminder_nudge_key(occurrence.occurrence_id),
                    send=partial(
                        self._notifier.trial_reminder, trial=trial, local_start=local_start
                    ),
                )
            )
        return sent_count(results)


class SendTrialNoShowFollowUps:
    def __init__(
        self,
        *,
        trials: TrialSource,
        send_repo: SendClaimRepository,
        notifier: TrialNudgeNotifier,
        switch: TrialNudgeSwitch,
        roster: TrialRosterCheck | None = None,
    ) -> None:
        self._trials = trials
        self._send_repo = send_repo
        self._notifier = notifier
        self._switch = switch
        self._roster = roster

    async def execute(self, *, academy_id: str, local_now: datetime) -> int:
        if not await self._switch.is_enabled(academy_id):
            return 0
        results: list[SendResult | None] = []
        completed = await self._trials.list_by_status("completed")
        for trial in completed:
            if await self._should_invite_to_register(trial, local_now=local_now):
                results.append(
                    await send_once(
                        self._send_repo,
                        academy_id=academy_id,
                        subject_id=trial.request_id,
                        nudge_key=TRIAL_ATTENDED_KEY,
                        send=partial(self._notifier.trial_attended, trial=trial),
                    )
                )
        for trial in completed:
            if (
                trial.outcome != "no_show"
                or trial.linked_application_id
                or trial.outcome_at is None
                or trial.parent_user_id is None  # website guest: L9 PR B
            ):
                continue
            marked_at = ensure_utc(trial.outcome_at)
            if not (
                local_now - NO_SHOW_LOOKBACK <= marked_at <= local_now - NO_SHOW_FOLLOW_UP_AFTER
            ):
                continue
            if await self._family_moved_on(trial):
                continue
            results.append(
                await send_once(
                    self._send_repo,
                    academy_id=academy_id,
                    subject_id=trial.request_id,
                    nudge_key=TRIAL_NO_SHOW_KEY,
                    send=partial(self._notifier.trial_no_show, trial=trial),
                )
            )
        return sent_count(results)

    async def _should_invite_to_register(self, trial: TrialRequest, *, local_now: datetime) -> bool:
        if (
            trial.outcome != "came"
            or trial.linked_application_id
            or trial.outcome_at is None
            or trial.parent_user_id is None  # website guest: no account to pay from
        ):
            return False
        marked_at = ensure_utc(trial.outcome_at)
        if not (local_now - ATTENDED_LOOKBACK <= marked_at <= local_now - ATTENDED_FOLLOW_UP_AFTER):
            return False
        if trial.student_id and self._roster is not None:
            return not await self._roster.is_on_roster(trial.requested_session_id, trial.student_id)
        return True

    async def _family_moved_on(self, trial: TrialRequest) -> bool:
        """A later trial request by the same parent that was not denied: the
        family already rebooked (or came, or registered), so no nudge."""
        created = ensure_utc(trial.created_at)
        assert trial.parent_user_id is not None  # guests are filtered out above
        return any(
            other.request_id != trial.request_id
            and other.status != "denied"
            and ensure_utc(other.created_at) > created
            for other in await self._trials.list_for_parent(trial.parent_user_id)
        )
