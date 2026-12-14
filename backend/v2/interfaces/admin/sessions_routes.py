"""Admin sessions + roster routes."""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from backend.v2.composition.coach_schedule_notices import occurrence_staff, session_staff
from backend.v2.composition.dropoff_checkins import DropoffCheckinComposition
from backend.v2.composition.session_announcements import (
    AnnouncementNotFound,
    SessionAnnouncementService,
    SessionNotFound,
)
from backend.v2.contexts.billing.application.use_cases.enrollment_not_billed import (
    SetEnrollmentBillingCommand,
)
from backend.v2.contexts.coaching.application.use_cases.correct_attendance import (
    CorrectAttendanceCommand,
)
from backend.v2.contexts.coaching.application.use_cases.mark_coach_attendance import (
    MarkCoachAttendanceCommand,
)
from backend.v2.contexts.coaching.application.use_cases.void_attendance import (
    VoidAttendanceCommand,
)
from backend.v2.contexts.enrollment.application.use_cases.admin_period_end_drop import (
    ScheduleAdminDropAtPeriodEndCommand,
)
from backend.v2.contexts.enrollment.application.use_cases.admin_writes import (
    AcademyTimezoneUnset,
    BulkTransferEnrollmentsCommand,
    CancelEnrollmentCommand,
    CancelSessionCommand,
    CreateSessionCommand,
    DuplicateSessionSeries,
    EditRosterAddCommand,
    EditSessionCommand,
    OverrideEnrollmentFeeCommand,
    PauseEnrollmentCommand,
    TransferEnrollmentCommand,
    WithdrawEnrollmentCommand,
)
from backend.v2.contexts.enrollment.application.use_cases.cancel_session_occurrence import (
    CancelSessionOccurrenceCommand,
)
from backend.v2.contexts.enrollment.application.use_cases.close_academy_dates import (
    CloseAcademyDatesCommand,
)
from backend.v2.contexts.enrollment.application.use_cases.copy_session import (
    CopyRosterRefused,
    CopySessionCommand,
)
from backend.v2.interfaces.admin.academy_clock import academy_zone
from backend.v2.interfaces.admin.deps import AdminUseCases, get_admin_use_cases
from backend.v2.interfaces.admin.dropoff_routes import admin_dropoff_view
from backend.v2.interfaces.admin.owner_gate import (
    ensure_owner_for_enrollment_delete,
    ensure_owner_for_price_change,
    ensure_owner_for_withdrawal_credit,
)
from backend.v2.interfaces.admin.views import (
    AddSessionReplacementRequest,
    AdminCoachAttendanceView,
    AdminEnrollmentList,
    AdminEnrollmentView,
    AdminSessionList,
    AdminSessionOccurrenceList,
    AdminSessionOccurrenceView,
    AdminSessionView,
    AdminStudentAttendanceList,
    AdminStudentAttendanceView,
    BulkTransferEnrollmentsRequest,
    BulkTransferEnrollmentsResponse,
    BulkTransferRowView,
    CancelSessionOccurrenceRequest,
    CancelSessionOccurrenceResponse,
    CloseAcademyDatesRequest,
    CloseAcademyDatesResponse,
    ClosureDateView,
    CopiedRosterRowView,
    CopySessionRequest,
    CopySessionResponse,
    CorrectStudentAttendanceRequest,
    CreateSessionRequest,
    CreditMissedClassRequest,
    CreditMissedClassResponse,
    EditRosterAddRequest,
    EditSessionRequest,
    EnrollmentEventDto,
    EnrollmentEventsResponse,
    MissedClassFamilyView,
    OverrideEnrollmentFeeRequest,
    PauseEnrollmentRequest,
    PendingSeatList,
    PendingSeatView,
    RemoveEnrollmentRequest,
    SessionAnnouncementList,
    SessionAnnouncementPostRequest,
    SessionAnnouncementPostResponse,
    SessionAnnouncementView,
    SetSessionAssistantsRequest,
    TransferEnrollmentRequest,
    UpdateOccurrenceCoachAttendanceRequest,
    UpdateOccurrenceReplacementRequest,
    UpdateSessionOccurrenceCoachRequest,
    VoidStudentAttendanceRequest,
    WelcomeEmailPreviewView,
    WithdrawEnrollmentRequest,
)
from backend.v2.interfaces.dropoff_views import optional_dropoff_checkins
from backend.v2.shared.auth.claims import AuthClaims
from backend.v2.shared.http import require_owner, require_persona
from backend.v2.shared.http.errors import DomainError
from backend.v2.shared.tenancy.context import current_academy_id

log = logging.getLogger(__name__)

router = APIRouter(tags=["admin.sessions"])


def _schedule_notices(request: Request) -> Any:
    """S44: the coach schedule-notice emitter (``app.state``); None in bare test apps."""
    return getattr(request.app.state, "coach_schedule_notices", None)


async def _occurrence_staff_before(notices: Any, occurrence_id: str) -> dict[str, str]:
    if not notices:
        return {}
    return dict(occurrence_staff(await notices.occurrence_snapshot(occurrence_id)))


def _start_of_day_utc(value: date) -> datetime:
    return datetime.combine(value, time.min, tzinfo=UTC)


def _event_field(event: object, field_name: str, default: object = None) -> object:
    if isinstance(event, dict):
        return event.get(field_name, default)
    return getattr(event, field_name, default)


async def _coach_has_percent_rate(use_cases: AdminUseCases, coach_id: str) -> bool:
    if use_cases.list_coach_pay_rates is None:
        return False
    rates = await use_cases.list_coach_pay_rates.execute(coach_id=coach_id)
    return any(
        getattr(rate, "billing_unit", None) == "percent_of_revenue"
        and getattr(rate, "status", "active") == "active"
        for rate in rates
    )


async def _reject_percent_pay_missing_price(
    *,
    use_cases: AdminUseCases,
    coach_id: str,
    amount_cents: int | None,
) -> None:
    if amount_cents is not None:
        return
    if await _coach_has_percent_rate(use_cases, coach_id):
        raise HTTPException(
            status_code=400,
            detail=(
                "This coach is paid a share of the class fee, so the class needs a "
                "monthly fee first. Set a fee ($0 for a free class), choose a coach "
                "paid another way, or ask the owner to set the price."
            ),
        )


@router.get("/sessions", response_model=AdminSessionList, summary="List sessions for a date range")
async def list_sessions(
    on_date: str = Query(default=None, alias="date"),
    window: str | None = Query(
        default=None,
        description=(
            "'upcoming': classes with a date from the academy's today through the next 30 "
            "days. 'all': every class (active, upcoming, ended) with its phase. 'open': the "
            "same without ended classes. Overrides 'date' when both are passed."
        ),
    ),
    coach_id: str | None = Query(default=None, description="Filter sessions by coach ID"),
    _claims: AuthClaims = Depends(require_persona("admin")),
    use_cases: AdminUseCases = Depends(get_admin_use_cases),
) -> AdminSessionList:
    parsed = date.fromisoformat(on_date) if on_date else None
    sessions = await use_cases.list_admin_sessions(parsed, window=window, coach_id=coach_id)  # type: ignore[operator]
    rows = [s if isinstance(s, dict) else s.model_dump(exclude={"academy_id"}) for s in sessions]
    return AdminSessionList(sessions=[AdminSessionView(**s) for s in rows])


def _row_field(row: object, field_name: str) -> object:
    return row.get(field_name) if isinstance(row, dict) else getattr(row, field_name, None)


@router.post("/sessions", response_model=AdminSessionView, summary="Create a session")
async def create_session(
    body: CreateSessionRequest,
    claims: AuthClaims = Depends(require_persona("admin")),
    use_cases: AdminUseCases = Depends(get_admin_use_cases),
) -> AdminSessionView:
    # Money is owner-only (Settings overhaul Phase 1 PR 5). An admin may still
    # create a class, but only unpriced: no fee is the default an owner gets
    # too (there is no academy-wide default fee), and the owner sets the
    # price afterwards. Any fee, including an explicit 0 (free), is a price.
    if body.amount_cents is not None:
        ensure_owner_for_price_change(claims)
    await _reject_percent_pay_missing_price(
        use_cases=use_cases,
        coach_id=body.coach_id,
        amount_cents=body.amount_cents,
    )
    try:
        session = await use_cases.create_session.execute(
            CreateSessionCommand(**body.model_dump(), actor_id=claims.user_id)
        )
    except DuplicateSessionSeries as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except AcademyTimezoneUnset as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if use_cases.maintain_session_occurrences is not None:
        await use_cases.maintain_session_occurrences(session)
    return AdminSessionView(**session.model_dump(exclude={"academy_id"}))


@router.post(
    "/sessions/{session_id}/copy", response_model=CopySessionResponse, summary="Copy a class"
)
async def copy_session(
    session_id: str,
    body: CopySessionRequest,
    claims: AuthClaims = Depends(require_persona("admin")),
    use_cases: AdminUseCases = Depends(get_admin_use_cases),
) -> CopySessionResponse:
    """A0-8: new class from this one; optionally its active students too."""
    if use_cases.copy_session is None:
        raise HTTPException(status_code=503, detail="Copy class is not available.")
    # Money is owner-only, as on Create: an admin's copy is unpriced.
    include_price = "owner" in claims.roles
    if use_cases.get_admin_session is not None:
        source = await use_cases.get_admin_session(session_id)  # type: ignore[operator]
        if source is not None:
            amount = _row_field(source, "amount_cents") if include_price else None
            await _reject_percent_pay_missing_price(
                use_cases=use_cases,
                coach_id=str(_row_field(source, "coach_id") or ""),
                amount_cents=amount,  # type: ignore[arg-type]
            )
    try:
        result = await use_cases.copy_session.execute(
            CopySessionCommand(
                source_session_id=session_id,
                title=body.title,
                days_of_week=body.days_of_week,
                start_time=body.start_time,
                end_time=body.end_time,
                include_price=include_price,
                copy_roster=body.copy_roster,
                actor_id=claims.user_id,
            )
        )
    # DuplicateSessionSeries goes to the shared DomainError handler (409) so its
    # session_id detail reaches the dialog's "Open the existing class" link.
    except AcademyTimezoneUnset as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except CopyRosterRefused as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if use_cases.maintain_session_occurrences is not None:
        await use_cases.maintain_session_occurrences(result.session)
    return CopySessionResponse(
        session=AdminSessionView(**result.session.model_dump(exclude={"academy_id"})),
        price_copied=include_price,
        roster=[CopiedRosterRowView(**row.model_dump()) for row in result.roster],
    )


@router.patch("/sessions/{session_id}", response_model=AdminSessionView, summary="Edit session")
async def edit_session(
    session_id: str,
    body: EditSessionRequest,
    request: Request,
    claims: AuthClaims = Depends(require_persona("admin")),
    use_cases: AdminUseCases = Depends(get_admin_use_cases),
) -> AdminSessionView:
    notices = _schedule_notices(request)
    before = await notices.session_snapshot(session_id) if notices else None
    field_set = body.model_fields_set
    amount_sent = "amount_cents" in field_set
    current = None
    if amount_sent and use_cases.get_admin_session is not None:
        current = await use_cases.get_admin_session(session_id)  # type: ignore[operator]
    previous_amount = _row_field(current, "amount_cents") if current is not None else None
    # Money is owner-only (Settings overhaul Phase 1 PR 5): an admin's edit is
    # refused only when it changes the fee, so the full-form resubmit the
    # class editor sends (fee untouched) still saves. A class we cannot read
    # has no known fee to compare against, so a non-owner is refused.
    amount_changes = amount_sent and (current is None or body.amount_cents != previous_amount)
    if amount_changes:
        ensure_owner_for_price_change(claims)
    amount_is_being_cleared = amount_sent and body.amount_cents is None
    if amount_is_being_cleared:
        coach_id = body.coach_id
        if coach_id is None and current is not None:
            coach_id = _row_field(current, "coach_id")  # type: ignore[assignment]
        if coach_id is not None:
            await _reject_percent_pay_missing_price(
                use_cases=use_cases,
                coach_id=coach_id,
                amount_cents=body.amount_cents,
            )
    try:
        session = await use_cases.edit_session.execute(
            EditSessionCommand(
                session_id=session_id,
                actor_id=claims.user_id,
                **body.model_dump(exclude_unset=True),
            )
        )
    except DuplicateSessionSeries as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except AcademyTimezoneUnset as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if amount_changes and current is not None and use_cases.record_money_setting_change:
        await use_cases.record_money_setting_change.execute(
            academy_id=claims.academy_id,
            action="session_fee_changed",
            actor_id=claims.user_id,
            before={"session_id": session_id, "amount_cents": previous_amount},
            after={"session_id": session_id, "amount_cents": body.amount_cents},
            reason=body.reason,
        )
    if use_cases.maintain_session_occurrences is not None:
        await use_cases.maintain_session_occurrences(session)
    if notices:
        await notices.session_changed(before, session, actor_id=claims.user_id)
    return AdminSessionView(**session.model_dump(exclude={"academy_id"}))


@router.get(
    "/sessions/{session_id}/welcome-email-preview",
    response_model=WelcomeEmailPreviewView,
    summary="Render the enrollment welcome email for a class (never sent)",
)
async def preview_welcome_email(
    session_id: str,
    _claims: AuthClaims = Depends(require_persona("admin")),
    use_cases: AdminUseCases = Depends(get_admin_use_cases),
) -> WelcomeEmailPreviewView:
    if use_cases.preview_welcome_email is None:
        raise HTTPException(status_code=503, detail="Welcome email preview is not configured")
    rendered = await use_cases.preview_welcome_email(session_id)  # type: ignore[operator]
    if rendered is None:
        raise HTTPException(status_code=404, detail="Session not found")
    subject, html = rendered
    return WelcomeEmailPreviewView(subject=subject, html=html)


@router.put(
    "/sessions/{session_id}/assistants",
    response_model=AdminSessionView,
    summary="Replace the session's assistant coaches (re-syncs future occurrences)",
)
async def set_session_assistants(
    session_id: str,
    body: SetSessionAssistantsRequest,
    request: Request,
    claims: AuthClaims = Depends(require_persona("admin")),
    use_cases: AdminUseCases = Depends(get_admin_use_cases),
) -> AdminSessionView:
    if use_cases.set_session_assistants is None:
        raise HTTPException(status_code=503, detail="Session assistants are not configured")
    notices = _schedule_notices(request)
    before = await notices.session_snapshot(session_id) if notices else None
    # Validation (active membership holding coach/assistant_coach) and the
    # 404/422 semantics live in the use case; DomainError reaches the global
    # handler unchanged.
    updated = await use_cases.set_session_assistants.execute(  # type: ignore[attr-defined]
        session_id=session_id,
        assistant_coach_ids=body.assistant_coach_ids,
        actor_id=claims.user_id,
        reason=body.reason,
    )
    if notices:
        await notices.session_changed(before, updated, actor_id=claims.user_id)
    if use_cases.get_admin_session is None:
        raise HTTPException(status_code=503, detail="Session detail is not configured")
    row = await use_cases.get_admin_session(session_id)  # type: ignore[operator]
    if row is None:
        raise HTTPException(status_code=404, detail="Session not found")
    return AdminSessionView(**row)


@router.get("/sessions/{session_id}", response_model=AdminSessionView, summary="Get session")
async def get_session(
    session_id: str,
    _claims: AuthClaims = Depends(require_persona("admin")),
    use_cases: AdminUseCases = Depends(get_admin_use_cases),
) -> AdminSessionView:
    if use_cases.get_admin_session is None:
        raise HTTPException(status_code=503, detail="Session detail is not configured")
    row = await use_cases.get_admin_session(session_id)  # type: ignore[operator]
    if row is None:
        raise HTTPException(status_code=404, detail="Session not found")
    return AdminSessionView(**row)


@router.delete(
    "/sessions/{session_id}",
    status_code=204,
    summary="Cancel session + emit cascades",
    response_model=None,
)
async def cancel_session(
    session_id: str,
    _claims: AuthClaims = Depends(require_persona("admin")),
    use_cases: AdminUseCases = Depends(get_admin_use_cases),
) -> None:
    session = await use_cases.cancel_session.execute(CancelSessionCommand(session_id=session_id))
    # #467: cancel is a soft delete on `sessions`, but downstream readers (coach
    # day view, payout read models) key off the OCCURRENCE status. Run the same
    # occurrence maintenance create/edit run so future, un-acted-on occurrences
    # follow the parent into "cancelled".
    if session is not None and use_cases.maintain_session_occurrences is not None:
        await use_cases.maintain_session_occurrences(session)  # type: ignore[operator]


@router.get(
    "/sessions/{session_id}/occurrences",
    response_model=AdminSessionOccurrenceList,
    summary="List dated occurrences and coach assignment state for a session",
)
async def list_session_occurrences(
    session_id: str,
    _claims: AuthClaims = Depends(require_persona("admin")),
    use_cases: AdminUseCases = Depends(get_admin_use_cases),
) -> AdminSessionOccurrenceList:
    rows = await use_cases.list_session_occurrences(session_id)  # type: ignore[operator]
    return AdminSessionOccurrenceList(
        occurrences=[AdminSessionOccurrenceView(**row) for row in rows]
    )


@router.patch(
    "/session-occurrences/{occurrence_id}/coach",
    response_model=AdminSessionOccurrenceView,
    summary="Override actual or substitute coach for a dated occurrence",
)
async def update_session_occurrence_coach(
    occurrence_id: str,
    body: UpdateSessionOccurrenceCoachRequest,
    request: Request,
    claims: AuthClaims = Depends(require_persona("admin")),
    use_cases: AdminUseCases = Depends(get_admin_use_cases),
) -> AdminSessionOccurrenceView:
    notices = _schedule_notices(request)
    before = await _occurrence_staff_before(notices, occurrence_id)
    row = await use_cases.update_session_occurrence_coach(  # type: ignore[operator]
        occurrence_id=occurrence_id,
        actual_coach_id=body.actual_coach_id,
        substitute_coach_id=body.substitute_coach_id,
        actor_id=claims.user_id,
        reason=body.reason,
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Occurrence not found")
    if notices:
        await notices.occurrence_changed(occurrence_id, before, actor_id=claims.user_id)
    return AdminSessionOccurrenceView(**row)


@router.patch(
    "/sessions/{session_id}/replacement",
    response_model=AdminSessionOccurrenceView,
    summary="Set replacement coach for a selected recurring session date",
)
async def add_session_replacement(
    session_id: str,
    body: AddSessionReplacementRequest,
    request: Request,
    claims: AuthClaims = Depends(require_persona("admin")),
    use_cases: AdminUseCases = Depends(get_admin_use_cases),
) -> AdminSessionOccurrenceView:
    if use_cases.add_session_replacement is None:
        raise HTTPException(status_code=503, detail="Session replacement is not configured")
    notices = _schedule_notices(request)
    # The date may not exist yet; the class's own staff is who would teach it.
    before = dict(session_staff(await notices.session_snapshot(session_id))) if notices else {}
    try:
        row = await use_cases.add_session_replacement(  # type: ignore[operator]
            session_id=session_id,
            occurrence_date=body.date,
            replacement_coach_id=body.replacement_coach_id,
            actor_id=claims.user_id,
            reason=body.reason or "replacement coach update",
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if row is None:
        raise HTTPException(status_code=404, detail="Session not found")
    if notices:
        await notices.occurrence_changed(row["occurrence_id"], before, actor_id=claims.user_id)
    return AdminSessionOccurrenceView(**row)


@router.patch(
    "/session-occurrences/{occurrence_id}/replacement",
    response_model=AdminSessionOccurrenceView,
    summary="Set replacement coach for one dated occurrence",
)
async def update_session_occurrence_replacement(
    occurrence_id: str,
    body: UpdateOccurrenceReplacementRequest,
    request: Request,
    claims: AuthClaims = Depends(require_persona("admin")),
    use_cases: AdminUseCases = Depends(get_admin_use_cases),
) -> AdminSessionOccurrenceView:
    if use_cases.update_session_occurrence_replacement is None:
        raise HTTPException(status_code=503, detail="Occurrence replacement is not configured")
    notices = _schedule_notices(request)
    before = await _occurrence_staff_before(notices, occurrence_id)
    try:
        row = await use_cases.update_session_occurrence_replacement(  # type: ignore[operator]
            occurrence_id=occurrence_id,
            replacement_coach_id=body.replacement_coach_id,
            actor_id=claims.user_id,
            reason=body.reason or "replacement coach update",
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if row is None:
        raise HTTPException(status_code=404, detail="Occurrence not found")
    if notices:
        await notices.occurrence_changed(occurrence_id, before, actor_id=claims.user_id)
    return AdminSessionOccurrenceView(**row)


@router.post(
    "/session-occurrences/{occurrence_id}/cancel",
    response_model=CancelSessionOccurrenceResponse,
    summary="Cancel one dated class, credit the families and stop coach pay (#671)",
)
async def cancel_session_occurrence(
    occurrence_id: str,
    body: CancelSessionOccurrenceRequest,
    request: Request,
    claims: AuthClaims = Depends(require_persona("admin")),
    use_cases: AdminUseCases = Depends(get_admin_use_cases),
) -> CancelSessionOccurrenceResponse:
    if use_cases.cancel_session_occurrence is None:
        raise HTTPException(status_code=503, detail="Class-date cancellation is not configured")
    notices = _schedule_notices(request)
    before = await notices.occurrence_snapshot(occurrence_id) if notices else None
    result = await use_cases.cancel_session_occurrence.execute(
        CancelSessionOccurrenceCommand(
            occurrence_id=occurrence_id,
            reason=body.reason,
            actor_id=claims.user_id,
            notify=body.notify,
        )
    )
    occurrence = result.occurrence
    if notices and occurrence.status == "cancelled":
        await notices.occurrence_cancelled(before, reason=body.reason, actor_id=claims.user_id)
    return CancelSessionOccurrenceResponse(
        occurrence=AdminSessionOccurrenceView(
            occurrence_id=occurrence.occurrence_id,
            session_id=occurrence.template_session_id or occurrence.session_id,
            start_at=occurrence.start_at,
            end_at=occurrence.end_at,
            status=occurrence.status,
            cancellation_reason=occurrence.cancellation_reason,
            cancelled_at=occurrence.cancelled_at,
            scheduled_coach_id=occurrence.scheduled_coach_id,
            actual_coach_id=occurrence.actual_coach_id,
            substitute_coach_id=occurrence.substitute_coach_id,
        ),
        affected_enrollment_ids=list(result.affected_enrollment_ids),
        roster_entries_removed=result.roster_entries_removed,
        makeups_reopened=result.makeups_reopened,
        trials_reopened=result.trials_reopened,
        credits_issued=result.credits_issued,
        credit_total_cents=result.credit_total_cents,
        credit_skips=dict(result.credit_skips),
        billing_result=result.billing_result,
        notified=result.notified,
    )


@router.post(
    "/session-occurrences/{occurrence_id}/credit-missed",
    response_model=CreditMissedClassResponse,
    summary="Credit a missed class: record a past date as no class (#1207)",
)
async def credit_missed_class(
    occurrence_id: str,
    body: CreditMissedClassRequest,
    claims: AuthClaims = Depends(require_persona("admin")),
    use_cases: AdminUseCases = Depends(get_admin_use_cases),
) -> CreditMissedClassResponse:
    """Same path and rule as calling the date off before class: ``dry_run``
    prices every family, the confirm cancels the date and credits them. No
    email goes out; families see the credit on Payments."""
    cancel = use_cases.cancel_session_occurrence
    if cancel is None:
        raise HTTPException(status_code=503, detail="Class-date cancellation is not configured")
    if body.dry_run:
        preview = await cancel.preview_missed(occurrence_id)
        names = await _student_names(use_cases, [f.student_id for f in preview.families])
        return CreditMissedClassResponse(
            occurrence_id=preview.occurrence.occurrence_id,
            start_at=preview.occurrence.start_at,
            dry_run=True,
            families=[
                MissedClassFamilyView(**f.model_dump(), student_name=names.get(f.student_id or ""))
                for f in preview.families
            ],
            credits_issued=sum(1 for f in preview.families if f.amount_cents > 0),
            credit_total_cents=preview.credit_total_cents,
            credit_skips=dict(preview.credit_skips),
            payroll_flag=preview.payroll_flag,
            schedule_changed=preview.schedule_changed,
        )
    result = await cancel.execute(
        CancelSessionOccurrenceCommand(
            occurrence_id=occurrence_id,
            reason=body.reason,
            actor_id=claims.user_id,
            notify=False,
            missed=True,
        )
    )
    return CreditMissedClassResponse(
        occurrence_id=result.occurrence.occurrence_id,
        start_at=result.occurrence.start_at,
        dry_run=False,
        credits_issued=result.credits_issued,
        credit_total_cents=result.credit_total_cents,
        credit_skips=dict(result.credit_skips),
        payroll_flag=result.payroll_flag,
        billing_result=result.billing_result,
        roster_entries_removed=result.roster_entries_removed,
        makeups_reopened=result.makeups_reopened,
        trials_reopened=result.trials_reopened,
    )


async def _student_names(use_cases: AdminUseCases, student_ids: list[str | None]) -> dict[str, str]:
    """Best-effort names for the preview; a missing student shows without one."""
    names: dict[str, str] = {}
    if use_cases.get_admin_student is None:
        return names
    for student_id in {s for s in student_ids if s}:
        try:
            student = await use_cases.get_admin_student.execute(student_id)
        except Exception:  # a name is decoration, never a 500
            continue
        names[student_id] = student.full_name
    return names


@router.post(
    "/closures",
    response_model=CloseAcademyDatesResponse,
    summary="Close the academy for a date range: cancel every class date in it",
)
async def close_academy_dates(
    body: CloseAcademyDatesRequest,
    claims: AuthClaims = Depends(require_persona("admin")),
    use_cases: AdminUseCases = Depends(get_admin_use_cases),
) -> CloseAcademyDatesResponse:
    if use_cases.close_academy_dates is None:
        raise HTTPException(status_code=503, detail="Academy closures are not configured")
    zone_name = await academy_zone(use_cases, claims.academy_id)
    zone = ZoneInfo(zone_name)
    result = await use_cases.close_academy_dates.execute(  # type: ignore[attr-defined]
        CloseAcademyDatesCommand(
            start_at=datetime.combine(body.start_date, time.min, tzinfo=zone),
            end_at=datetime.combine(body.end_date + timedelta(days=1), time.min, tzinfo=zone),
            reason=body.reason,
            actor_id=claims.user_id,
            notify=body.notify,
            dry_run=body.dry_run,
        )
    )
    titles: dict[str, str | None] = {}
    if use_cases.get_admin_session is not None:
        for session_id in {d.session_id for d in result.dates}:
            row = await use_cases.get_admin_session(session_id)  # type: ignore[operator]
            titles[session_id] = str(_row_field(row, "title") or "") or None if row else None
    return CloseAcademyDatesResponse(
        dates=[
            ClosureDateView(**d.model_dump(), session_title=titles.get(d.session_id))
            for d in result.dates
        ],
        cancelled=result.cancelled,
        skipped=result.skipped,
        credits_issued=result.credits_issued,
        families_affected=result.families_affected,
        families_notified=result.families_notified,
        notice_failed=result.notice_failed,
        timezone=zone_name,
    )


@router.patch(
    "/session-occurrences/{occurrence_id}/coach-attendance",
    response_model=AdminCoachAttendanceView,
    summary="Mark coach payroll attendance for a dated occurrence",
)
async def update_occurrence_coach_attendance(
    occurrence_id: str,
    body: UpdateOccurrenceCoachAttendanceRequest,
    claims: AuthClaims = Depends(require_persona("admin")),
    use_cases: AdminUseCases = Depends(get_admin_use_cases),
) -> AdminCoachAttendanceView:
    try:
        row = await use_cases.mark_coach_attendance.execute(  # type: ignore[attr-defined]
            MarkCoachAttendanceCommand(
                occurrence_id=occurrence_id,
                coach_id=body.coach_id,
                status=body.status,
                role=body.role,
                source="admin",
                rate_override_minor=body.rate_override_minor,
                note=body.note,
                override_reason=body.override_reason,
            ),
            actor_id=claims.user_id,
            # Ordinary admins must keep marking attendance, so the owner check
            # is a condition on the frozen-period override (#821), not a gate on
            # the route itself.
            actor_is_owner="owner" in claims.roles,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return AdminCoachAttendanceView(**row.model_dump(exclude={"academy_id"}))


@router.patch(
    "/session-occurrences/{occurrence_id}/attendance/{student_id}",
    response_model=AdminStudentAttendanceView,
    summary="Correct a student's recorded attendance for a dated occurrence (#517)",
)
async def correct_occurrence_student_attendance(
    occurrence_id: str,
    student_id: str,
    body: CorrectStudentAttendanceRequest,
    claims: AuthClaims = Depends(require_persona("admin")),
    use_cases: AdminUseCases = Depends(get_admin_use_cases),
) -> AdminStudentAttendanceView:
    if use_cases.correct_attendance is None:
        raise HTTPException(status_code=503, detail="Attendance correction is not configured")
    result = await use_cases.correct_attendance.execute(  # type: ignore[attr-defined]
        CorrectAttendanceCommand(
            occurrence_id=occurrence_id,
            student_id=student_id,
            status=body.status,
            reason=body.reason,
        ),
        actor_id=claims.user_id,
        actor_role="admin",
    )
    return AdminStudentAttendanceView(**result.model_dump())


@router.get(
    "/session-occurrences/{occurrence_id}/attendance",
    response_model=AdminStudentAttendanceList,
    summary="List the student attendance marks recorded for a dated occurrence (#554)",
)
async def list_occurrence_student_attendance(
    occurrence_id: str,
    _claims: AuthClaims = Depends(require_persona("admin")),
    use_cases: AdminUseCases = Depends(get_admin_use_cases),
    dropoff: DropoffCheckinComposition | None = Depends(optional_dropoff_checkins),
) -> AdminStudentAttendanceList:
    reader = use_cases.list_occurrence_attendance
    if reader is None:
        raise HTTPException(status_code=503, detail="Attendance correction is not configured")
    rows = await reader(occurrence_id)  # type: ignore[operator]
    return AdminStudentAttendanceList(
        dropoff=await admin_dropoff_view(dropoff, occurrence_id) if dropoff else None,
        attendance=[
            AdminStudentAttendanceView(
                attendance_id=row.attendance_id,
                occurrence_id=row.occurrence_id,
                session_id=row.session_id,
                student_id=row.student_id,
                student_name=row.student_name,
                status=row.status,
                previous_status=row.previous_status,
                corrected_by=row.corrected_by,
                corrected_at=row.corrected_at,
                correction_reason=row.correction_reason,
                marked_by=row.marked_by,
                marked_at=row.marked_at,
            )
            for row in rows
        ],
    )


@router.patch(
    "/session-occurrences/{occurrence_id}/attendance/{student_id}/void",
    response_model=AdminStudentAttendanceView,
    summary="Void a student's recorded attendance for a dated occurrence (#554)",
)
async def void_occurrence_student_attendance(
    occurrence_id: str,
    student_id: str,
    body: VoidStudentAttendanceRequest,
    claims: AuthClaims = Depends(require_persona("admin")),
    use_cases: AdminUseCases = Depends(get_admin_use_cases),
) -> AdminStudentAttendanceView:
    """Admin-only, any time, reason required (owner decision 2026-09-12).

    Coaches have no void path: their own mis-tap is a correction inside the
    24h window on the coach BFF.
    """
    if use_cases.void_attendance is None:
        raise HTTPException(status_code=503, detail="Attendance voiding is not configured")
    result = await use_cases.void_attendance.execute(  # type: ignore[attr-defined]
        VoidAttendanceCommand(
            occurrence_id=occurrence_id,
            student_id=student_id,
            reason=body.reason,
        ),
        actor_id=claims.user_id,
    )
    return AdminStudentAttendanceView(**result.model_dump())


@router.get(
    "/sessions/{session_id}/enrollments",
    response_model=AdminEnrollmentList,
    summary="List enrollments for a session",
)
async def list_enrollments(
    session_id: str,
    _claims: AuthClaims = Depends(require_persona("admin")),
    use_cases: AdminUseCases = Depends(get_admin_use_cases),
) -> AdminEnrollmentList:
    rows = await use_cases.list_admin_enrollments_for_session(session_id)  # type: ignore[operator]
    normalized = [
        {
            **r,
            "full_name": r.get("full_name") or r.get("student_name") or "(unknown)",
        }
        for r in rows
    ]
    return AdminEnrollmentList(enrollments=[AdminEnrollmentView(**r) for r in normalized])


@router.post(
    "/enrollments",
    response_model=AdminEnrollmentView,
    summary="Manually add a student to a session (comp/scholarship path)",
)
async def add_to_roster(
    body: EditRosterAddRequest,
    request: Request,
    claims: AuthClaims = Depends(require_persona("admin")),
    use_cases: AdminUseCases = Depends(get_admin_use_cases),
) -> AdminEnrollmentView:
    if body.billing_mode == "free" and "owner" not in claims.roles:
        # Same tier as "Not billed" on an existing row (owner only).
        raise HTTPException(
            status_code=403,
            detail="Only the academy owner can add a student as a free seat.",
        )
    command = EditRosterAddCommand(
        session_id=body.session_id,
        student_id=body.student_id,
        parent_id=body.parent_id,
        full_name=body.full_name,
        start_level_id=body.start_level_id,
        actor_id=claims.user_id,
        billing_mode="direct" if body.billing_mode == "free" else body.billing_mode,
    )
    try:
        if body.billing_mode == "free":
            enrollment = await use_cases.edit_roster_add.execute(command)
        else:
            return await _add_pay_first(request, use_cases, body, command, claims)
    except DomainError:
        # 404/409 semantics and the machine-readable `error.code` the frontend
        # reads belong to the single global handler; never convert them here.
        raise
    except Exception as exc:
        # #610: an uncaught exception here rendered Starlette's plain-text
        # "Internal Server Error" body, which the API client surfaces verbatim
        # as the banner text — no code, no context, nothing to quote to
        # support. The use case has already released the reserved seat.
        try:
            academy_id: str | None = current_academy_id()
        except Exception:  # pragma: no cover - defensive
            academy_id = None
        log.exception(
            "admin.roster_add_failed",
            extra={
                "academy_id": academy_id,
                "session_id": body.session_id,
                "student_id": body.student_id,
                "actor_id": claims.user_id,
            },
        )
        raise HTTPException(
            status_code=500,
            detail=(
                "Could not add this student to the roster. The seat was "
                "released; please retry, and if it keeps failing quote "
                f"session {body.session_id} / student {body.student_id} "
                "to support."
            ),
        ) from exc
    not_billed = await _mark_free_seat(request, claims, enrollment.enrollment_id, body)
    return AdminEnrollmentView(
        enrollment_id=enrollment.enrollment_id,
        session_id=enrollment.session_id,
        student_id=enrollment.student_id,
        student_name=body.full_name,
        full_name=body.full_name,
        parent_id=body.parent_id,
        status=enrollment.status,
        enrolled_at=datetime.now(UTC),
        not_billed=not_billed,
    )


async def _mark_free_seat(
    request: Request, claims: AuthClaims, enrollment_id: str, body: EditRosterAddRequest
) -> bool:
    """Free seat: the row is active; mark it Not billed so no run invoices it.
    A failure is logged and reported as billed, never hidden: staff can set
    Not billed from the roster."""
    setter = getattr(request.app.state, "admin_enrollment_billing", None)
    if setter is None:
        return False
    try:
        await setter.execute(
            claims.academy_id,
            SetEnrollmentBillingCommand(
                enrollment_id=enrollment_id,
                not_billed=True,
                reason=body.free_reason,
                note="Added to the roster as a free seat",
                actor_id=claims.user_id,
            ),
        )
    except Exception:
        log.exception("admin.roster_add_free_mark_failed", extra={"enrollment_id": enrollment_id})
        return False
    return True


async def _add_pay_first(
    request: Request,
    use_cases: AdminUseCases,
    body: EditRosterAddRequest,
    command: EditRosterAddCommand,
    claims: AuthClaims,
) -> AdminEnrollmentView:
    """Pay-first roster add (2026-12-08): hold the seat behind the first
    month's invoice. ``record_payment`` records the desk payment and
    activates at once; ``payment_link`` waits for the family to pay."""
    outcome = await use_cases.edit_roster_add.execute_pay_first(command)
    hold = outcome.hold
    enrollment_id = outcome.enrollment_id
    if (
        hold is not None
        and enrollment_id is None
        and body.billing_mode == "record_payment"
        and hold.invoice_id
    ):
        services = request.app.state.pending_seats
        if body.amount_received_cents != hold.amount_cents:
            await services.cancel.execute(hold.hold_id, reason="desk_amount_mismatch")
            raise HTTPException(
                status_code=409,
                detail=(
                    f"The first month is {hold.amount_cents / 100:.2f}, not "
                    f"{(body.amount_received_cents or 0) / 100:.2f}. Nothing was recorded "
                    "and the seat was released; add the student again with the right amount."
                ),
            )
        record: Any = use_cases.record_manual_payment
        try:
            await record(
                invoice_id=hold.invoice_id,
                amount_cents=hold.amount_cents,
                payment_method=body.payment_method,
                reference_number=body.reference_number,
                notes="First month, taken when added to the roster",
                actor_id=claims.user_id,
                idempotency_key=f"pay-first-desk-{hold.hold_id}",
            )
        except Exception:
            # Free the seat and void the invoice so a retry starts clean.
            await services.cancel.execute(hold.hold_id, reason="desk_payment_failed")
            raise
        try:
            enrollment_id = await services.activate.execute(hold.hold_id, reason="paid_at_desk")
        except Exception:
            # The money is recorded; the hold stays activating and the
            # pending-seat sweep seats the student within minutes.
            log.exception("pay_first.desk_activation_deferred", extra={"hold_id": hold.hold_id})
            enrollment_id = None
    pending = hold is not None and enrollment_id is None
    return AdminEnrollmentView(
        enrollment_id=enrollment_id or (hold.enrollment_id if hold else ""),
        session_id=body.session_id,
        student_id=body.student_id,
        student_name=body.full_name,
        full_name=body.full_name,
        parent_id=body.parent_id,
        status="pending_payment" if pending else "active",
        enrolled_at=None if pending else datetime.now(UTC),
        hold_id=hold.hold_id if hold else None,
        invoice_id=hold.invoice_id if hold else None,
        amount_cents=hold.amount_cents if hold else None,
        payment_due_by=hold.expires_at if pending and hold else None,
    )


@router.get(
    "/sessions/{session_id}/pending-seats",
    response_model=PendingSeatList,
    summary="Seats held until the family pays the first month",
)
async def list_pending_seats(
    session_id: str,
    request: Request,
    claims: AuthClaims = Depends(require_persona("admin")),
) -> PendingSeatList:
    services = request.app.state.pending_seats
    holds = await services.holds.list_for_session(session_id)
    return PendingSeatList(
        pending=[
            PendingSeatView(**h.model_dump(include=set(PendingSeatView.model_fields)))
            for h in holds
            if h.status in ("pending", "activating")
        ]
    )


@router.post(
    "/pending-seats/{hold_id}/cancel",
    response_model=PendingSeatList,
    summary="Withdraw a payment link: free the seat and void the invoice",
)
async def cancel_pending_seat(
    hold_id: str,
    request: Request,
    claims: AuthClaims = Depends(require_persona("admin")),
) -> PendingSeatList:
    services = request.app.state.pending_seats
    hold = await services.holds.get(hold_id)
    if hold is None:
        raise HTTPException(status_code=404, detail="Not found")
    if not await services.cancel.execute(hold_id, reason="cancelled_by_staff"):
        current = await services.holds.get(hold_id)
        if current is not None and current.status == "pending":
            # Refused with the hold still open: money landed or may be landing.
            raise HTTPException(
                status_code=409,
                detail="The family has paid or is paying right now, so the link stays. "
                "Check again in a few minutes.",
            )
        raise HTTPException(status_code=409, detail="This seat is no longer waiting on payment.")
    return PendingSeatList(pending=[])


def _encode_enrollment_events_cursor(cursor: tuple[datetime, str]) -> str:
    occurred_at, event_id = cursor
    return f"{occurred_at.isoformat()}|{event_id}"


def _decode_enrollment_events_cursor(cursor: str) -> tuple[datetime, str]:
    try:
        occurred_at_raw, event_id = cursor.split("|", 1)
        occurred_at = datetime.fromisoformat(occurred_at_raw)
    except (ValueError, AttributeError) as exc:
        raise HTTPException(status_code=400, detail="Invalid cursor.") from exc
    return occurred_at, event_id


@router.get("/enrollments/{enrollment_id}/events", response_model=EnrollmentEventsResponse)
async def get_enrollment_events(
    enrollment_id: str,
    limit: int = Query(100, ge=1, le=500),
    cursor: str | None = Query(None),
    _claims: AuthClaims = Depends(require_persona("admin")),
    use_cases: AdminUseCases = Depends(get_admin_use_cases),
) -> EnrollmentEventsResponse:
    decoded_cursor = _decode_enrollment_events_cursor(cursor) if cursor else None
    events, next_cursor = await use_cases.list_enrollment_events(
        enrollment_id, limit=limit, cursor=decoded_cursor
    )
    return EnrollmentEventsResponse(
        enrollment_id=enrollment_id,
        events=[
            EnrollmentEventDto(
                event_id=str(_event_field(e, "event_id", "")),
                event_type=str(_event_field(e, "event_type", "")),
                effective_date=str(
                    _event_field(e, "effective_date", None) or _event_field(e, "effective_at", "")
                )[:10],
                reason=_event_field(e, "reason"),
                billing_policy=_event_field(e, "billing_policy"),
                billing_result=_event_field(e, "billing_result"),
                credit_id=_event_field(e, "credit_id"),
                refund_id=_event_field(e, "refund_id"),
                metadata=_event_field(e, "metadata", {}) or {},
            )
            for e in events
        ],
        next_cursor=_encode_enrollment_events_cursor(next_cursor) if next_cursor else None,
    )


async def _delete_requires_owner(use_cases: AdminUseCases) -> bool:
    """The academy's ``delete_enrollment_requires_owner`` (issue #741).

    Default-safe: a tenant whose departure policy was never composed keeps
    the domain default (owner-only), rather than 503-ing a route that has
    always worked or silently opening Delete to every admin.
    """

    policy_use_case = use_cases.departure_policy
    if policy_use_case is None:
        return True
    policy = await policy_use_case.execute()
    return policy.delete_enrollment_requires_owner


@router.delete("/enrollments/{enrollment_id}", status_code=204, response_model=None)
async def cancel_enrollment(
    enrollment_id: str,
    body: RemoveEnrollmentRequest,
    claims: AuthClaims = Depends(require_persona("admin")),
    use_cases: AdminUseCases = Depends(get_admin_use_cases),
) -> None:
    # Issue #741: Delete is owner-only exactly when the academy says it is.
    # The route stays admin-persona gated (the gate is conditional, so it is
    # not in OWNER_ONLY_ROUTE_PATHS) and checks per action, like withdraw's
    # `credit` outcome does.
    ensure_owner_for_enrollment_delete(claims, await _delete_requires_owner(use_cases))
    await use_cases.cancel_enrollment.execute(
        CancelEnrollmentCommand(
            enrollment_id=enrollment_id,
            event_type="removed",
            effective_at=_start_of_day_utc(body.effective_date),
            reason=body.reason,
            actor_id=claims.user_id,
        )
    )


@router.post("/enrollments/{enrollment_id}/transfer", response_model=AdminEnrollmentView)
async def transfer_enrollment(
    enrollment_id: str,
    body: TransferEnrollmentRequest,
    claims: AuthClaims = Depends(require_persona("admin")),
    use_cases: AdminUseCases = Depends(get_admin_use_cases),
) -> AdminEnrollmentView:
    enrollment = await use_cases.transfer_enrollment.execute(
        TransferEnrollmentCommand(
            enrollment_id=enrollment_id,
            target_session_id=body.target_session_id,
            effective_at=_start_of_day_utc(body.effective_date),
            # The date itself, so billing can resolve the academy-local day
            # boundary instead of inferring it from midnight UTC (#669 review).
            effective_date=body.effective_date,
            actor_id=claims.user_id,
            reason=body.reason,
        )
    )
    return AdminEnrollmentView(
        enrollment_id=enrollment.enrollment_id,
        session_id=enrollment.session_id,
        student_id=enrollment.student_id,
        student_name="",
        full_name="",
        parent_id="",
        status=enrollment.status,
        enrolled_at=datetime.now(UTC),
    )


@router.post("/enrollments/bulk-transfer", response_model=BulkTransferEnrollmentsResponse)
async def bulk_transfer_enrollments(
    body: BulkTransferEnrollmentsRequest,
    claims: AuthClaims = Depends(require_persona("admin")),
    use_cases: AdminUseCases = Depends(get_admin_use_cases),
) -> BulkTransferEnrollmentsResponse:
    """A0-8: per-row results; a refused row never blocks the others."""
    if use_cases.bulk_transfer_enrollments is None:
        raise HTTPException(status_code=503, detail="Bulk transfer is not available.")
    result = await use_cases.bulk_transfer_enrollments.execute(
        BulkTransferEnrollmentsCommand(
            enrollment_ids=body.enrollment_ids,
            target_session_id=body.target_session_id,
            effective_at=_start_of_day_utc(body.effective_date),
            effective_date=body.effective_date,
            actor_id=claims.user_id,
            reason=body.reason,
        )
    )
    return BulkTransferEnrollmentsResponse(
        results=[BulkTransferRowView(**row.model_dump()) for row in result.results],
        moved_count=result.moved_count,
        failed_count=result.failed_count,
    )


@router.post("/enrollments/{enrollment_id}/fee", status_code=204, response_model=None)
async def override_enrollment_fee(
    enrollment_id: str,
    body: OverrideEnrollmentFeeRequest,
    claims: AuthClaims = Depends(require_owner()),
    use_cases: AdminUseCases = Depends(get_admin_use_cases),
) -> None:
    try:
        await use_cases.override_enrollment_fee.execute(
            OverrideEnrollmentFeeCommand(
                enrollment_id=enrollment_id,
                amount_cents=body.amount_cents,
                actor_id=claims.user_id,
                reason=body.reason,
            )
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/enrollments/{enrollment_id}/pause", status_code=204, response_model=None)
async def pause_enrollment(
    enrollment_id: str,
    body: PauseEnrollmentRequest,
    claims: AuthClaims = Depends(require_persona("admin")),
    use_cases: AdminUseCases = Depends(get_admin_use_cases),
) -> None:
    await use_cases.pause_enrollment.execute(
        PauseEnrollmentCommand(
            enrollment_id=enrollment_id,
            effective_at=_start_of_day_utc(body.effective_date),
            actor_id=claims.user_id,
            reason=body.reason,
            resume_on=body.resume_on,
            review_on=body.review_on,
        )
    )


@router.post("/enrollments/{enrollment_id}/withdraw", status_code=204, response_model=None)
async def withdraw_enrollment(
    enrollment_id: str,
    body: WithdrawEnrollmentRequest,
    claims: AuthClaims = Depends(require_persona("admin")),
    use_cases: AdminUseCases = Depends(get_admin_use_cases),
) -> None:
    # Issue #670: one withdraw path. The credit outcome is money governance.
    # The gate runs BEFORE the deferred branch too: a scheduled drop replays
    # this exact outcome at month end with nobody left to check it.
    ensure_owner_for_withdrawal_credit(claims, body.outcome)
    if body.defer_to_period_end:
        # Issue #820: the academy's `no_credit_end_of_period` policy. The row
        # stays live and seated until the academy-local month ends; the hourly
        # worker then replays WithdrawEnrollment with this same outcome and
        # actor. `effective_date` is deliberately not forwarded — the period
        # end is computed server-side from the academy's timezone.
        schedule = use_cases.schedule_admin_drop_at_period_end
        if schedule is None:  # pragma: no cover - wiring bug, never in prod
            raise HTTPException(500, "Scheduled drops are not available")
        await schedule.execute(  # type: ignore[attr-defined]
            ScheduleAdminDropAtPeriodEndCommand(
                enrollment_id=enrollment_id,
                outcome=body.outcome,
                actor_id=claims.user_id,
                reason=body.reason,
                reason_code=body.reason_code,
            )
        )
        return
    await use_cases.withdraw_enrollment.execute(
        WithdrawEnrollmentCommand(
            enrollment_id=enrollment_id,
            effective_at=_start_of_day_utc(body.effective_date),
            outcome=body.outcome,
            actor_id=claims.user_id,
            reason=body.reason,
            reason_code=body.reason_code,
        )
    )


@router.post(
    "/enrollments/{enrollment_id}/cancel-scheduled-drop", status_code=204, response_model=None
)
async def cancel_scheduled_drop(
    enrollment_id: str,
    claims: AuthClaims = Depends(require_persona("admin")),
    use_cases: AdminUseCases = Depends(get_admin_use_cases),
) -> None:
    """Issue #820: call off a drop that has not fired yet.

    No money side and no owner gate: nothing was charged, credited or refunded
    when the drop was scheduled — the whole decision was deferred with it — so
    undoing it is the same authority as scheduling it.
    """
    cancel = use_cases.cancel_scheduled_admin_drop
    if cancel is None:  # pragma: no cover - wiring bug, never in prod
        raise HTTPException(500, "Scheduled drops are not available")
    await cancel.execute(  # type: ignore[attr-defined]
        enrollment_id=enrollment_id, actor_id=claims.user_id
    )


@router.post("/enrollments/{enrollment_id}/resume", status_code=204, response_model=None)
async def resume_enrollment(
    enrollment_id: str,
    claims: AuthClaims = Depends(require_persona("admin")),
    use_cases: AdminUseCases = Depends(get_admin_use_cases),
) -> None:
    await use_cases.resume_enrollment.execute(enrollment_id, actor_id=claims.user_id)


# --- Session announcements (#614) ---------------------------------------
#
# Admin may post to any session in the academy. Wrong persona is a 404 via
# `require_persona("admin")`, per the repo's persona rule.


def _announcement_view(message: object) -> SessionAnnouncementView:
    return SessionAnnouncementView(
        message_id=message.message_id,  # type: ignore[attr-defined]
        session_id=str(message.scope_id or ""),  # type: ignore[attr-defined]
        body=message.body,  # type: ignore[attr-defined]
        urgency=message.urgency,  # type: ignore[attr-defined]
        author_id=message.sender_id,  # type: ignore[attr-defined]
        author_display_name=message.author_display_name,  # type: ignore[attr-defined]
        author_persona=message.sender_persona,  # type: ignore[attr-defined]
        created_at=message.created_at,  # type: ignore[attr-defined]
        # Admin may delete any announcement in the academy.
        can_delete=True,
    )


def _announcements(use_cases: AdminUseCases) -> SessionAnnouncementService:
    service = use_cases.session_announcements
    if service is None:
        raise HTTPException(status_code=503, detail="Announcements are not configured")
    return service


@router.get("/sessions/{session_id}/announcements", response_model=SessionAnnouncementList)
async def list_session_announcements(
    session_id: str,
    _claims: AuthClaims = Depends(require_persona("admin")),
    use_cases: AdminUseCases = Depends(get_admin_use_cases),
) -> SessionAnnouncementList:
    try:
        messages = await _announcements(use_cases).list_for_session(session_id)
    except SessionNotFound as exc:
        raise HTTPException(status_code=404, detail="session not found") from exc
    return SessionAnnouncementList(announcements=[_announcement_view(m) for m in messages])


@router.post(
    "/sessions/{session_id}/announcements",
    response_model=SessionAnnouncementPostResponse,
    status_code=201,
)
async def post_session_announcement(
    session_id: str,
    body: SessionAnnouncementPostRequest,
    claims: AuthClaims = Depends(require_persona("admin")),
    use_cases: AdminUseCases = Depends(get_admin_use_cases),
) -> SessionAnnouncementPostResponse:
    try:
        result = await _announcements(use_cases).post(
            session_id=session_id,
            author_id=claims.user_id,
            author_persona="admin",
            body=body.body,
            urgent=body.urgent,
        )
    except SessionNotFound as exc:
        raise HTTPException(status_code=404, detail="session not found") from exc
    return SessionAnnouncementPostResponse(
        announcement=_announcement_view(result.message),
        email_status=result.email_status,
        sent_count=result.sent_count,
        failed_count=result.failed_count,
    )


@router.delete(
    "/sessions/{session_id}/announcements/{message_id}",
    status_code=204,
    response_model=None,
)
async def delete_session_announcement(
    session_id: str,
    message_id: str,
    claims: AuthClaims = Depends(require_persona("admin")),
    use_cases: AdminUseCases = Depends(get_admin_use_cases),
) -> None:
    try:
        await _announcements(use_cases).delete(
            session_id=session_id,
            message_id=message_id,
            actor_id=claims.user_id,
            actor_is_admin=True,
        )
    except AnnouncementNotFound as exc:
        raise HTTPException(status_code=404, detail="announcement not found") from exc
