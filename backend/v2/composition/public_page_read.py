"""Composition for the anonymous public tenant page read (Lane B2).

Wiring only, zero lines in ``composition/admin.py`` (at its line budget).
Attached at ``app.state.public_page`` by ``main.py`` and read by
``interfaces/public/academy_page_routes.py``. Read use cases only: nothing
here writes.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from backend.v2.composition.admin_session_staff import attach_session_staff_names
from backend.v2.composition.public_page_admin import MongoCoachRoster
from backend.v2.contexts.enrollment.application.use_cases.public_catalog import (
    CoachNameDirectory,
    ListPublicCatalog,
)
from backend.v2.contexts.enrollment.application.use_cases.trial_guest_booking import (
    ListBookableTrialDates,
)
from backend.v2.contexts.enrollment.infrastructure.mongo_occurrence_repo import (
    MongoSessionOccurrenceRepository,
)
from backend.v2.contexts.enrollment.infrastructure.mongo_occurrence_roster_repo import (
    MongoOccurrenceRosterRepository,
)
from backend.v2.contexts.enrollment.infrastructure.mongo_program_repo import (
    MongoProgramRepository,
)
from backend.v2.contexts.enrollment.infrastructure.mongo_session_repo import (
    MongoSessionRepository,
)
from backend.v2.contexts.enrollment.infrastructure.mongo_trial_request_repo import (
    MongoTrialRequestRepository,
)
from backend.v2.contexts.identity.application.academy_directory import ListAcademyDirectory
from backend.v2.contexts.identity.application.public_academy_profile import (
    GetPublicAcademyProfile,
)
from backend.v2.contexts.identity.infrastructure.mongo_academy_directory_repo import (
    MongoAcademyDirectoryRepository,
)
from backend.v2.contexts.identity.infrastructure.mongo_academy_repo import (
    MongoAcademyRepository,
)
from backend.v2.contexts.student_progress.application.use_cases.certificate_share import (
    GetSharedCertificate,
)
from backend.v2.contexts.student_progress.infrastructure.mongo_certificate_repo import (
    MongoSkillCertificateRepository,
)
from backend.v2.contexts.student_progress.infrastructure.mongo_progress_settings_repo import (
    MongoProgressSettingsRepository,
)


@dataclass(frozen=True)
class PublicPageRead:
    get_academy_profile: GetPublicAcademyProfile
    list_catalog: ListPublicCatalog
    coach_names: CoachNameDirectory
    profile_coach_names: ProfileCoachNames
    list_trial_dates: ListBookableTrialDates
    #: L5B: the parent-shared certificate page (``/c/<token>``).
    get_shared_certificate: GetSharedCertificate
    #: The cross-academy directory (``GET /public/directory``), tenant-independent.
    list_directory: ListAcademyDirectory


class _MemberCoachNames:
    """``CoachNameDirectory`` over the admin roster's membership-gated name
    lookup: a coach id only resolves to a name when that user holds a
    membership in the tenant in scope (``users`` is global)."""

    def __init__(self, db: Any) -> None:
        self._db = db

    async def display_names(self, coach_ids: list[str]) -> dict[str, str]:
        rows: list[dict[str, Any]] = [{"coach_id": cid} for cid in coach_ids]
        await attach_session_staff_names(self._db, rows)
        return {row["coach_id"]: row["coach_name"] for row in rows if row.get("coach_name")}


class ProfileCoachNames:
    """Names for the public coach profiles: only coaches who are *currently*
    an active coach or assistant coach of this academy resolve. The plain name
    lookup only needs a membership row, so a coach who left (membership set
    inactive, or the coach role removed) would otherwise stay published."""

    def __init__(self, db: Any, names: CoachNameDirectory) -> None:
        self._roster = MongoCoachRoster(db)
        self._names = names

    async def display_names(self, academy_id: str, coach_ids: list[str]) -> dict[str, str]:
        active = await self._roster.coach_ids(academy_id, coach_ids)
        if not active:
            return {}
        names = await self._names.display_names(sorted(active))
        return {cid: name for cid, name in names.items() if cid in active}


def compose_public_page_read(db: Any, *, platform_base_domain: str | None = None) -> PublicPageRead:
    coach_names = _MemberCoachNames(db)
    return PublicPageRead(
        get_academy_profile=GetPublicAcademyProfile(MongoAcademyRepository(db)),
        list_catalog=ListPublicCatalog(
            programs=MongoProgramRepository(db),
            sessions=MongoSessionRepository(db),
            coach_names=coach_names,
        ),
        coach_names=coach_names,
        profile_coach_names=ProfileCoachNames(db, coach_names),
        list_trial_dates=compose_list_bookable_trial_dates(db),
        get_shared_certificate=GetSharedCertificate(
            certificates=MongoSkillCertificateRepository(db),
            settings=MongoProgressSettingsRepository(db),
        ),
        list_directory=ListAcademyDirectory(
            MongoAcademyDirectoryRepository(db), platform_base_domain=platform_base_domain
        ),
    )


def compose_list_bookable_trial_dates(db: Any) -> ListBookableTrialDates:
    return ListBookableTrialDates(
        sessions=MongoSessionRepository(db),
        occurrences=MongoSessionOccurrenceRepository(db),
        roster=MongoOccurrenceRosterRepository(db),
        trials=MongoTrialRequestRepository(db),
    )
