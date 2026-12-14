"""Admin registration review application workflow tests."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from backend.v2.composition.admin_registration_review import (
    AdminRegistrationReview,
    ApproveRegistrationCommand,
    RegistrationDeclineRefunds,
    RejectRegistrationCommand,
    WaitlistRegistrationCommand,
)
from backend.v2.contexts.enrollment.application.seat_broker import SeatBroker
from backend.v2.contexts.enrollment.domain.models import Enrollment, Session, Student
from backend.v2.contexts.enrollment.domain.models_extra import WaitlistEntry
from backend.v2.contexts.onboarding.application.use_cases.admin_waiver_templates import (
    AdminWaiverTemplateRecord,
)
from backend.v2.contexts.onboarding.domain.errors import (
    ApplicationNotEditable,
    IncompleteApplication,
)
from backend.v2.contexts.onboarding.domain.models import (
    Application,
    ChildProfile,
    ParentProfile,
    WaiverAcceptance,
    WaiverSignature,
)
from backend.v2.shared.ids import stable_ulid
from backend.v2.tests.fixtures.enrollment_fakes import FakeDeparturePolicyRepo

NOW = datetime(2026, 5, 24, tzinfo=UTC)
ACADEMY_ID = "acad-1"


class InMemoryApplications:
    def __init__(self, app: Application | list[Application]) -> None:
        apps = app if isinstance(app, list) else [app]
        self.apps = {item.application_id: item for item in apps}
        self.saved: list[Application] = []
        self._lock = asyncio.Lock()

    async def save(self, app: Application) -> None:
        self.apps[app.application_id] = app
        self.saved.append(app)

    async def get(self, application_id: str) -> Application | None:
        return self.apps.get(application_id)

    async def latest_for_parent(self, parent_user_id: str) -> Application | None:
        return next(
            (app for app in self.apps.values() if app.parent_user_id == parent_user_id),
            None,
        )

    async def get_by_payment_id(self, payment_id: str) -> Application | None:
        return next(
            (app for app in self.apps.values() if app.payment_id == payment_id),
            None,
        )

    async def get_by_superseded_payment_id(self, payment_id: str) -> Application | None:
        return next(
            (app for app in self.apps.values() if payment_id in app.superseded_payment_ids),
            None,
        )

    async def list_by_status(self, statuses: list[str]) -> list[Application]:
        return [app for app in self.apps.values() if app.status in statuses]

    async def claim_for_review(
        self,
        application_id: str,
        processing_status: str,
        *,
        claim_token: str,
        updated_at: datetime,
        stale_before: datetime,
    ) -> Application | None:
        async with self._lock:
            app = self.apps.get(application_id)
            stale = app is not None and (
                app.review_claimed_at is None or app.review_claimed_at <= stale_before
            )
            if app is None or (
                app.status != "PENDING_APPROVAL"
                and not (app.status in {"APPROVING", "WAITLISTING", "DECLINING"} and stale)
            ):
                return None
            claimed = app.model_copy(
                update={
                    "status": processing_status,
                    "review_claimed_at": updated_at,
                    "review_claim_token": claim_token,
                    "updated_at": updated_at,
                }
            )
            self.apps[application_id] = claimed
            return claimed

    async def release_review(
        self,
        application_id: str,
        processing_status: str,
        *,
        claim_token: str,
        updated_at: datetime,
    ) -> None:
        async with self._lock:
            app = self.apps.get(application_id)
            if (
                app is not None
                and app.status == processing_status
                and app.review_claim_token == claim_token
            ):
                self.apps[application_id] = app.model_copy(
                    update={
                        "status": "PENDING_APPROVAL",
                        "review_claimed_at": None,
                        "review_claim_token": None,
                        "updated_at": updated_at,
                    }
                )

    async def renew_review_claim(
        self, application_id: str, claim_token: str, *, claimed_at: datetime
    ) -> bool:
        async with self._lock:
            app = self.apps.get(application_id)
            if app is None or app.review_claim_token != claim_token:
                return False
            self.apps[application_id] = app.model_copy(
                update={"review_claimed_at": claimed_at, "updated_at": claimed_at}
            )
            return True

    async def complete_review(self, app: Application, *, claim_token: str) -> bool:
        async with self._lock:
            current = self.apps.get(app.application_id)
            if current is None or current.review_claim_token != claim_token:
                return False
            completed = app.model_copy(
                update={"review_claimed_at": None, "review_claim_token": None}
            )
            self.apps[app.application_id] = completed
            self.saved.append(completed)
            return True


class InMemorySessions:
    def __init__(self, sessions: list[Session]) -> None:
        self.sessions = {session.session_id: session for session in sessions}
        self.reserve_calls = 0
        self.release_calls = 0
        self.get_calls = 0

    async def get(self, session_id: str) -> Session | None:
        self.get_calls += 1
        return self.sessions.get(session_id)

    async def try_reserve_seat(self, session_id: str) -> bool:
        self.reserve_calls += 1
        return session_id in self.sessions

    async def release_seat(self, session_id: str) -> None:
        self.release_calls += 1

    async def update_status(self, session_id: str, status: str) -> None:
        return None

    async def create(self, session: Session) -> None:
        self.sessions[session.session_id] = session

    async def update(self, session: Session) -> None:
        self.sessions[session.session_id] = session


class InMemoryStudents:
    def __init__(self) -> None:
        self.upserts: list[Student] = []

    async def upsert(self, student: Student) -> None:
        self.upserts.append(student)


class InMemoryWaiverSignatures:
    def __init__(self) -> None:
        self.saved: list[WaiverSignature] = []

    async def save_signature(self, signature: WaiverSignature) -> None:
        self.saved.append(signature)

    async def signed_copy(self, waiver_signature_id: str) -> object | None:
        # Mirrors the upsert store: a saved id reads back.
        return next((s for s in self.saved if s.waiver_signature_id == waiver_signature_id), None)


class RecordingReceipts:
    def __init__(self, *, fail: bool = False) -> None:
        self.calls: list[list[str]] = []
        self.fail = fail

    async def waivers_signed(
        self, *, parent_user_id: str, signer_email: str, waiver_signature_ids: list[str]
    ) -> None:
        self.calls.append(waiver_signature_ids)
        if self.fail:
            raise RuntimeError("email down")


class InMemoryEnrollments:
    def __init__(self, existing: list[Enrollment] | None = None) -> None:
        self.created: list[Enrollment] = []
        self.enrollments = {
            (enrollment.session_id, enrollment.student_id): enrollment
            for enrollment in existing or []
        }
        self.skip_periods: dict[str, list[str]] = {}

    async def create(self, enrollment: Enrollment) -> None:
        self.created.append(enrollment)
        self.enrollments[(enrollment.session_id, enrollment.student_id)] = enrollment

    async def create_if_absent(self, enrollment: Enrollment) -> bool:
        key = (enrollment.session_id, enrollment.student_id)
        if key in self.enrollments:
            return False
        await self.create(enrollment)
        return True

    async def update_status(self, enrollment_id: str, status: str) -> None:
        return None

    async def update_session(
        self, enrollment_id: str, session_id: str, *, expected_session_id: str | None = None
    ) -> None:
        return None

    async def add_skip_period(self, enrollment_id: str, period: str) -> None:
        self.skip_periods.setdefault(enrollment_id, []).append(period)

    async def set_enrolled_at_if_missing(self, enrollment_id: str, enrolled_at: datetime) -> None:
        for key, enrollment in self.enrollments.items():
            if enrollment.enrollment_id == enrollment_id and enrollment.enrolled_at is None:
                self.enrollments[key] = enrollment.model_copy(update={"enrolled_at": enrolled_at})

    async def get(self, enrollment_id: str) -> Enrollment | None:
        return next(
            (
                enrollment
                for enrollment in self.enrollments.values()
                if enrollment.enrollment_id == enrollment_id
            ),
            None,
        )

    async def find_for_session_student(self, session_id: str, student_id: str) -> Enrollment | None:
        return self.enrollments.get((session_id, student_id))


class ConcurrentEnrollments(InMemoryEnrollments):
    def __init__(self) -> None:
        super().__init__()
        self._find_calls = 0
        self._both_found_missing = asyncio.Event()

    async def find_for_session_student(self, session_id: str, student_id: str) -> Enrollment | None:
        result = await super().find_for_session_student(session_id, student_id)
        self._find_calls += 1
        if self._find_calls >= 2:
            self._both_found_missing.set()
        await self._both_found_missing.wait()
        return result


class RegistrationTrackingEnrollments(InMemoryEnrollments):
    def __init__(self, registrations: ExistingStudentRegistrations) -> None:
        super().__init__()
        self._registrations = registrations

    async def create(self, enrollment: Enrollment) -> None:
        await super().create(enrollment)
        self._registrations.active = True
        self._registrations.enrollment_id = enrollment.enrollment_id
        self._registrations.active_session_id = enrollment.session_id


class ExistingStudentRegistrations:
    def __init__(
        self,
        *,
        student_id: str | None = None,
        active: bool = False,
        ambiguous: bool = False,
        enrollment_id: str = "existing-enrollment",
        existing_student: Student | None = None,
        active_session_id: str = "sess-1",
    ) -> None:
        # The class the existing live enrollment is in (S48: only that class
        # counts as "already enrolled").
        self.active_session_id = active_session_id
        self.student_id = student_id
        self.active = active
        self.ambiguous = ambiguous
        self.enrollment_id = enrollment_id
        self.claimed_by: str | None = None
        self.claimed_at: datetime | None = None
        self.claim_token: str | None = None
        self.existing_student = existing_student

    async def get_by_id(self, student_id: str) -> Student | None:
        if self.existing_student is not None and self.existing_student.student_id == student_id:
            return self.existing_student
        return None

    async def find_registration_student(
        self,
        *,
        parent_id: str,
        full_name: str,
        date_of_birth: str | None,
    ) -> str | None:
        return self.student_id

    async def has_ambiguous_registration_match(
        self,
        *,
        parent_id: str,
        full_name: str,
        date_of_birth: str | None,
    ) -> bool:
        return self.ambiguous

    async def has_active_enrollment(
        self,
        student_id: str,
        *,
        exclude_enrollment_id: str | None = None,
        session_id: str | None = None,
    ) -> bool:
        return (
            self.active
            and student_id == self.student_id
            and self.enrollment_id != exclude_enrollment_id
            and session_id in (None, self.active_session_id)
        )

    async def claim_registration(
        self,
        student_id: str,
        application_id: str,
        *,
        claim_token: str,
        claimed_at: datetime,
        stale_before: datetime,
    ) -> bool:
        if (
            self.claimed_by is not None
            and not (self.claimed_by == application_id and self.claim_token == claim_token)
            and self.claimed_at is not None
            and self.claimed_at > stale_before
        ):
            return False
        self.claimed_by = application_id
        self.claimed_at = claimed_at
        self.claim_token = claim_token
        return True

    async def release_registration(
        self, student_id: str, application_id: str, *, claim_token: str
    ) -> None:
        if self.claimed_by == application_id and self.claim_token == claim_token:
            self.claimed_by = None
            self.claimed_at = None
            self.claim_token = None


class InMemoryWaitlist:
    def __init__(self) -> None:
        self.entries: list[WaitlistEntry] = []

    async def add(self, entry: WaitlistEntry) -> None:
        self.entries.append(entry)

    async def next_waiting(self, session_id: str) -> WaitlistEntry | None:
        return None

    async def update_status(self, waitlist_id: str, status: str) -> None:
        return None

    async def find_waiting_for_session_student(
        self, session_id: str, student_id: str
    ) -> WaitlistEntry | None:
        return next(
            (
                entry
                for entry in self.entries
                if entry.session_id == session_id
                and entry.student_id == student_id
                and entry.status == "waiting"
            ),
            None,
        )

    async def remove_waiting_for_session_student(self, session_id: str, student_id: str) -> None:
        return None


def _application(
    *,
    student_id: str | None = "student-1",
    application_id: str = "app-1",
    session_id: str = "sess-1",
    child_profile: ChildProfile | None = None,
) -> Application:
    return Application(
        application_id=application_id,
        academy_id=ACADEMY_ID,
        parent_user_id="parent-1",
        parent_email="parent@example.com",
        status="PENDING_APPROVAL",
        parent_profile=ParentProfile(first_name="Pat", last_name="Parent"),
        child_profile=child_profile or ChildProfile(first_name="Sam", last_name="Student"),
        selected_session_id=session_id,
        student_id=student_id,
        expires_at=NOW + timedelta(days=7),
        created_at=NOW,
        updated_at=NOW,
    )


def _session() -> Session:
    return Session(
        session_id="sess-1",
        academy_id=ACADEMY_ID,
        coach_id="coach-1",
        title="Junior A",
        location="Court 1",
        start_at=NOW + timedelta(days=1),
        end_at=NOW + timedelta(days=1, hours=1),
        capacity=8,
        amount_cents=8000,
    )


def _second_session() -> Session:
    return _session().model_copy(update={"session_id": "sess-2", "title": "Junior B"})


@pytest.mark.asyncio
async def test_approve_reuses_existing_enrollment_without_reserving_seat() -> None:
    app = _application(student_id="student-1")
    apps = InMemoryApplications(app)
    sessions = InMemorySessions([_session()])
    existing = Enrollment(
        enrollment_id=stable_ulid("registration-enrollment", "app-1", "student-1", "sess-1"),
        academy_id=ACADEMY_ID,
        session_id="sess-1",
        student_id="student-1",
        status="active",
        registration_application_id="app-1",
    )
    enrollments = InMemoryEnrollments([existing])
    students = InMemoryStudents()

    review = AdminRegistrationReview(
        apps=apps,
        sessions=sessions,
        students=students,
        enrollments=enrollments,
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        clock=lambda: NOW,
    )

    detail = await review.approve(
        ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1")
    )

    assert sessions.reserve_calls == 0
    assert enrollments.created == []
    assert detail.enrollment_id == existing.enrollment_id
    assert apps.saved[-1].enrollment_id == existing.enrollment_id
    recovered = await enrollments.get(existing.enrollment_id)
    assert recovered is not None
    assert recovered.enrolled_at == app.created_at


@pytest.mark.asyncio
async def test_approve_carries_emergency_contact_and_medical_notes_onto_student() -> None:
    """Issue #380: registration approval must carry the wizard's emergency
    contact / medical notes through onto the created student record, the
    same way date_of_birth already does."""
    app = _application(
        student_id="student-1",
        child_profile=ChildProfile(
            first_name="Sam",
            last_name="Student",
            date_of_birth="2015-04-02",
            emergency_contact_name="Vikram Raghavan",
            emergency_contact_phone="+1 555 0111",
            medical_notes="__none_declared__",
        ),
    )
    apps = InMemoryApplications(app)
    sessions = InMemorySessions([_session()])
    students = InMemoryStudents()

    review = AdminRegistrationReview(
        apps=apps,
        sessions=sessions,
        students=students,
        enrollments=InMemoryEnrollments(),
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        clock=lambda: NOW,
    )

    await review.approve(ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1"))

    upserted = students.upserts[-1]
    assert upserted.date_of_birth == "2015-04-02"
    assert upserted.emergency_contact_name == "Vikram Raghavan"
    assert upserted.emergency_contact_phone == "+1 555 0111"
    assert upserted.medical_notes == "__none_declared__"


@pytest.mark.asyncio
async def test_approve_preserves_existing_student_fields_when_application_is_blank() -> None:
    """A blank application (e.g. one that predates the issue #380 checkout
    guard, or any future gap in it) must not null out values an existing
    matched student already has — including ones a parent set later via
    the self-service profile."""
    app = _application(
        student_id="student-1",
        child_profile=ChildProfile(first_name="Sam", last_name="Student"),
    )
    existing_student = Student(
        student_id="student-1",
        academy_id=ACADEMY_ID,
        parent_id="parent-1",
        full_name="Sam Student",
        date_of_birth="2015-04-02",
        emergency_contact_name="Vikram Raghavan",
        emergency_contact_phone="+1 555 0111",
        medical_notes="Peanut allergy",
        student_user_id="user-99",
    )
    students = InMemoryStudents()

    review = AdminRegistrationReview(
        apps=InMemoryApplications(app),
        sessions=InMemorySessions([_session()]),
        students=students,
        enrollments=InMemoryEnrollments(),
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        student_registrations=ExistingStudentRegistrations(
            student_id="student-1", existing_student=existing_student
        ),
        clock=lambda: NOW,
    )

    await review.approve(ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1"))

    upserted = students.upserts[-1]
    assert upserted.date_of_birth == "2015-04-02"
    assert upserted.emergency_contact_name == "Vikram Raghavan"
    assert upserted.emergency_contact_phone == "+1 555 0111"
    assert upserted.medical_notes == "Peanut allergy"
    assert upserted.student_user_id == "user-99"


@pytest.mark.asyncio
async def test_approve_prefers_application_value_over_existing_student_field() -> None:
    """A non-blank application field is a real update (e.g. the parent
    corrected the emergency contact on re-registration) and must win over
    the stale value on the existing student record."""
    app = _application(
        student_id="student-1",
        child_profile=ChildProfile(
            first_name="Sam",
            last_name="Student",
            emergency_contact_name="New Contact",
        ),
    )
    existing_student = Student(
        student_id="student-1",
        academy_id=ACADEMY_ID,
        parent_id="parent-1",
        full_name="Sam Student",
        emergency_contact_name="Old Contact",
        medical_notes="Peanut allergy",
    )
    students = InMemoryStudents()

    review = AdminRegistrationReview(
        apps=InMemoryApplications(app),
        sessions=InMemorySessions([_session()]),
        students=students,
        enrollments=InMemoryEnrollments(),
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        student_registrations=ExistingStudentRegistrations(
            student_id="student-1", existing_student=existing_student
        ),
        clock=lambda: NOW,
    )

    await review.approve(ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1"))

    upserted = students.upserts[-1]
    assert upserted.emergency_contact_name == "New Contact"
    assert upserted.medical_notes == "Peanut allergy"


@pytest.mark.asyncio
async def test_waitlist_preserves_existing_student_fields_when_application_is_blank() -> None:
    app = _application(
        student_id="student-1",
        child_profile=ChildProfile(first_name="Sam", last_name="Student"),
    )
    existing_student = Student(
        student_id="student-1",
        academy_id=ACADEMY_ID,
        parent_id="parent-1",
        full_name="Sam Student",
        emergency_contact_name="Vikram Raghavan",
        emergency_contact_phone="+1 555 0111",
        medical_notes="Peanut allergy",
    )
    students = InMemoryStudents()

    review = AdminRegistrationReview(
        apps=InMemoryApplications(app),
        sessions=InMemorySessions([_session()]),
        students=students,
        enrollments=InMemoryEnrollments(),
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        student_registrations=ExistingStudentRegistrations(
            student_id="student-1", existing_student=existing_student
        ),
        clock=lambda: NOW,
    )

    await review.waitlist(WaitlistRegistrationCommand(application_id="app-1", actor_id="admin-1"))

    upserted = students.upserts[-1]
    assert upserted.emergency_contact_name == "Vikram Raghavan"
    assert upserted.emergency_contact_phone == "+1 555 0111"
    assert upserted.medical_notes == "Peanut allergy"


@pytest.mark.asyncio
async def test_approve_uses_parent_registration_date_for_enrollment() -> None:
    app = _application(student_id=None).model_copy(update={"created_at": NOW - timedelta(days=3)})
    enrollments = InMemoryEnrollments()
    review = AdminRegistrationReview(
        apps=InMemoryApplications(app),
        sessions=InMemorySessions([_session()]),
        students=InMemoryStudents(),
        enrollments=enrollments,
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        clock=lambda: NOW,
    )

    await review.approve(ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1"))

    assert enrollments.created[0].enrolled_at == NOW - timedelta(days=3)


@pytest.mark.asyncio
async def test_pending_list_hides_child_who_already_has_active_enrollment() -> None:
    review = AdminRegistrationReview(
        apps=InMemoryApplications(_application(student_id=None)),
        sessions=InMemorySessions([_session()]),
        students=InMemoryStudents(),
        enrollments=InMemoryEnrollments(),
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        clock=lambda: NOW,
    )
    review._student_registrations = ExistingStudentRegistrations(  # type: ignore[attr-defined]
        student_id="existing-student",
        active=True,
    )

    assert await review.list_pending() == []


@pytest.mark.asyncio
async def test_pending_list_routes_ambiguous_legacy_child_to_manual_review() -> None:
    review = AdminRegistrationReview(
        apps=InMemoryApplications(_application(student_id=None)),
        sessions=InMemorySessions([_session()]),
        students=InMemoryStudents(),
        enrollments=InMemoryEnrollments(),
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        student_registrations=ExistingStudentRegistrations(ambiguous=True),
        clock=lambda: NOW,
    )

    rows = await review.list_pending()
    assert len(rows) == 1
    assert rows[0].status == "MANUAL_REVIEW"
    detail = await review.detail("app-1")
    assert detail.status == "MANUAL_REVIEW"


class CountingWaiverTemplateQuery:
    """Spies on how many times the required waivers are fetched.

    Real waiver-template lookups are Mongo reads; `list_pending()` must fetch
    them once for the whole page, not once per application row.
    """

    def __init__(
        self,
        templates: AdminWaiverTemplateRecord | list[AdminWaiverTemplateRecord] | None,
        *,
        session_programs: dict[str, str] | None = None,
    ) -> None:
        if templates is None:
            templates = []
        self._templates = templates if isinstance(templates, list) else [templates]
        self._session_programs = session_programs or {}
        self.calls = 0

    async def list_required_templates(self) -> list[AdminWaiverTemplateRecord]:
        self.calls += 1
        return self._templates

    async def program_id_for_session(self, session_id: str | None) -> str | None:
        return self._session_programs.get(session_id or "")


@pytest.mark.asyncio
async def test_pending_list_fetches_waiver_template_once_for_whole_page() -> None:
    apps = [
        _application(application_id="app-1", student_id=None),
        _application(application_id="app-2", student_id=None),
        _application(application_id="app-3", student_id=None),
    ]
    template = AdminWaiverTemplateRecord(
        waiver_template_id="wt-1",
        title="Registration Waiver",
        body="...",
        status="active",
        required=True,
        updated_at=NOW,
    )
    waiver_templates = CountingWaiverTemplateQuery(template)
    review = AdminRegistrationReview(
        apps=InMemoryApplications(apps),
        sessions=InMemorySessions([_session()]),
        students=InMemoryStudents(),
        enrollments=InMemoryEnrollments(),
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        waiver_templates=waiver_templates,
        clock=lambda: NOW,
    )

    rows = await review.list_pending()

    assert len(rows) == 3
    assert all(row.waiver_required for row in rows)
    assert waiver_templates.calls == 1


@pytest.mark.asyncio
async def test_pending_list_names_the_requested_class_once_per_session() -> None:
    """Issue #891: the queue row carries the class the family asked for.

    Sessions are Mongo reads, so a page of applications that all want the same
    class must resolve that class once, the way the waiver template already is.
    """
    apps = [
        _application(application_id="app-1", student_id=None),
        _application(application_id="app-2", student_id=None),
        _application(application_id="app-3", session_id="sess-2", student_id=None),
    ]
    sessions = InMemorySessions([_session(), _second_session()])
    review = AdminRegistrationReview(
        apps=InMemoryApplications(apps),
        sessions=sessions,
        students=InMemoryStudents(),
        enrollments=InMemoryEnrollments(),
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        clock=lambda: NOW,
    )

    rows = await review.list_pending()

    assert [row.session_title for row in rows] == ["Junior A", "Junior A", "Junior B"]
    assert sessions.get_calls == 2


@pytest.mark.asyncio
async def test_pending_list_names_no_class_when_the_session_is_gone() -> None:
    review = AdminRegistrationReview(
        apps=InMemoryApplications(_application(session_id="sess-missing", student_id=None)),
        sessions=InMemorySessions([]),
        students=InMemoryStudents(),
        enrollments=InMemoryEnrollments(),
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        clock=lambda: NOW,
    )

    rows = await review.list_pending()

    assert len(rows) == 1
    assert rows[0].session_title is None


@pytest.mark.asyncio
async def test_pending_list_recovers_stale_naive_datetime_review_claim() -> None:
    stale_app = _application().model_copy(
        update={
            "status": "APPROVING",
            "review_claimed_at": (NOW - timedelta(minutes=20)).replace(tzinfo=None),
        }
    )
    review = AdminRegistrationReview(
        apps=InMemoryApplications(stale_app),
        sessions=InMemorySessions([_session()]),
        students=InMemoryStudents(),
        enrollments=InMemoryEnrollments(),
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        clock=lambda: NOW,
    )

    rows = await review.list_pending()

    assert len(rows) == 1
    assert rows[0].status == "APPROVING"
    detail = await review.detail("app-1")
    assert detail.status == "APPROVING"


@pytest.mark.asyncio
async def test_stale_approval_claim_cannot_switch_to_reject() -> None:
    stale_app = _application().model_copy(
        update={
            "status": "APPROVING",
            "review_claimed_at": NOW - timedelta(minutes=20),
            "review_claim_token": "expired-token",
        }
    )
    review = AdminRegistrationReview(
        apps=InMemoryApplications(stale_app),
        sessions=InMemorySessions([_session()]),
        students=InMemoryStudents(),
        enrollments=InMemoryEnrollments(),
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        clock=lambda: NOW,
    )

    with pytest.raises(ApplicationNotEditable, match="not pending"):
        await review.reject(
            RejectRegistrationCommand(
                application_id="app-1", actor_id="admin-1", reason="duplicate"
            )
        )


@pytest.mark.asyncio
async def test_stale_waitlist_claim_cannot_switch_to_approve() -> None:
    stale_app = _application().model_copy(
        update={
            "status": "WAITLISTING",
            "review_claimed_at": NOW - timedelta(minutes=20),
            "review_claim_token": "expired-token",
        }
    )
    review = AdminRegistrationReview(
        apps=InMemoryApplications(stale_app),
        sessions=InMemorySessions([_session()]),
        students=InMemoryStudents(),
        enrollments=InMemoryEnrollments(),
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        clock=lambda: NOW,
    )

    with pytest.raises(ApplicationNotEditable, match="not pending"):
        await review.approve(ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1"))


@pytest.mark.asyncio
async def test_approve_does_not_upsert_using_stale_student_binding() -> None:
    app = _application(student_id="wrong-student")
    students = InMemoryStudents()
    review = AdminRegistrationReview(
        apps=InMemoryApplications(app),
        sessions=InMemorySessions([_session()]),
        students=students,
        enrollments=InMemoryEnrollments(),
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        student_registrations=ExistingStudentRegistrations(student_id=None),
        clock=lambda: NOW,
    )

    await review.approve(ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1"))

    assert students.upserts[0].student_id != "wrong-student"


@pytest.mark.asyncio
async def test_approve_rejects_child_who_already_has_active_enrollment() -> None:
    sessions = InMemorySessions([_session()])
    enrollments = InMemoryEnrollments()
    review = AdminRegistrationReview(
        apps=InMemoryApplications(_application(student_id=None)),
        sessions=sessions,
        students=InMemoryStudents(),
        enrollments=enrollments,
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        clock=lambda: NOW,
    )
    review._student_registrations = ExistingStudentRegistrations(  # type: ignore[attr-defined]
        student_id="existing-student",
        active=True,
    )

    with pytest.raises(ApplicationNotEditable, match="already enrolled"):
        await review.approve(ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1"))

    assert sessions.reserve_calls == 0
    assert enrollments.created == []


@pytest.mark.asyncio
async def test_approve_rejects_session_override_that_differs_from_application() -> None:
    sessions = InMemorySessions([_session()])
    review = AdminRegistrationReview(
        apps=InMemoryApplications(_application(student_id=None)),
        sessions=sessions,
        students=InMemoryStudents(),
        enrollments=InMemoryEnrollments(),
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        clock=lambda: NOW,
    )

    with pytest.raises(ApplicationNotEditable, match="session changed"):
        await review.approve(
            ApproveRegistrationCommand(
                application_id="app-1",
                actor_id="admin-1",
                session_id="different-session",
            )
        )

    assert sessions.reserve_calls == 0


@pytest.mark.asyncio
async def test_repeated_approval_is_idempotent_and_reserves_one_seat() -> None:
    app = _application(student_id=None)
    sessions = InMemorySessions([_session()])
    enrollments = InMemoryEnrollments()
    review = AdminRegistrationReview(
        apps=InMemoryApplications(app),
        sessions=sessions,
        students=InMemoryStudents(),
        enrollments=enrollments,
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        clock=lambda: NOW,
    )

    results = await asyncio.gather(
        review.approve(ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1")),
        review.approve(ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1")),
        return_exceptions=True,
    )

    assert all(not isinstance(result, Exception) for result in results)
    assert results[0].enrollment_id == results[1].enrollment_id  # type: ignore[union-attr]
    assert len(enrollments.created) == 1
    assert sessions.reserve_calls == 1
    assert sessions.release_calls == 0


@pytest.mark.asyncio
async def test_a_second_class_for_the_same_child_is_approved_as_its_own_enrollment() -> None:
    """S48 / D-24: two classes, two enrollments, one student, distinct per-class locks."""
    first_app = _application(application_id="app-1", session_id="sess-1", student_id=None)
    second_app = _application(application_id="app-2", session_id="sess-2", student_id=None)
    registrations = ExistingStudentRegistrations(student_id="student-1")
    enrollments = RegistrationTrackingEnrollments(registrations)
    review = AdminRegistrationReview(
        apps=InMemoryApplications([first_app, second_app]),
        sessions=InMemorySessions([_session(), _second_session()]),
        students=InMemoryStudents(),
        enrollments=enrollments,
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        student_registrations=registrations,
        clock=lambda: NOW,
    )

    await review.approve(ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1"))
    await review.approve(ApproveRegistrationCommand(application_id="app-2", actor_id="admin-1"))

    assert [(e.session_id, e.student_id) for e in enrollments.created] == [
        ("sess-1", "student-1"),
        ("sess-2", "student-1"),
    ]
    assert [e.registration_student_lock for e in enrollments.created] == [
        "student-1|sess-1",
        "student-1|sess-2",
    ]


@pytest.mark.asyncio
async def test_concurrent_applications_for_same_child_and_class_allow_only_one_enrollment() -> None:
    first_app = _application(application_id="app-1", session_id="sess-1", student_id=None)
    second_app = _application(application_id="app-2", session_id="sess-1", student_id=None)
    registrations = ExistingStudentRegistrations(student_id="student-1")
    sessions = InMemorySessions([_session(), _second_session()])
    enrollments = RegistrationTrackingEnrollments(registrations)
    review = AdminRegistrationReview(
        apps=InMemoryApplications([first_app, second_app]),
        sessions=sessions,
        students=InMemoryStudents(),
        enrollments=enrollments,
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        student_registrations=registrations,
        clock=lambda: NOW,
    )

    results = await asyncio.gather(
        review.approve(ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1")),
        review.approve(ApproveRegistrationCommand(application_id="app-2", actor_id="admin-1")),
        return_exceptions=True,
    )

    assert sum(not isinstance(result, Exception) for result in results) == 1
    assert sum(isinstance(result, ApplicationNotEditable) for result in results) == 1
    assert len(enrollments.created) == 1


@pytest.mark.asyncio
async def test_concurrent_approve_and_reject_allow_only_one_decision() -> None:
    apps = InMemoryApplications(_application(student_id=None))
    review = AdminRegistrationReview(
        apps=apps,
        sessions=InMemorySessions([_session()]),
        students=InMemoryStudents(),
        enrollments=InMemoryEnrollments(),
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        clock=lambda: NOW,
    )

    results = await asyncio.gather(
        review.approve(ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1")),
        review.reject(
            RejectRegistrationCommand(
                application_id="app-1", actor_id="admin-2", reason="duplicate"
            )
        ),
        return_exceptions=True,
    )

    assert sum(not isinstance(result, Exception) for result in results) == 1
    assert sum(isinstance(result, ApplicationNotEditable) for result in results) == 1
    assert apps.apps["app-1"].status in {"APPROVED", "DECLINED"}


@pytest.mark.asyncio
async def test_approve_recovers_pending_application_after_enrollment_was_created() -> None:
    app = _application(student_id=None)
    enrollment_id = stable_ulid("registration-enrollment", "app-1", "app-1", "sess-1")
    existing = Enrollment(
        enrollment_id=enrollment_id,
        academy_id=ACADEMY_ID,
        session_id="sess-1",
        student_id="app-1",
        status="active",
        enrolled_at=app.created_at,
        created_at=NOW,
        registration_application_id="app-1",
    )
    sessions = InMemorySessions([_session()])
    apps = InMemoryApplications(app)
    review = AdminRegistrationReview(
        apps=apps,
        sessions=sessions,
        students=InMemoryStudents(),
        enrollments=InMemoryEnrollments([existing]),
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        clock=lambda: NOW,
    )
    review._student_registrations = ExistingStudentRegistrations(  # type: ignore[attr-defined]
        student_id="app-1",
        active=True,
        enrollment_id=enrollment_id,
    )

    detail = await review.approve(
        ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1")
    )

    assert detail.status == "APPROVED"
    assert detail.enrollment_id == enrollment_id
    assert sessions.reserve_calls == 0


@pytest.mark.asyncio
async def test_approve_stamps_skip_period_for_zero_quote_application() -> None:
    app = _application(student_id="student-1").model_copy(update={"zero_quote_period": "2026-07"})
    apps = InMemoryApplications(app)
    enrollments = InMemoryEnrollments()

    review = AdminRegistrationReview(
        apps=apps,
        sessions=InMemorySessions([_session()]),
        students=InMemoryStudents(),
        enrollments=enrollments,
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        clock=lambda: NOW,
    )

    detail = await review.approve(
        ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1")
    )

    assert enrollments.skip_periods[detail.enrollment_id] == ["2026-07"]


@pytest.mark.asyncio
async def test_approve_does_not_stamp_skip_period_for_normal_application() -> None:
    app = _application(student_id="student-1")
    apps = InMemoryApplications(app)
    enrollments = InMemoryEnrollments()

    review = AdminRegistrationReview(
        apps=apps,
        sessions=InMemorySessions([_session()]),
        students=InMemoryStudents(),
        enrollments=enrollments,
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        clock=lambda: NOW,
    )

    await review.approve(ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1"))

    assert enrollments.skip_periods == {}


@pytest.mark.asyncio
async def test_approve_writes_per_student_waiver_signature_from_registration_acceptance() -> None:
    app = _application(student_id="student-1").model_copy(
        update={
            "waiver_acceptance": WaiverAcceptance(
                waiver_template_id="wt-2026",
                waiver_version="2026.1",
                content_hash="hash-2026",
                accepted_at=NOW - timedelta(hours=1),
            )
        }
    )
    apps = InMemoryApplications(app)
    signatures = InMemoryWaiverSignatures()

    review = AdminRegistrationReview(
        apps=apps,
        sessions=InMemorySessions([_session()]),
        students=InMemoryStudents(),
        enrollments=InMemoryEnrollments(),
        waitlist=InMemoryWaitlist(),
        waiver_signatures=signatures,
        academy_id=ACADEMY_ID,
        clock=lambda: NOW,
    )

    await review.approve(ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1"))

    assert len(signatures.saved) == 1
    signature = signatures.saved[0]
    assert signature.academy_id == ACADEMY_ID
    assert signature.waiver_template_id == "wt-2026"
    assert signature.student_id == "student-1"
    assert signature.parent_user_id == "parent-1"
    assert signature.signed_at == NOW - timedelta(hours=1)
    assert signature.signer_name == "Pat Parent"
    assert str(signature.signer_email) == "parent@example.com"
    assert signature.content_hash == "hash-2026"


@pytest.mark.asyncio
async def test_approve_copies_the_typed_name_and_signing_evidence_onto_the_signature() -> None:
    app = _application(student_id="student-1").model_copy(
        update={
            "waiver_acceptance": WaiverAcceptance(
                waiver_template_id="wt-2026",
                waiver_version="2026.1",
                content_hash="hash-2026",
                accepted_at=NOW - timedelta(hours=1),
                signer_name="Patricia Q Parent",
                consent_text="I agree to sign electronically.",
                ip_address="203.0.113.10",
                user_agent="pytest",
            )
        }
    )
    signatures = InMemoryWaiverSignatures()
    review = AdminRegistrationReview(
        apps=InMemoryApplications(app),
        sessions=InMemorySessions([_session()]),
        students=InMemoryStudents(),
        enrollments=InMemoryEnrollments(),
        waitlist=InMemoryWaitlist(),
        waiver_signatures=signatures,
        academy_id=ACADEMY_ID,
        clock=lambda: NOW,
    )

    await review.approve(ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1"))

    (signature,) = signatures.saved
    assert signature.signer_name == "Patricia Q Parent"
    assert signature.consent_text == "I agree to sign electronically."
    assert (signature.ip_address, signature.user_agent) == ("203.0.113.10", "pytest")


@pytest.mark.asyncio
async def test_waitlist_requires_existing_session_before_writes() -> None:
    app = _application(student_id="student-1")
    apps = InMemoryApplications(app)
    sessions = InMemorySessions([])
    students = InMemoryStudents()
    waitlist = InMemoryWaitlist()

    review = AdminRegistrationReview(
        apps=apps,
        sessions=sessions,
        students=students,
        enrollments=InMemoryEnrollments(),
        waitlist=waitlist,
        academy_id=ACADEMY_ID,
        clock=lambda: NOW,
    )

    with pytest.raises(IncompleteApplication, match="Selected session is not available"):
        await review.waitlist(
            WaitlistRegistrationCommand(application_id="app-1", actor_id="admin-1")
        )

    assert students.upserts == []
    assert waitlist.entries == []
    assert apps.saved == []


@pytest.mark.asyncio
async def test_waitlist_carries_emergency_contact_and_medical_notes_onto_student() -> None:
    """Same carry-through as approval (issue #380), for the waitlist path."""
    app = _application(
        student_id="student-1",
        child_profile=ChildProfile(
            first_name="Sam",
            last_name="Student",
            date_of_birth="2015-04-02",
            emergency_contact_name="Vikram Raghavan",
            emergency_contact_phone="+1 555 0111",
            medical_notes="__none_declared__",
        ),
    )
    apps = InMemoryApplications(app)
    sessions = InMemorySessions([_session()])
    students = InMemoryStudents()
    waitlist = InMemoryWaitlist()

    review = AdminRegistrationReview(
        apps=apps,
        sessions=sessions,
        students=students,
        enrollments=InMemoryEnrollments(),
        waitlist=waitlist,
        academy_id=ACADEMY_ID,
        clock=lambda: NOW,
    )

    await review.waitlist(WaitlistRegistrationCommand(application_id="app-1", actor_id="admin-1"))

    upserted = students.upserts[-1]
    assert upserted.emergency_contact_name == "Vikram Raghavan"
    assert upserted.emergency_contact_phone == "+1 555 0111"
    assert upserted.medical_notes == "__none_declared__"


@pytest.mark.asyncio
async def test_waitlist_rejects_child_who_already_has_active_enrollment() -> None:
    sessions = InMemorySessions([_session()])
    waitlist = InMemoryWaitlist()
    review = AdminRegistrationReview(
        apps=InMemoryApplications(_application(student_id=None)),
        sessions=sessions,
        students=InMemoryStudents(),
        enrollments=InMemoryEnrollments(),
        waitlist=waitlist,
        academy_id=ACADEMY_ID,
        clock=lambda: NOW,
    )
    review._student_registrations = ExistingStudentRegistrations(  # type: ignore[attr-defined]
        student_id="existing-student",
        active=True,
    )

    with pytest.raises(ApplicationNotEditable, match="already enrolled"):
        await review.waitlist(
            WaitlistRegistrationCommand(application_id="app-1", actor_id="admin-1")
        )

    assert waitlist.entries == []


# --- R3 conversion tracking hook (Task 7) -------------------------------------


class _FakeTrialConversion:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    async def execute(self, *, parent_user_id: str, application_id: str) -> None:
        self.calls.append((parent_user_id, application_id))


class _FailingTrialConversion:
    async def execute(self, *, parent_user_id: str, application_id: str) -> None:
        raise RuntimeError("trial bookkeeping unavailable")


@pytest.mark.asyncio
async def test_approve_calls_trial_conversion_hook_with_parent_and_application() -> None:
    app = _application(student_id="student-1")
    apps = InMemoryApplications(app)
    sessions = InMemorySessions([_session()])
    trial_conversion = _FakeTrialConversion()

    review = AdminRegistrationReview(
        apps=apps,
        sessions=sessions,
        students=InMemoryStudents(),
        enrollments=InMemoryEnrollments(),
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        trial_conversion=trial_conversion,
        clock=lambda: NOW,
    )

    await review.approve(ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1"))

    assert trial_conversion.calls == [("parent-1", "app-1")]


@pytest.mark.asyncio
async def test_approve_without_trial_conversion_wired_does_not_raise() -> None:
    app = _application(student_id="student-1")
    apps = InMemoryApplications(app)
    sessions = InMemorySessions([_session()])

    review = AdminRegistrationReview(
        apps=apps,
        sessions=sessions,
        students=InMemoryStudents(),
        enrollments=InMemoryEnrollments(),
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        clock=lambda: NOW,
    )

    detail = await review.approve(
        ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1")
    )

    assert detail.status == "APPROVED"


@pytest.mark.asyncio
async def test_approve_succeeds_when_optional_trial_linking_fails() -> None:
    app = _application(student_id="student-1")
    apps = InMemoryApplications(app)
    review = AdminRegistrationReview(
        apps=apps,
        sessions=InMemorySessions([_session()]),
        students=InMemoryStudents(),
        enrollments=InMemoryEnrollments(),
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        trial_conversion=_FailingTrialConversion(),
        clock=lambda: NOW,
    )

    detail = await review.approve(
        ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1")
    )

    assert detail.status == "APPROVED"
    assert apps.saved[-1].status == "APPROVED"


@pytest.mark.asyncio
async def test_approve_idempotent_replay_does_not_call_trial_conversion_again() -> None:
    app = _application(student_id="student-1")
    apps = InMemoryApplications(app)
    sessions = InMemorySessions([_session()])
    trial_conversion = _FakeTrialConversion()

    review = AdminRegistrationReview(
        apps=apps,
        sessions=sessions,
        students=InMemoryStudents(),
        enrollments=InMemoryEnrollments(),
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        trial_conversion=trial_conversion,
        clock=lambda: NOW,
    )

    await review.approve(ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1"))
    # Replaying approve() on an already-APPROVED application with an
    # enrollment_id hits the idempotency early-return, which must NOT
    # re-trigger conversion linking.
    await review.approve(ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1"))

    assert trial_conversion.calls == [("parent-1", "app-1")]


class _FakeLeadConversion:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str | None, str]] = []

    async def execute(
        self, *, parent_user_id: str, parent_email: str | None, application_id: str
    ) -> int:
        self.calls.append((parent_user_id, parent_email, application_id))
        return 1


class _FailingLeadConversion:
    async def execute(
        self, *, parent_user_id: str, parent_email: str | None, application_id: str
    ) -> int:
        raise RuntimeError("crm unavailable")


@pytest.mark.asyncio
async def test_approve_calls_lead_conversion_hook_with_parent_email_once() -> None:
    app = _application(student_id="student-1")
    apps = InMemoryApplications(app)
    lead_conversion = _FakeLeadConversion()
    review = AdminRegistrationReview(
        apps=apps,
        sessions=InMemorySessions([_session()]),
        students=InMemoryStudents(),
        enrollments=InMemoryEnrollments(),
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        clock=lambda: NOW,
    )
    review.set_lead_conversion(lead_conversion)

    await review.approve(ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1"))
    # The idempotent replay must not re-run the crm write.
    await review.approve(ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1"))

    assert lead_conversion.calls == [("parent-1", str(app.parent_email), "app-1")]


@pytest.mark.asyncio
async def test_approve_succeeds_when_optional_lead_conversion_fails() -> None:
    app = _application(student_id="student-1")
    apps = InMemoryApplications(app)
    trial_conversion = _FakeTrialConversion()
    review = AdminRegistrationReview(
        apps=apps,
        sessions=InMemorySessions([_session()]),
        students=InMemoryStudents(),
        enrollments=InMemoryEnrollments(),
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        trial_conversion=trial_conversion,
        lead_conversion=_FailingLeadConversion(),
        clock=lambda: NOW,
    )

    detail = await review.approve(
        ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1")
    )

    assert detail.status == "APPROVED"
    assert apps.saved[-1].status == "APPROVED"
    # The trial link still ran: each hook fails on its own.
    assert trial_conversion.calls == [("parent-1", "app-1")]


class RecordingRefunds:
    """Mirrors the real adapter: it records the attempt either way, but only
    reports ``True`` when money actually went back. ``issued=False`` models the
    documented no-op branches (payment still pending/failed, already fully
    refunded, zero-amount), which must not produce a "you were refunded" email."""

    def __init__(self, *, fail: bool = False, issued: bool = True) -> None:
        self.calls: list[tuple[str, str]] = []
        self.fail = fail
        self.issued = issued

    async def refund_registration_payment(self, *, payment_id: str, reason: str) -> bool:
        if self.fail:
            raise RuntimeError("stripe unavailable")
        self.calls.append((payment_id, reason))
        return self.issued


def _review_with_refunds(
    apps: InMemoryApplications, refunds: RecordingRefunds | None
) -> AdminRegistrationReview:
    return AdminRegistrationReview(
        apps=apps,
        sessions=InMemorySessions([_session()]),
        students=InMemoryStudents(),
        enrollments=InMemoryEnrollments(),
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        refunds=refunds,
        clock=lambda: NOW,
    )


@pytest.mark.asyncio
async def test_reject_refunds_paid_application() -> None:
    app = _application().model_copy(update={"payment_id": "pay-1"})
    apps = InMemoryApplications(app)
    refunds = RecordingRefunds()
    review = _review_with_refunds(apps, refunds)

    detail = await review.reject(
        RejectRegistrationCommand(application_id="app-1", actor_id="admin-1", reason="full")
    )

    assert detail.status == "DECLINED"
    assert refunds.calls == [("pay-1", "registration_declined")]
    assert apps.apps["app-1"].status == "DECLINED"


@pytest.mark.asyncio
async def test_reject_without_payment_does_not_call_refunds() -> None:
    apps = InMemoryApplications(_application())
    refunds = RecordingRefunds()
    review = _review_with_refunds(apps, refunds)

    detail = await review.reject(
        RejectRegistrationCommand(application_id="app-1", actor_id="admin-1", reason="dup")
    )

    assert detail.status == "DECLINED"
    assert refunds.calls == []


@pytest.mark.asyncio
async def test_reject_refund_failure_aborts_decline_and_releases_review() -> None:
    app = _application().model_copy(update={"payment_id": "pay-1"})
    apps = InMemoryApplications(app)
    review = _review_with_refunds(apps, RecordingRefunds(fail=True))

    with pytest.raises(RuntimeError):
        await review.reject(
            RejectRegistrationCommand(application_id="app-1", actor_id="admin-1", reason="full")
        )

    # Not silently declined: the application returns to the review queue so
    # the admin can retry once the refund path is healthy.
    assert apps.apps["app-1"].status == "PENDING_APPROVAL"
    assert apps.apps["app-1"].review_claim_token is None


@pytest.mark.asyncio
async def test_reject_without_refund_port_still_declines() -> None:
    app = _application().model_copy(update={"payment_id": "pay-1"})
    apps = InMemoryApplications(app)
    review = _review_with_refunds(apps, None)

    detail = await review.reject(
        RejectRegistrationCommand(application_id="app-1", actor_id="admin-1", reason="full")
    )

    assert detail.status == "DECLINED"


class _StubPayment:
    def __init__(self, *, status: str, amount_cents: int, refunded_cents: int = 0) -> None:
        self.status = status
        self.amount_cents = amount_cents
        self.refunded_cents = refunded_cents


class _StubPayments:
    def __init__(self, payment: _StubPayment | None) -> None:
        self.payment = payment

    async def get(self, payment_id: str) -> _StubPayment | None:
        return self.payment


class _RecordingExecutor:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    async def refund_remaining(self, *, payment_id: str, reason: str) -> None:
        self.calls.append((payment_id, reason))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("payment", "expect_refund"),
    [
        (None, False),
        (_StubPayment(status="pending", amount_cents=5000), False),
        (_StubPayment(status="failed", amount_cents=5000), False),
        (_StubPayment(status="expired", amount_cents=5000), False),
        (_StubPayment(status="waived", amount_cents=0), False),
        (_StubPayment(status="refunded", amount_cents=5000, refunded_cents=5000), False),
        (_StubPayment(status="succeeded", amount_cents=0), False),
        (_StubPayment(status="succeeded", amount_cents=5000), True),
        (_StubPayment(status="partially_refunded", amount_cents=5000, refunded_cents=1000), True),
        (_StubPayment(status="partially_paid", amount_cents=5000), True),
    ],
)
async def test_registration_decline_refunds_only_refundable_payments(
    payment: _StubPayment | None, expect_refund: bool
) -> None:
    executor = _RecordingExecutor()
    adapter = RegistrationDeclineRefunds(payments=_StubPayments(payment), refunds=executor)

    issued = await adapter.refund_registration_payment(
        payment_id="pay-1", reason="registration_declined"
    )

    assert executor.calls == ([("pay-1", "registration_declined")] if expect_refund else [])
    # The return value is what the decline email believes, so it must track the
    # real outcome rather than merely "a refund port was wired".
    assert issued is expect_refund


class _FakePaidPeriodResolver:
    """Fake for the PaidPeriodResolver port (#506)."""

    def __init__(self, period: str | None) -> None:
        self._period = period
        self.calls: list[str] = []

    async def paid_period_for_payment(self, payment_id: str) -> str | None:
        self.calls.append(payment_id)
        return self._period


@pytest.mark.asyncio
async def test_approve_stamps_paid_period_for_checkout_paid_application() -> None:
    """#506: an enrollment whose first month was paid at checkout must get the
    paid period stamped as a skip period, or an intra-month generation run
    invoices the same period again (double charge)."""
    app = _application(student_id="student-1").model_copy(update={"payment_id": "pay-1"})
    apps = InMemoryApplications(app)
    enrollments = InMemoryEnrollments()
    resolver = _FakePaidPeriodResolver("2026-05")

    review = AdminRegistrationReview(
        apps=apps,
        sessions=InMemorySessions([_session()]),
        students=InMemoryStudents(),
        enrollments=enrollments,
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        paid_period_resolver=resolver,
        clock=lambda: NOW,
    )

    detail = await review.approve(
        ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1")
    )

    assert resolver.calls == ["pay-1"]
    assert enrollments.skip_periods[detail.enrollment_id] == ["2026-05"]


@pytest.mark.asyncio
async def test_approve_does_not_stamp_when_paid_period_unresolvable() -> None:
    app = _application(student_id="student-1").model_copy(update={"payment_id": "pay-1"})
    enrollments = InMemoryEnrollments()

    review = AdminRegistrationReview(
        apps=InMemoryApplications(app),
        sessions=InMemorySessions([_session()]),
        students=InMemoryStudents(),
        enrollments=enrollments,
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        paid_period_resolver=_FakePaidPeriodResolver(None),
        clock=lambda: NOW,
    )

    await review.approve(ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1"))

    assert enrollments.skip_periods == {}


@pytest.mark.asyncio
async def test_approve_without_payment_id_never_calls_paid_period_resolver() -> None:
    resolver = _FakePaidPeriodResolver("2026-05")
    enrollments = InMemoryEnrollments()

    review = AdminRegistrationReview(
        apps=InMemoryApplications(_application(student_id="student-1")),
        sessions=InMemorySessions([_session()]),
        students=InMemoryStudents(),
        enrollments=enrollments,
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        paid_period_resolver=resolver,
        clock=lambda: NOW,
    )

    await review.approve(ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1"))

    assert resolver.calls == []
    assert enrollments.skip_periods == {}


# --- #613 welcome email on approval -----------------------------------------


class _RecordingWelcomeNotifier:
    def __init__(self, *, raises: BaseException | None = None) -> None:
        self.calls: list[dict] = []
        self._raises = raises

    async def send_welcome(self, **kwargs) -> None:
        self.calls.append(kwargs)
        if self._raises is not None:
            raise self._raises


@pytest.mark.asyncio
async def test_approve_sends_the_parent_welcome_email() -> None:
    notifier = _RecordingWelcomeNotifier()
    review = AdminRegistrationReview(
        apps=InMemoryApplications(_application(student_id=None)),
        sessions=InMemorySessions([_session()]),
        students=InMemoryStudents(),
        enrollments=InMemoryEnrollments(),
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        welcome_notifier=notifier,  # type: ignore[arg-type]
        clock=lambda: NOW,
    )

    await review.approve(ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1"))

    assert len(notifier.calls) == 1
    call = notifier.calls[0]
    assert call["session_id"] == "sess-1"
    assert call["parent_user_id"] == "parent-1"
    assert call["parent_email"] == "parent@example.com"
    assert call["student_name"]


@pytest.mark.asyncio
async def test_approval_survives_a_failing_welcome_email() -> None:
    """A Resend outage must never fail a registration approval.

    The send runs after `_complete_review`, so the approval is already
    durable; raising here would report failure for work that is committed and
    invite a retry against an already-decided application.
    """
    notifier = _RecordingWelcomeNotifier(raises=RuntimeError("resend is down"))
    apps = InMemoryApplications(_application(student_id=None))
    review = AdminRegistrationReview(
        apps=apps,
        sessions=InMemorySessions([_session()]),
        students=InMemoryStudents(),
        enrollments=InMemoryEnrollments(),
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        welcome_notifier=notifier,  # type: ignore[arg-type]
        clock=lambda: NOW,
    )

    detail = await review.approve(
        ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1")
    )

    assert detail.status == "APPROVED"
    assert apps.saved[-1].status == "APPROVED"


class EnrollmentsKeyedById(InMemoryEnrollments):
    """Mirror Mongo: ``create_if_absent`` is keyed by enrollment_id, and a
    session/student pair may hold historical (cancelled) rows next to a live
    one. ``find_for_session_student`` prefers the live row, like the writer —
    including ``held`` / ``reclaim_pending`` since #782."""

    def __init__(self, existing: list[Enrollment] | None = None) -> None:
        super().__init__()
        self.rows: list[Enrollment] = list(existing or [])

    async def create(self, enrollment: Enrollment) -> None:
        self.created.append(enrollment)
        self.rows.append(enrollment)

    async def create_if_absent(self, enrollment: Enrollment) -> bool:
        if any(row.enrollment_id == enrollment.enrollment_id for row in self.rows):
            return False
        await self.create(enrollment)
        return True

    async def get(self, enrollment_id: str) -> Enrollment | None:
        return next((row for row in self.rows if row.enrollment_id == enrollment_id), None)

    async def find_for_session_student(self, session_id: str, student_id: str) -> Enrollment | None:
        matches = [
            row for row in self.rows if (row.session_id, row.student_id) == (session_id, student_id)
        ]
        for status in ("active", "paused", "held", "reclaim_pending"):
            for row in matches:
                if row.status == status:
                    return row
        return matches[0] if matches else None


@pytest.mark.asyncio
async def test_approve_ignores_cancelled_prior_enrollment_and_creates_a_fresh_one() -> None:
    """Issue #651: a child who left a session and re-registers for it must be
    approvable. The old cancelled row is history, not a conflict, and the
    approval reserves a seat and creates a brand-new enrollment."""
    app = _application(student_id="student-1", application_id="app-2")
    sessions = InMemorySessions([_session()])
    cancelled = Enrollment(
        enrollment_id=stable_ulid("registration-enrollment", "app-1", "student-1", "sess-1"),
        academy_id=ACADEMY_ID,
        session_id="sess-1",
        student_id="student-1",
        status="cancelled",
        registration_application_id="app-1",
    )
    enrollments = EnrollmentsKeyedById([cancelled])

    review = AdminRegistrationReview(
        apps=InMemoryApplications(app),
        sessions=sessions,
        students=InMemoryStudents(),
        enrollments=enrollments,
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        clock=lambda: NOW,
    )

    detail = await review.approve(
        ApproveRegistrationCommand(application_id="app-2", actor_id="admin-1")
    )

    assert sessions.reserve_calls == 1
    assert len(enrollments.created) == 1
    fresh = enrollments.created[0]
    assert fresh.enrollment_id != cancelled.enrollment_id
    assert fresh.status == "active"
    assert fresh.registration_application_id == "app-2"
    assert detail.enrollment_id == fresh.enrollment_id
    # The historical row is untouched.
    assert (await enrollments.get(cancelled.enrollment_id)).status == "cancelled"


@pytest.mark.asyncio
async def test_approve_still_rejects_when_a_paused_enrollment_exists_in_the_session() -> None:
    """Issue #651 counterpart: paused is live (seat kept, #641), so it is
    still a conflict."""
    app = _application(student_id="student-1", application_id="app-2")
    sessions = InMemorySessions([_session()])
    paused = Enrollment(
        enrollment_id="enr-paused",
        academy_id=ACADEMY_ID,
        session_id="sess-1",
        student_id="student-1",
        status="paused",
        registration_application_id="app-1",
    )
    enrollments = EnrollmentsKeyedById([paused])
    review = AdminRegistrationReview(
        apps=InMemoryApplications(app),
        sessions=sessions,
        students=InMemoryStudents(),
        enrollments=enrollments,
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        clock=lambda: NOW,
    )

    with pytest.raises(ApplicationNotEditable, match="already enrolled"):
        await review.approve(ApproveRegistrationCommand(application_id="app-2", actor_id="admin-1"))

    assert sessions.reserve_calls == 0
    assert enrollments.created == []


@pytest.mark.parametrize("status", ["held", "reclaim_pending"])
@pytest.mark.asyncio
async def test_approve_rejects_when_a_held_enrollment_exists_in_the_session(
    status: str,
) -> None:
    """Issue #782: a child on hold in this session is already enrolled in it.

    The conflict set was the literal ``{"active", "paused"}``, which predates
    ``held`` (#697) entirely — so a held row read as "no conflict" and approval
    minted a SECOND active row for the same child in the same class. Worse, the
    seat it reserved came through ``SeatBroker``, whose reclaim-on-demand takes
    the longest-held hold in the session: the very hold being duplicated. The
    child was dropped from their own seat to be seated in it again.

    ``reclaim_pending`` is the same answer for a different reason — the row is
    mid-reclaim and no admin surface may race a write against it (#697).
    """
    app = _application(student_id="student-1", application_id="app-2")
    sessions = InMemorySessions([_session()])
    held = Enrollment(
        enrollment_id="enr-held",
        academy_id=ACADEMY_ID,
        session_id="sess-1",
        student_id="student-1",
        status=status,
        registration_application_id="app-1",
    )
    enrollments = EnrollmentsKeyedById([held])
    review = AdminRegistrationReview(
        apps=InMemoryApplications(app),
        sessions=sessions,
        students=InMemoryStudents(),
        enrollments=enrollments,
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        clock=lambda: NOW,
    )

    with pytest.raises(ApplicationNotEditable, match="already enrolled"):
        await review.approve(ApproveRegistrationCommand(application_id="app-2", actor_id="admin-1"))

    # No second row, and above all no seat acquisition — an acquire here is
    # what reclaims the child's own hold.
    assert enrollments.created == []
    assert sessions.reserve_calls == 0
    assert [row.status for row in enrollments.rows] == [status]


@pytest.mark.asyncio
async def test_approve_returns_the_applications_own_held_row_from_hold() -> None:
    """The same application's row went on hold, then approval was retried.

    That is a return from hold, not a conflict: the row is reused in place and
    no new seat is taken (it still holds one).
    """
    app = _application(student_id="student-1", application_id="app-1")
    sessions = InMemorySessions([_session()])
    held = Enrollment(
        enrollment_id=stable_ulid("registration-enrollment", "app-1", "student-1", "sess-1"),
        academy_id=ACADEMY_ID,
        session_id="sess-1",
        student_id="student-1",
        status="held",
        registration_application_id="app-1",
    )
    enrollments = EnrollmentsKeyedById([held])
    review = AdminRegistrationReview(
        apps=InMemoryApplications(app),
        sessions=sessions,
        students=InMemoryStudents(),
        enrollments=enrollments,
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        clock=lambda: NOW,
    )

    detail = await review.approve(
        ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1")
    )

    assert detail.enrollment_id == held.enrollment_id
    assert enrollments.created == []
    assert sessions.reserve_calls == 0


class _FullSessions(InMemorySessions):
    """A session ``try_reserve_seat`` always refuses — full by direct
    reservation, but (per the scenario below) only because a held
    enrollment occupies the seat SeatBroker can reclaim."""

    async def try_reserve_seat(self, session_id: str) -> bool:
        self.reserve_calls += 1
        return False


class _OneShotHoldRepository:
    """Minimal ``HoldRepository``: exactly one held victim, claimable once,
    on one session — the CAS shape ``MongoHoldRepository`` implements,
    without needing a full enrollment store behind it."""

    def __init__(self, victim: Enrollment) -> None:
        self._victim = victim
        self.claimed = False
        self.finalized = False

    async def claim_longest_held(
        self, *, session_id: str, now, requested_by: str
    ) -> Enrollment | None:
        if self.claimed or self._victim.session_id != session_id:
            return None
        self.claimed = True
        return self._victim

    async def finalize_reclaim(self, enrollment_id: str, *, withdrawal_date) -> Enrollment | None:
        if not self.claimed or self.finalized or enrollment_id != self._victim.enrollment_id:
            return None
        self.finalized = True
        return self._victim


@pytest.mark.asyncio
async def test_approve_reclaims_a_held_seat_instead_of_reporting_the_session_full() -> None:
    """The fifth seat-reservation site (the defect this test guards against):
    approving a registration into a class that is full only because a held
    enrollment occupies it must route through SeatBroker and reclaim the
    longest-held hold — not raise "Selected session is full; waitlist
    instead" the way a direct, unbrokered ``try_reserve_seat`` call did."""
    app = _application(student_id="student-new")
    apps = InMemoryApplications(app)
    sessions = _FullSessions([_session()])
    enrollments = InMemoryEnrollments()
    students = InMemoryStudents()
    victim = Enrollment(
        enrollment_id="enr-held-victim",
        academy_id=ACADEMY_ID,
        session_id="sess-1",
        student_id="student-held",
        status="held",
    )
    holds = _OneShotHoldRepository(victim)
    seat_broker = SeatBroker(
        sessions=sessions,
        holds=holds,
        departure_policy=FakeDeparturePolicyRepo(),
    )

    review = AdminRegistrationReview(
        apps=apps,
        sessions=sessions,
        students=students,
        enrollments=enrollments,
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        clock=lambda: NOW,
    )
    review.set_seat_broker(seat_broker)

    detail = await review.approve(
        ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1")
    )

    assert detail.status == "APPROVED"
    assert holds.claimed is True
    assert holds.finalized is True
    [created] = enrollments.created
    assert created.student_id == "student-new"
    assert created.status == "active"


@pytest.mark.asyncio
async def test_approve_without_a_seat_broker_still_reports_the_session_full() -> None:
    """No regression for the unwired (test/legacy) path: without a broker,
    a full session still raises the plain "session is full" error — reclaim
    is additive, not a change to the no-broker fallback."""
    app = _application(student_id="student-new")
    review = AdminRegistrationReview(
        apps=InMemoryApplications(app),
        sessions=_FullSessions([_session()]),
        students=InMemoryStudents(),
        enrollments=InMemoryEnrollments(),
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        clock=lambda: NOW,
    )

    with pytest.raises(ApplicationNotEditable, match="Selected session is full"):
        await review.approve(ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1"))


# ---------------------------------------------------------------------------
# Issue #776 — the family hears about the decision
#
# Approval already sent a welcome email (#613). Waitlisting and declining sent
# nothing at all, and a decline moves money (the #514 refund), so the two
# outcomes that most need explaining were the two that were silent.
# ---------------------------------------------------------------------------


class RecordingDecisionNotifier:
    def __init__(self, fail: bool = False) -> None:
        self.waitlisted: list[dict[str, object]] = []
        self.declined: list[dict[str, object]] = []
        self._fail = fail

    async def registration_waitlisted(self, **kwargs: object) -> None:
        if self._fail:
            raise RuntimeError("mail provider down")
        self.waitlisted.append(kwargs)

    async def registration_declined(self, **kwargs: object) -> None:
        if self._fail:
            raise RuntimeError("mail provider down")
        self.declined.append(kwargs)


def _review_with_notifier(
    apps: InMemoryApplications,
    notifier: RecordingDecisionNotifier | None,
    *,
    refunds: RecordingRefunds | None = None,
) -> AdminRegistrationReview:
    return AdminRegistrationReview(
        apps=apps,
        sessions=InMemorySessions([_session()]),
        students=InMemoryStudents(),
        enrollments=InMemoryEnrollments(),
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        refunds=refunds,
        decision_notifier=notifier,
        clock=lambda: NOW,
    )


@pytest.mark.asyncio
async def test_waitlist_emails_the_family_and_stamps_when_it_was_notified() -> None:
    apps = InMemoryApplications(_application())
    notifier = RecordingDecisionNotifier()
    review = _review_with_notifier(apps, notifier)

    detail = await review.waitlist(
        WaitlistRegistrationCommand(application_id="app-1", actor_id="admin-1", reason="class full")
    )

    assert detail.status == "WAITLISTED"
    assert len(notifier.waitlisted) == 1
    sent = notifier.waitlisted[0]
    assert sent["parent_email"] == "parent@example.com"
    assert sent["session_id"] == "sess-1"
    assert sent["student_name"] == "Sam Student"
    assert apps.apps["app-1"].family_notified_at == NOW
    assert detail.family_notified_at == NOW


@pytest.mark.asyncio
async def test_reject_emails_the_family_with_the_refund_note() -> None:
    app = _application().model_copy(update={"payment_id": "pay-1"})
    apps = InMemoryApplications(app)
    notifier = RecordingDecisionNotifier()
    review = _review_with_notifier(apps, notifier, refunds=RecordingRefunds())

    detail = await review.reject(
        RejectRegistrationCommand(application_id="app-1", actor_id="admin-1", reason="too young")
    )

    assert detail.status == "DECLINED"
    assert len(notifier.declined) == 1
    sent = notifier.declined[0]
    assert sent["reason"] == "too young"
    # The parent paid at checkout, so the decline email must say the money is
    # coming back — a bare "declined" after a charge reads as a lost payment.
    assert sent["refund_issued"] is True
    assert apps.apps["app-1"].family_notified_at == NOW


@pytest.mark.asyncio
async def test_reject_without_payment_says_no_refund_is_coming() -> None:
    apps = InMemoryApplications(_application())
    notifier = RecordingDecisionNotifier()
    review = _review_with_notifier(apps, notifier, refunds=RecordingRefunds())

    await review.reject(
        RejectRegistrationCommand(application_id="app-1", actor_id="admin-1", reason="duplicate")
    )

    assert notifier.declined[0]["refund_issued"] is False


@pytest.mark.asyncio
async def test_reject_does_not_promise_a_refund_that_was_a_no_op() -> None:
    """A payment that never captured (or was already fully refunded) makes the
    refund port a documented no-op. The family must not be told their money is
    on its way back — that would be a false statement about money."""
    app = _application().model_copy(update={"payment_id": "pay-1"})
    apps = InMemoryApplications(app)
    notifier = RecordingDecisionNotifier()
    review = _review_with_notifier(apps, notifier, refunds=RecordingRefunds(issued=False))

    detail = await review.reject(
        RejectRegistrationCommand(application_id="app-1", actor_id="admin-1", reason="too young")
    )

    assert detail.status == "DECLINED"
    assert notifier.declined[0]["refund_issued"] is False


@pytest.mark.asyncio
async def test_a_failed_family_email_never_undoes_the_decision() -> None:
    """Best-effort, exactly like the #613 welcome and #612 roster alerts.

    The decision is already committed when the email is attempted; a decline
    that reported failure because Resend blipped would be retried against an
    already-declined, already-refunded application.
    """
    apps = InMemoryApplications(_application().model_copy(update={"payment_id": "pay-1"}))
    review = _review_with_notifier(
        apps, RecordingDecisionNotifier(fail=True), refunds=RecordingRefunds()
    )

    detail = await review.reject(
        RejectRegistrationCommand(application_id="app-1", actor_id="admin-1", reason="full")
    )

    assert detail.status == "DECLINED"
    assert apps.apps["app-1"].status == "DECLINED"
    # Nothing was sent, so nothing is stamped: the registrations tab must not
    # claim the family was told when it was not.
    assert apps.apps["app-1"].family_notified_at is None


@pytest.mark.asyncio
async def test_decisions_still_work_without_a_notifier_wired() -> None:
    apps = InMemoryApplications(_application())
    review = _review_with_notifier(apps, None)

    detail = await review.waitlist(
        WaitlistRegistrationCommand(application_id="app-1", actor_id="admin-1")
    )

    assert detail.status == "WAITLISTED"
    assert apps.apps["app-1"].family_notified_at is None


def _waiver(template_id: str, title: str, **overrides: object) -> AdminWaiverTemplateRecord:
    fields: dict[str, object] = {
        "waiver_template_id": template_id,
        "title": title,
        "body": "...",
        "status": "active",
        "version": "1",
        "required": True,
        "updated_at": NOW,
        "lineage_key": template_id,
    }
    fields.update(overrides)
    return AdminWaiverTemplateRecord(**fields)  # type: ignore[arg-type]


def _review_with_waivers(
    apps: InMemoryApplications, waiver_templates: CountingWaiverTemplateQuery
) -> AdminRegistrationReview:
    return AdminRegistrationReview(
        apps=apps,
        sessions=InMemorySessions([_session()]),
        students=InMemoryStudents(),
        enrollments=InMemoryEnrollments(),
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        waiver_templates=waiver_templates,
        waiver_signatures=InMemoryWaiverSignatures(),
        clock=lambda: NOW,
    )


@pytest.mark.asyncio
async def test_approve_with_unsigned_required_waiver_warns_and_does_not_block() -> None:
    """Decision 9: staff approval never rejects over a missing waiver."""
    app = _application(student_id="student-1")
    queries = CountingWaiverTemplateQuery(_waiver("wt-liability", "Liability waiver"))
    review = _review_with_waivers(InMemoryApplications(app), queries)

    before = await review.detail("app-1")
    assert before.waiver_required is True
    assert before.waiver_satisfied is False
    assert [w.title for w in before.unsigned_waivers] == ["Liability waiver"]

    approved = await review.approve(
        ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1")
    )

    assert approved.status == "APPROVED"
    # The warning is still on the record after approval.
    assert [w.title for w in approved.unsigned_waivers] == ["Liability waiver"]


@pytest.mark.asyncio
async def test_program_waiver_applies_only_to_a_class_in_that_program() -> None:
    liability = _waiver("wt-liability", "Liability waiver")
    photo = _waiver("wt-photo", "Photo consent", scope="programs", program_ids=["prog-juniors"])
    app = _application(student_id="student-1")
    in_program = CountingWaiverTemplateQuery(
        [liability, photo], session_programs={"sess-1": "prog-juniors"}
    )
    other_program = CountingWaiverTemplateQuery(
        [liability, photo], session_programs={"sess-1": "prog-adults"}
    )
    no_program = CountingWaiverTemplateQuery([liability, photo])

    juniors = await _review_with_waivers(InMemoryApplications(app), in_program).detail("app-1")
    adults = await _review_with_waivers(InMemoryApplications(app), other_program).detail("app-1")
    ungrouped = await _review_with_waivers(InMemoryApplications(app), no_program).detail("app-1")

    assert [w.title for w in juniors.unsigned_waivers] == ["Liability waiver", "Photo consent"]
    assert [w.title for w in adults.unsigned_waivers] == ["Liability waiver"]
    assert [w.title for w in ungrouped.unsigned_waivers] == ["Liability waiver"]


@pytest.mark.asyncio
async def test_waiver_is_satisfied_per_waiver_and_every_acceptance_becomes_a_signature() -> None:
    liability = _waiver("wt-liability", "Liability waiver")
    photo = _waiver("wt-photo", "Photo consent", scope="programs", program_ids=["prog-juniors"])
    accepted_liability = WaiverAcceptance(
        waiver_template_id="wt-liability",
        waiver_version="1",
        content_hash="h-l",
        accepted_at=NOW,
        lineage_key="wt-liability",
    )
    accepted_photo = WaiverAcceptance(
        waiver_template_id="wt-photo",
        waiver_version="1",
        content_hash="h-p",
        accepted_at=NOW,
        lineage_key="wt-photo",
    )
    only_first = _application(student_id="student-1").model_copy(
        update={"waiver_acceptance": accepted_liability}
    )
    both = _application(student_id="student-1").model_copy(
        update={
            "waiver_acceptance": accepted_liability,
            "additional_waiver_acceptances": [accepted_photo],
        }
    )
    queries = CountingWaiverTemplateQuery(
        [liability, photo], session_programs={"sess-1": "prog-juniors"}
    )

    partial = await _review_with_waivers(InMemoryApplications(only_first), queries).detail("app-1")
    assert [w.title for w in partial.unsigned_waivers] == ["Photo consent"]
    assert partial.waiver_satisfied is False

    signatures = InMemoryWaiverSignatures()
    review = AdminRegistrationReview(
        apps=InMemoryApplications(both),
        sessions=InMemorySessions([_session()]),
        students=InMemoryStudents(),
        enrollments=InMemoryEnrollments(),
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        waiver_templates=queries,
        waiver_signatures=signatures,
        clock=lambda: NOW,
    )
    approved = await review.approve(
        ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1")
    )

    assert approved.waiver_satisfied is True
    assert approved.unsigned_waivers == []
    assert sorted(sig.waiver_template_id for sig in signatures.saved) == [
        "wt-liability",
        "wt-photo",
    ]


@pytest.mark.asyncio
async def test_approve_sends_one_receipt_for_new_registration_signatures_only() -> None:
    app = _application(student_id="student-1").model_copy(
        update={
            "waiver_acceptance": WaiverAcceptance(
                waiver_template_id="wt-2026",
                waiver_version="2026.1",
                content_hash="hash-2026",
                accepted_at=NOW - timedelta(hours=1),
            )
        }
    )
    signatures = InMemoryWaiverSignatures()
    receipts = RecordingReceipts()
    review = AdminRegistrationReview(
        apps=InMemoryApplications(app),
        sessions=InMemorySessions([_session()]),
        students=InMemoryStudents(),
        enrollments=InMemoryEnrollments(),
        waitlist=InMemoryWaitlist(),
        waiver_signatures=signatures,
        waiver_receipt_notifier=receipts,
        academy_id=ACADEMY_ID,
        clock=lambda: NOW,
    )

    await review._record_registration_waiver_signature(app, "student-1")
    await review._record_registration_waiver_signature(app, "student-1")

    assert receipts.calls == [["ws_registration_app-1_student-1_wt-2026"]]


@pytest.mark.asyncio
async def test_a_failed_registration_receipt_never_fails_approval() -> None:
    app = _application(student_id="student-1").model_copy(
        update={
            "waiver_acceptance": WaiverAcceptance(
                waiver_template_id="wt-2026",
                waiver_version="2026.1",
                content_hash="hash-2026",
                accepted_at=NOW - timedelta(hours=1),
            )
        }
    )
    signatures = InMemoryWaiverSignatures()
    review = AdminRegistrationReview(
        apps=InMemoryApplications(app),
        sessions=InMemorySessions([_session()]),
        students=InMemoryStudents(),
        enrollments=InMemoryEnrollments(),
        waitlist=InMemoryWaitlist(),
        waiver_signatures=signatures,
        waiver_receipt_notifier=RecordingReceipts(fail=True),
        academy_id=ACADEMY_ID,
        clock=lambda: NOW,
    )

    await review.approve(ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1"))

    assert len(signatures.saved) == 1


class _RecordingPlacement:
    def __init__(self, *, fail: bool = False) -> None:
        self.calls: list[tuple[str, str | None, str | None]] = []
        self.fail = fail

    async def place_new_enrollee(
        self, student_id: str, *, level_id: str | None = None, actor_id: str | None = None
    ) -> None:
        self.calls.append((student_id, level_id, actor_id))
        if self.fail:
            raise RuntimeError("pathway unavailable")


def _review_with_placement(placement: _RecordingPlacement) -> AdminRegistrationReview:
    review = AdminRegistrationReview(
        apps=InMemoryApplications(_application(student_id="student-1")),
        sessions=InMemorySessions([_session()]),
        students=InMemoryStudents(),
        enrollments=InMemoryEnrollments(),
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        clock=lambda: NOW,
    )
    review.set_level_placement(placement)
    return review


@pytest.mark.asyncio
async def test_approve_places_the_child_on_a_level_once() -> None:
    """D-10: approval starts the child on the first level (or the chosen one)."""
    placement = _RecordingPlacement()
    review = _review_with_placement(placement)

    await review.approve(
        ApproveRegistrationCommand(
            application_id="app-1", actor_id="admin-1", start_level_id="lvl-2"
        )
    )
    # The idempotent replay of a decided application does not place again.
    await review.approve(ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1"))

    assert placement.calls == [("student-1", "lvl-2", "admin-1")]


@pytest.mark.asyncio
async def test_approve_succeeds_when_placement_fails() -> None:
    detail = await _review_with_placement(_RecordingPlacement(fail=True)).approve(
        ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1")
    )

    assert detail.status == "APPROVED"


@pytest.mark.asyncio
async def test_approve_refuses_an_unpriced_class_before_any_side_effect() -> None:
    """S42 / D-01: a family's registration never lands in a class with no fee."""
    unpriced = _session().model_copy(update={"amount_cents": None, "title": "Tuesday Intermediate"})
    sessions = InMemorySessions([unpriced])
    apps = InMemoryApplications(_application())
    enrollments = InMemoryEnrollments()
    review = AdminRegistrationReview(
        apps=apps,
        sessions=sessions,
        students=InMemoryStudents(),
        enrollments=enrollments,
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        clock=lambda: NOW,
    )

    with pytest.raises(ApplicationNotEditable, match="Tuesday Intermediate has no price yet"):
        await review.approve(ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1"))

    assert sessions.reserve_calls == 0
    assert enrollments.created == []
    assert apps.saved == []


@pytest.mark.asyncio
async def test_approve_accepts_a_class_marked_free() -> None:
    free = _session().model_copy(update={"amount_cents": 0})
    enrollments = InMemoryEnrollments()
    review = AdminRegistrationReview(
        apps=InMemoryApplications(_application()),
        sessions=InMemorySessions([free]),
        students=InMemoryStudents(),
        enrollments=enrollments,
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        clock=lambda: NOW,
    )

    detail = await review.approve(
        ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1")
    )

    assert detail.enrollment_id is not None
    assert len(enrollments.created) == 1


@pytest.mark.asyncio
async def test_approve_allows_a_child_enrolled_in_another_class() -> None:
    """S48 / D-24: enrolled in Saturday does not block the Wednesday clinic."""
    sessions = InMemorySessions([_session()])
    enrollments = InMemoryEnrollments()
    review = AdminRegistrationReview(
        apps=InMemoryApplications(_application(student_id=None)),
        sessions=sessions,
        students=InMemoryStudents(),
        enrollments=enrollments,
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        clock=lambda: NOW,
        student_registrations=ExistingStudentRegistrations(
            student_id="existing-student", active=True, active_session_id="sess-saturday"
        ),
    )

    await review.approve(ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1"))

    assert [(e.session_id, e.student_id) for e in enrollments.created] == [
        ("sess-1", "existing-student")
    ]


@pytest.mark.asyncio
async def test_approve_refuses_a_child_held_in_the_same_class() -> None:
    """#782 kept for the same class: a held row is "already enrolled here"."""
    held = Enrollment(
        enrollment_id="held-enrollment",
        academy_id=ACADEMY_ID,
        session_id="sess-1",
        student_id="existing-student",
        status="held",
    )
    enrollments = InMemoryEnrollments([held])
    review = AdminRegistrationReview(
        apps=InMemoryApplications(_application(student_id=None)),
        sessions=InMemorySessions([_session()]),
        students=InMemoryStudents(),
        enrollments=enrollments,
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        clock=lambda: NOW,
        student_registrations=ExistingStudentRegistrations(
            student_id="existing-student",
            active=True,
            enrollment_id="held-enrollment",
            active_session_id="sess-1",
        ),
    )

    with pytest.raises(ApplicationNotEditable, match="already enrolled in this class"):
        await review.approve(ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1"))

    assert enrollments.created == []


@pytest.mark.asyncio
async def test_pending_list_keeps_a_second_class_for_an_enrolled_child() -> None:
    review = AdminRegistrationReview(
        apps=InMemoryApplications(_application(student_id=None)),
        sessions=InMemorySessions([_session()]),
        students=InMemoryStudents(),
        enrollments=InMemoryEnrollments(),
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        clock=lambda: NOW,
        student_registrations=ExistingStudentRegistrations(
            student_id="existing-student", active=True, active_session_id="sess-saturday"
        ),
    )

    assert [row.application_id for row in await review.list_pending()] == ["app-1"]


class _FakeCheckoutLedger:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    async def record_first_month(self, **kwargs: object) -> None:
        self.calls.append(kwargs)


@pytest.mark.asyncio
async def test_approve_records_the_paid_checkout_against_the_new_enrollment() -> None:
    """2026-12-12: a paid registration's first month reaches the ledger at approval."""
    app = _application(student_id="student-1").model_copy(
        update={"payment_id": "pay-1", "superseded_payment_ids": ["pay-0"]}
    )
    review = AdminRegistrationReview(
        apps=InMemoryApplications(app),
        sessions=InMemorySessions([_session()]),
        students=InMemoryStudents(),
        enrollments=InMemoryEnrollments(),
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        clock=lambda: NOW,
    )
    ledger = _FakeCheckoutLedger()
    review.set_checkout_ledger(ledger)

    detail = await review.approve(
        ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1")
    )

    assert ledger.calls == [
        {
            "payment_ids": ["pay-1", "pay-0"],
            "enrollment_id": detail.enrollment_id,
            "student_id": "student-1",
            "parent_id": "parent-1",
            "actor_id": "admin-1",
        }
    ]


@pytest.mark.asyncio
async def test_approve_without_a_payment_records_nothing() -> None:
    review = AdminRegistrationReview(
        apps=InMemoryApplications(_application(student_id="student-1")),
        sessions=InMemorySessions([_session()]),
        students=InMemoryStudents(),
        enrollments=InMemoryEnrollments(),
        waitlist=InMemoryWaitlist(),
        academy_id=ACADEMY_ID,
        clock=lambda: NOW,
    )
    ledger = _FakeCheckoutLedger()
    review.set_checkout_ledger(ledger)

    await review.approve(ApproveRegistrationCommand(application_id="app-1", actor_id="admin-1"))

    assert ledger.calls == []
