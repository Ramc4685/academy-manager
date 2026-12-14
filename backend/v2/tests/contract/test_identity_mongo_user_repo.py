"""Identity repository auth-bootstrap behavior."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from backend.v2.contexts.identity.domain.errors import RoleRevocationFailed, UserEmailUpdateFailed
from backend.v2.contexts.identity.infrastructure import mongo_user_repo as user_repo_module
from backend.v2.contexts.identity.infrastructure.mongo_user_repo import MongoUserRepository


@pytest.mark.asyncio
async def test_user_repo_reads_legacy_user_without_tenant_scope(db) -> None:
    await db["users"].insert_one(
        {
            "email": "Coach@Badminton.App",
            "name": "Coach Demo",
            "role": "coach",
            "status": "active",
        }
    )

    repo = MongoUserRepository(db, default_academy_id="local-academy")

    user = await repo.get_by_email("coach@badminton.app")

    assert user is not None
    assert user.email.lower() == "coach@badminton.app"
    assert user.display_name == "Coach Demo"
    assert user.roles == ("coach",)
    assert user.is_active is True
    assert user.academy_id == "local-academy"


@pytest.mark.asyncio
async def test_user_repo_maps_v2_user_shape(db) -> None:
    await db["users"].insert_one(
        {
            "user_id": "u-admin",
            "email": "admin@example.com",
            "display_name": "Admin User",
            "roles": ["admin"],
            "is_active": True,
            "academy_id": "academy-a",
        }
    )

    repo = MongoUserRepository(db, default_academy_id="local-academy")

    user = await repo.get_by_email("admin@example.com")

    assert user is not None
    assert user.user_id == "u-admin"
    assert user.roles == ("admin",)
    assert user.academy_id == "academy-a"


@pytest.mark.asyncio
async def test_admin_user_listing_is_scoped_to_academy(db) -> None:
    await db["users"].insert_many(
        [
            {
                "user_id": "u-a",
                "email": "admin-a@example.com",
                "display_name": "Admin A",
                "roles": ["admin"],
                "status": "active",
                "academy_id": "academy-a",
            },
            {
                "user_id": "u-b",
                "email": "admin-b@example.com",
                "display_name": "Admin B",
                "roles": ["admin"],
                "status": "active",
                "academy_id": "academy-b",
            },
        ]
    )

    repo = MongoUserRepository(db, default_academy_id="academy-a")

    users = await repo.list_users(role="admin", academy_id="academy-a")

    assert [u.user_id for u in users] == ["u-a"]


async def _seed_role_shapes(db, academy_id: str = "academy-a") -> None:
    """Every document shape ``_to_domain`` understands, plus one other tenant.

    Names are invented fixtures, never real people.
    """
    await db["users"].insert_many(
        [
            {
                "user_id": "parent-only",
                "email": "parent-only@example.com",
                "display_name": "Parent Only",
                "roles": ["parent"],
                "role": "parent",
                "status": "active",
                "academy_id": academy_id,
            },
            {
                "user_id": "parent-coach",
                "email": "parent-coach@example.com",
                "display_name": "Parent Coach",
                "roles": ["parent", "coach"],
                "role": "parent",
                "status": "active",
                "academy_id": academy_id,
            },
            {
                # Legacy shape: scalar ``role`` and no ``roles`` array.
                "user_id": "legacy-coach",
                "email": "legacy-coach@example.com",
                "display_name": "Legacy Coach",
                "role": "coach",
                "status": "active",
                "academy_id": academy_id,
            },
            {
                # Null array with a scalar: ``_to_domain`` falls back to ``role``.
                "user_id": "null-roles-coach",
                "email": "null-roles-coach@example.com",
                "display_name": "Null Roles Coach",
                "roles": None,
                "role": "coach",
                "status": "active",
                "academy_id": academy_id,
            },
            {
                "user_id": "legacy-parent",
                "email": "legacy-parent@example.com",
                "display_name": "Legacy Parent",
                "role": "parent",
                "status": "active",
                "academy_id": academy_id,
            },
            {
                # Neither field: ``_to_admin_summary`` reports this as a parent.
                "user_id": "roleless",
                "email": "roleless@example.com",
                "display_name": "Roleless",
                "status": "active",
                "academy_id": academy_id,
            },
            {
                "user_id": "admin-a",
                "email": "admin-a@example.com",
                "display_name": "Admin A",
                "roles": ["admin", "owner"],
                "role": "admin",
                "status": "active",
                "academy_id": academy_id,
            },
            {
                # Other tenant, would match every filter below if scope leaked.
                "user_id": "coach-b",
                "email": "coach-b@example.com",
                "display_name": "Coach B",
                "roles": ["coach"],
                "role": "coach",
                "status": "active",
                "academy_id": "academy-b",
            },
        ]
    )


def _ids(users) -> set[str]:
    return {u.user_id for u in users}


@pytest.mark.asyncio
async def test_list_users_exclude_role_parent_drops_parent_only_keeps_parent_coach(db) -> None:
    await _seed_role_shapes(db)
    repo = MongoUserRepository(db, default_academy_id="academy-a")

    users = await repo.list_users(academy_id="academy-a", exclude_role="parent")

    assert _ids(users) == {"parent-coach", "legacy-coach", "null-roles-coach", "admin-a"}


@pytest.mark.asyncio
async def test_list_users_exclude_role_treats_legacy_and_roleless_docs_like_to_domain(db) -> None:
    await _seed_role_shapes(db)
    repo = MongoUserRepository(db, default_academy_id="academy-a")

    excluded = await repo.list_users(academy_id="academy-a", exclude_role="parent")
    everyone = await repo.list_users(academy_id="academy-a")

    # Legacy scalar ``role`` counts; a doc with neither field is a parent.
    assert "legacy-coach" in _ids(excluded)
    assert "null-roles-coach" in _ids(excluded)
    assert "legacy-parent" not in _ids(excluded)
    assert "roleless" not in _ids(excluded)
    assert {u.user_id: u.role for u in everyone}["roleless"] == "parent"


@pytest.mark.asyncio
async def test_list_users_role_combined_with_exclude_role(db) -> None:
    await _seed_role_shapes(db)
    repo = MongoUserRepository(db, default_academy_id="academy-a")

    coaches = await repo.list_users(role="coach", academy_id="academy-a", exclude_role="parent")

    # ``role=coach`` alone lists parent-coach (secondary role); the exclusion
    # keeps them because they hold a non-parent role. Nothing parent-only.
    assert _ids(coaches) == {"parent-coach", "legacy-coach", "null-roles-coach"}


@pytest.mark.asyncio
async def test_list_users_roles_is_a_union_over_array_and_legacy_scalar(db) -> None:
    await _seed_role_shapes(db)
    repo = MongoUserRepository(db, default_academy_id="academy-a")

    users = await repo.list_users(academy_id="academy-a", roles=["coach", "owner"])

    assert _ids(users) == {"parent-coach", "legacy-coach", "null-roles-coach", "admin-a"}


@pytest.mark.asyncio
async def test_list_users_roles_with_exclude_role(db) -> None:
    await _seed_role_shapes(db)
    repo = MongoUserRepository(db, default_academy_id="academy-a")

    users = await repo.list_users(academy_id="academy-a", roles=["parent"], exclude_role="parent")

    assert _ids(users) == {"parent-coach"}


@pytest.mark.asyncio
async def test_list_users_new_filters_never_cross_the_tenant_boundary(db) -> None:
    await _seed_role_shapes(db)
    repo = MongoUserRepository(db, default_academy_id="academy-a")

    for kwargs in (
        {"exclude_role": "parent"},
        {"roles": ["coach"]},
        {"role": "coach", "exclude_role": "parent", "roles": ["coach"]},
    ):
        users = await repo.list_users(academy_id="academy-a", **kwargs)
        assert "coach-b" not in _ids(users), kwargs

    other = await repo.list_users(academy_id="academy-b", exclude_role="parent", roles=["coach"])
    assert _ids(other) == {"coach-b"}


@pytest.mark.asyncio
async def test_list_users_summary_carries_every_held_role(db) -> None:
    await _seed_role_shapes(db)
    repo = MongoUserRepository(db, default_academy_id="academy-a")

    by_id = {u.user_id: u for u in await repo.list_users(academy_id="academy-a")}

    assert by_id["parent-coach"].role == "parent"
    assert by_id["parent-coach"].roles == ("parent", "coach")
    assert by_id["legacy-coach"].roles == ("coach",)
    assert by_id["null-roles-coach"].roles == ("coach",)
    assert by_id["roleless"].roles == ()


@pytest.mark.asyncio
async def test_user_repo_bootstraps_new_public_parent(db) -> None:
    repo = MongoUserRepository(db, default_academy_id="academy-a")

    user = await repo.ensure_parent_user(
        email="parent@example.com",
        display_name="Parent One",
        firebase_uid="firebase-parent-1",
        academy_id="academy-a",
    )

    assert user.user_id == "firebase-parent-1"
    assert user.roles == ("parent",)
    assert user.academy_id == "academy-a"

    stored = await db["users"].find_one({"email": "parent@example.com"})
    assert stored["auth_provider"] == "firebase"
    assert stored["firebase_uid"] == "firebase-parent-1"


@pytest.mark.asyncio
async def test_user_repo_adds_parent_role_without_dropping_existing_roles(db) -> None:
    await db["users"].insert_one(
        {
            "user_id": "coach-1",
            "email": "coach-parent@example.com",
            "display_name": "Coach Parent",
            "roles": ["coach"],
            "role": "coach",
            "status": "active",
            "is_active": True,
            "academy_id": "academy-a",
        }
    )
    repo = MongoUserRepository(db, default_academy_id="academy-a")

    user = await repo.ensure_parent_user(
        email="coach-parent@example.com",
        display_name="Coach Parent",
        firebase_uid="firebase-coach-parent",
        academy_id="academy-a",
    )

    assert user.roles == ("coach", "parent")
    stored = await db["users"].find_one({"email": "coach-parent@example.com"})
    assert stored["role"] == "coach"
    # Original tenant preserved on existing users; the new academy_id
    # argument is only honored on first insert (fixes #81).
    assert stored["academy_id"] == "academy-a"


@pytest.mark.asyncio
async def test_user_repo_stamps_email_confirmed_for_apple_registration(db) -> None:
    repo = MongoUserRepository(db, default_academy_id="academy-a")

    user = await repo.ensure_parent_user(
        email="abc123@privaterelay.appleid.com",
        display_name="Jane Appleseed",
        firebase_uid="firebase-apple-1",
        academy_id="academy-a",
        email_confirmed=True,
    )

    assert user.email_confirmed_at is not None
    assert user.display_name == "Jane Appleseed"


@pytest.mark.asyncio
async def test_user_repo_does_not_stamp_email_confirmed_by_default(db) -> None:
    repo = MongoUserRepository(db, default_academy_id="academy-a")

    user = await repo.ensure_parent_user(
        email="parent@example.com",
        display_name="Parent One",
        firebase_uid="firebase-parent-1",
        academy_id="academy-a",
    )

    assert user.email_confirmed_at is None


@pytest.mark.asyncio
async def test_user_repo_keeps_existing_email_confirmation_stamp(db) -> None:
    from datetime import UTC, datetime

    confirmed = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    await db["users"].insert_one(
        {
            "user_id": "parent-1",
            "email": "relay@privaterelay.appleid.com",
            "display_name": "Jane",
            "roles": ["parent"],
            "role": "parent",
            "status": "active",
            "is_active": True,
            "academy_id": "academy-a",
            "email_confirmed_at": confirmed,
        }
    )
    repo = MongoUserRepository(db, default_academy_id="academy-a")

    await repo.ensure_parent_user(
        email="relay@privaterelay.appleid.com",
        display_name="Jane",
        firebase_uid="firebase-apple-2",
        academy_id="academy-a",
        email_confirmed=True,
    )

    stored = await db["users"].find_one({"user_id": "parent-1"})
    assert stored["email_confirmed_at"].replace(tzinfo=UTC) == confirmed


@pytest.mark.asyncio
async def test_billing_setup_login_signal_is_global_membership_aware_and_firebase_linked(
    db,
) -> None:
    await db["users"].insert_many(
        [
            {
                "user_id": "linked",
                "firebase_uid": "firebase-linked",
                "email": "linked@example.com",
                "academy_id": "academy-a",
            },
            {
                "user_id": "mongo-only",
                "email": "mongo@example.com",
                "academy_id": "academy-b",
            },
            {
                "user_id": "pending",
                "firebase_uid": "firebase-pending",
                "email": "pending@example.com",
                "academy_id": "academy-b",
            },
        ]
    )
    await db["academy_memberships"].insert_many(
        [
            {
                "academy_id": "academy-b",
                "user_id": "firebase-linked",
                "roles": ["parent"],
                "status": "active",
            },
            {
                "academy_id": "academy-b",
                "user_id": "firebase-pending",
                "roles": ["parent"],
                "status": "active",
                "login_invite_pending": True,
            },
            {
                "academy_id": "academy-a",
                "user_id": "firebase-pending",
                "roles": ["parent"],
                "status": "active",
            },
        ]
    )
    repo = MongoUserRepository(db, default_academy_id="academy-b")

    found = await repo.list_existing_user_ids(
        ["linked", "mongo-only", "pending"], academy_id="academy-b"
    )

    assert found == {"linked"}
    assert await repo.list_existing_user_ids(["pending"], academy_id="academy-a") == {"pending"}
    assert await repo.get_billing_setup_parent("linked", academy_id="academy-b") is not None
    assert await repo.get_billing_setup_parent("linked", academy_id="academy-a") is None
    assert await repo.get_login_invite_user("linked", academy_id="academy-b") is not None


@pytest.mark.asyncio
async def test_login_invite_finds_legacy_parent_with_membership_keyed_by_user_id(db) -> None:
    """Regression: a roster parent imported before Firebase provisioning has
    no `firebase_uid`/`auth_uid` at all, and its `academy_memberships` row is
    keyed by the plain `user_id`. `get_login_invite_user` previously required
    `firebase_uid` and matched membership only on that field, so this legacy
    shape 404'd even though the account can otherwise log in (see
    `load_auth_claims.py`, which resolves membership the same way `user_id`
    is resolved here)."""
    from datetime import UTC, datetime

    await db["users"].insert_one(
        {
            "user_id": "legacy-parent-1",
            "email": "legacy@example.com",
            "display_name": "Legacy Parent",
            "role": "parent",
            "roles": ["parent"],
            "academy_id": "academy-b",
        }
    )
    await db["academy_memberships"].insert_one(
        {
            "academy_id": "academy-b",
            "user_id": "legacy-parent-1",
            "roles": ["parent"],
            "status": "active",
        }
    )
    repo = MongoUserRepository(db, default_academy_id="academy-b")

    found = await repo.get_login_invite_user("legacy-parent-1", academy_id="academy-b")
    assert found is not None
    assert found.email == "legacy@example.com"

    sent_at = datetime.now(UTC)
    await repo.record_login_invite("legacy-parent-1", academy_id="academy-b", sent_at=sent_at)
    membership = await db["academy_memberships"].find_one(
        {"academy_id": "academy-b", "user_id": "legacy-parent-1"}
    )
    assert membership is not None
    assert membership["login_invite_sent_at"] is not None


@pytest.mark.asyncio
async def test_billing_setup_provisioning_remains_invite_pending_for_safe_resend(
    db, monkeypatch
) -> None:
    class _Firebase:
        async def ensure_user(self, **kwargs):
            return kwargs["uid"], False

    monkeypatch.setattr(user_repo_module, "get_firebase_admin_adapter", lambda: _Firebase())
    repo = MongoUserRepository(db, default_academy_id="academy-b")

    uid = await repo.ensure_parent_login(
        parent_id="parent-1",
        email="parent@example.com",
        display_name="Parent One",
        academy_id="academy-b",
        actor_id="admin-1",
    )
    repeated_uid = await repo.ensure_parent_login(
        parent_id="parent-1",
        email="parent@example.com",
        display_name="Parent One",
        academy_id="academy-b",
        actor_id="admin-1",
    )

    assert uid == repeated_uid == "parent-1"
    user = await db["users"].find_one({"user_id": "parent-1"})
    assert user is not None and "login_invite_pending" not in user
    membership = await db["academy_memberships"].find_one(
        {"academy_id": "academy-b", "user_id": "parent-1"}
    )
    assert membership is not None and membership["login_invite_pending"] is True
    assert await repo.list_existing_user_ids(["parent-1"], academy_id="academy-b") == set()

    sent_at = membership["updated_at"]
    await repo.record_login_invite("parent-1", academy_id="academy-b", sent_at=sent_at)
    delivered = await db["academy_memberships"].find_one(
        {"academy_id": "academy-b", "user_id": "parent-1"}
    )
    assert delivered is not None and "login_invite_pending" not in delivered
    assert await repo.list_existing_user_ids(["parent-1"], academy_id="academy-b") == {"parent-1"}


@pytest.mark.asyncio
async def test_recorded_login_invite_is_visible_on_admin_detail(db) -> None:
    """Regression: `record_login_invite` writes `login_invite_sent_at` to the
    `academy_memberships` row, but the admin detail view used to read it back
    off the `users` doc -- which is never written -- so the field was always
    None. The admin user page therefore kept showing "No invite sent yet"
    after a successful send, admins re-sent, and every re-send mints a fresh
    Firebase oobCode that invalidates the link already emailed to the parent.

    Uses the production shape where the membership is keyed by `firebase_uid`
    rather than the roster `user_id`.
    """
    from datetime import UTC, datetime

    await db["users"].insert_one(
        {
            "user_id": "roster-parent-1",
            "auth_uid": "fb-uid-1",
            "firebase_uid": "fb-uid-1",
            "email": "invited@example.com",
            "display_name": "Invited Parent",
            "role": "parent",
            "roles": ["parent"],
            "academy_id": "academy-b",
        }
    )
    await db["academy_memberships"].insert_one(
        {
            "academy_id": "academy-b",
            "user_id": "fb-uid-1",
            "roles": ["parent"],
            "status": "active",
        }
    )
    repo = MongoUserRepository(db, default_academy_id="academy-b")

    before = await repo.get_admin_user("roster-parent-1", academy_id="academy-b")
    assert before is not None and before.login_invite_sent_at is None

    await repo.record_login_invite(
        "roster-parent-1", academy_id="academy-b", sent_at=datetime.now(UTC)
    )

    detail = await repo.get_admin_user("roster-parent-1", academy_id="academy-b")
    assert detail is not None
    assert detail.login_invite_sent_at is not None

    invite_target = await repo.get_login_invite_user("roster-parent-1", academy_id="academy-b")
    assert invite_target is not None
    assert invite_target.login_invite_sent_at is not None

    # The users doc stays untouched: the membership row is the only writer, so
    # re-reading the field from `users` would silently regress it to None.
    user_doc = await db["users"].find_one({"user_id": "roster-parent-1"})
    assert user_doc is not None and "login_invite_sent_at" not in user_doc


@pytest.mark.asyncio
async def test_admin_detail_login_invite_is_scoped_to_the_requesting_academy(db) -> None:
    """An invite sent in one tenant must not read as sent in another: the
    timestamp lives on the per-academy membership row, not on the shared
    global `users` doc."""
    from datetime import UTC, datetime

    await db["users"].insert_one(
        {
            "user_id": "shared-parent",
            "auth_uid": "shared-parent",
            "firebase_uid": "shared-parent",
            "email": "shared@example.com",
            "display_name": "Shared Parent",
            "role": "parent",
            "roles": ["parent"],
            "academy_id": "academy-b",
        }
    )
    for academy_id in ("academy-b", "academy-c"):
        await db["academy_memberships"].insert_one(
            {
                "academy_id": academy_id,
                "user_id": "shared-parent",
                "roles": ["parent"],
                "status": "active",
            }
        )
    repo = MongoUserRepository(db, default_academy_id="academy-b")

    await repo.record_login_invite(
        "shared-parent", academy_id="academy-b", sent_at=datetime.now(UTC)
    )

    invited = await repo.get_login_invite_user("shared-parent", academy_id="academy-b")
    assert invited is not None and invited.login_invite_sent_at is not None

    other = await repo.get_login_invite_user("shared-parent", academy_id="academy-c")
    assert other is not None and other.login_invite_sent_at is None


class _RecordingFirebase:
    def __init__(self) -> None:
        self.email_updates: list[tuple[str, str]] = []

    async def update_user_email(self, uid: str, email: str) -> None:
        self.email_updates.append((uid, email))


async def _seed_editable_parent(db) -> None:
    await db["users"].insert_one(
        {
            "user_id": "roster-parent-9",
            "auth_uid": "fb-uid-9",
            "firebase_uid": "fb-uid-9",
            "email": "Parent@Example.com",
            "normalized_email": "parent@example.com",
            "display_name": "Parent Nine",
            "role": "parent",
            "roles": ["parent"],
            "status": "active",
            "academy_id": "academy-b",
        }
    )
    await db["academy_memberships"].insert_one(
        {
            "academy_id": "academy-b",
            "user_id": "fb-uid-9",
            "roles": ["parent"],
            "status": "active",
        }
    )


@pytest.mark.asyncio
async def test_resubmitting_the_same_email_does_not_touch_firebase(db, monkeypatch) -> None:
    """#436: `update_user_email` clears `email_verified`, which blocks password
    login. A no-op edit (or a casing-only one) must not cost the parent their
    verified state, since nothing about the address actually changed."""
    from backend.v2.contexts.identity.application.use_cases.admin_directory import (
        UpdateAdminUserCommand,
    )

    firebase = _RecordingFirebase()
    monkeypatch.setattr(user_repo_module, "get_firebase_admin_adapter", lambda: firebase)
    await _seed_editable_parent(db)
    repo = MongoUserRepository(db, default_academy_id="academy-b")

    updated = await repo.update_admin_user(
        "roster-parent-9",
        UpdateAdminUserCommand(
            email="PARENT@example.com",
            display_name="Parent Renamed",
            actor_id="admin-1",
            reason="name fix",
        ),
        academy_id="academy-b",
    )

    assert updated is not None and updated.display_name == "Parent Renamed"
    assert firebase.email_updates == []


@pytest.mark.asyncio
async def test_changing_the_email_updates_firebase(db, monkeypatch) -> None:
    from backend.v2.contexts.identity.application.use_cases.admin_directory import (
        UpdateAdminUserCommand,
    )

    firebase = _RecordingFirebase()
    monkeypatch.setattr(user_repo_module, "get_firebase_admin_adapter", lambda: firebase)
    await _seed_editable_parent(db)
    repo = MongoUserRepository(db, default_academy_id="academy-b")

    updated = await repo.update_admin_user(
        "roster-parent-9",
        UpdateAdminUserCommand(
            email="corrected@example.com",
            actor_id="admin-1",
            reason="typo fix",
        ),
        academy_id="academy-b",
    )

    assert updated is not None and updated.email == "corrected@example.com"
    assert firebase.email_updates == [("fb-uid-9", "corrected@example.com")]


class _FailingFirebase:
    async def update_user_email(self, uid: str, email: str) -> None:
        raise RuntimeError("firebase down")


async def _seed_confirmed_parent(real_db) -> datetime:
    confirmed_at = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)
    await real_db["users"].insert_one(
        {
            "user_id": "roster-parent-9",
            "auth_uid": "fb-uid-9",
            "firebase_uid": "fb-uid-9",
            "email": "Parent@Example.com",
            "normalized_email": "parent@example.com",
            "display_name": "Parent Nine",
            "role": "parent",
            "roles": ["parent"],
            "status": "active",
            "academy_id": "academy-b",
            "email_confirmed_at": confirmed_at,
        }
    )
    await real_db["academy_memberships"].insert_one(
        {
            "membership_id": "m-parent-9",
            "academy_id": "academy-b",
            "user_id": "fb-uid-9",
            "roles": ["parent"],
            "status": "active",
        }
    )
    return confirmed_at


async def _edit_email(repo: MongoUserRepository, email: str):
    from backend.v2.contexts.identity.application.use_cases.admin_directory import (
        UpdateAdminUserCommand,
    )

    return await repo.update_admin_user(
        "roster-parent-9",
        UpdateAdminUserCommand(email=email, actor_id="admin-1", reason="edit"),
        academy_id="academy-b",
    )


async def _confirmed_at(real_db):
    doc = await real_db["users"].find_one({"user_id": "roster-parent-9"})
    return doc.get("email_confirmed_at")


@pytest.mark.asyncio
async def test_staff_email_change_clears_the_old_confirmation(real_db, monkeypatch) -> None:
    """The parent confirmed the old address, not the one staff typed in."""
    monkeypatch.setattr(user_repo_module, "get_firebase_admin_adapter", _RecordingFirebase)
    await _seed_confirmed_parent(real_db)
    repo = MongoUserRepository(real_db, default_academy_id="academy-b")

    await _edit_email(repo, "corrected@example.com")

    doc = await real_db["users"].find_one({"user_id": "roster-parent-9"})
    assert doc["email"] == "corrected@example.com"
    assert "email_confirmed_at" not in doc


@pytest.mark.asyncio
async def test_cleared_confirmation_is_named_in_the_edit_audit(real_db, monkeypatch) -> None:
    monkeypatch.setattr(user_repo_module, "get_firebase_admin_adapter", _RecordingFirebase)
    await _seed_confirmed_parent(real_db)
    repo = MongoUserRepository(real_db, default_academy_id="academy-b")

    await _edit_email(repo, "corrected@example.com")

    audit = await real_db["audit_logs"].find_one({"action": "user.edited"})
    assert audit is not None
    assert "email_confirmed_at" in audit["changed_keys"]
    assert audit["after"]["email_confirmed_at"] is None


@pytest.mark.asyncio
async def test_resubmitting_the_same_email_keeps_the_confirmation(real_db, monkeypatch) -> None:
    monkeypatch.setattr(user_repo_module, "get_firebase_admin_adapter", _RecordingFirebase)
    confirmed_at = await _seed_confirmed_parent(real_db)
    repo = MongoUserRepository(real_db, default_academy_id="academy-b")

    await _edit_email(repo, "PARENT@example.com")

    stored = await _confirmed_at(real_db)
    assert stored is not None and stored.replace(tzinfo=UTC) == confirmed_at


@pytest.mark.asyncio
async def test_failed_firebase_email_change_restores_the_confirmation(real_db, monkeypatch) -> None:
    monkeypatch.setattr(user_repo_module, "get_firebase_admin_adapter", _FailingFirebase)
    confirmed_at = await _seed_confirmed_parent(real_db)
    repo = MongoUserRepository(real_db, default_academy_id="academy-b")

    with pytest.raises(UserEmailUpdateFailed):
        await _edit_email(repo, "corrected@example.com")

    doc = await real_db["users"].find_one({"user_id": "roster-parent-9"})
    assert doc["email"] == "Parent@Example.com"
    assert doc["email_confirmed_at"].replace(tzinfo=UTC) == confirmed_at


# ---------------------------------------------------------------------------
# Role replacement must reach the SaaS source of truth
# ---------------------------------------------------------------------------


class _StubVerifier:
    def __init__(self, email: str) -> None:
        self._email = email

    async def verify(self, id_token: str) -> dict[str, object]:
        return {"email": self._email, "email_verified": True}


class _NoPlatformRoles:
    async def list_active_for_user(self, user_id: str) -> list:
        return []


async def _claims_for(db, repo: MongoUserRepository, email: str, *, academy_id: str):
    """Build the claims the auth middleware would hand a request."""
    from backend.v2.contexts.identity.application.use_cases.load_auth_claims import (
        LoadAuthClaims,
    )
    from backend.v2.contexts.identity.infrastructure.mongo_membership_repo import (
        MongoMembershipRepository,
    )

    use_case = LoadAuthClaims(
        _StubVerifier(email),
        repo,
        MongoMembershipRepository(db),
        _NoPlatformRoles(),
    )
    return await use_case.execute("id-token", resolved_academy_id=academy_id)


async def _seed_admin_with_membership(db, *, user_id: str, membership_user_id: str) -> None:
    await db["users"].insert_one(
        {
            "user_id": user_id,
            "auth_uid": membership_user_id,
            "email": "terminated-staff@example.com",
            "display_name": "Terminated Staff",
            "role": "admin",
            "roles": ["admin"],
            "status": "active",
            "is_active": True,
            "academy_id": "academy-a",
        }
    )
    await db["academy_memberships"].insert_one(
        {
            "membership_id": "m-staff",
            "academy_id": "academy-a",
            "user_id": membership_user_id,
            "roles": ["admin"],
            "status": "active",
        }
    )


@pytest.mark.asyncio
async def test_role_change_revokes_the_old_role_in_saas_claims(db) -> None:
    """Demoting admin -> parent must stop the claims granting `admin`.

    SaaS claims are built from `academy_memberships` (LoadAuthClaims), not
    from the legacy users doc, so a replacement that only rewrites `users`
    leaves the demoted staff member with full admin access.
    """
    await _seed_admin_with_membership(db, user_id="u-staff", membership_user_id="u-staff")
    repo = MongoUserRepository(db, default_academy_id="academy-a")

    summary = await repo.change_role(
        "u-staff",
        "parent",
        academy_id="academy-a",
        actor_id="admin-1",
        reason="offboarded",
    )
    assert summary is not None

    claims = await _claims_for(db, repo, "terminated-staff@example.com", academy_id="academy-a")
    assert claims.roles == ("parent",)


@pytest.mark.asyncio
async def test_role_change_mirrors_membership_keyed_by_an_identity_alias(db) -> None:
    """The membership row may be keyed by `auth_uid`/`firebase_uid` rather
    than `users.user_id` (see `identity_aliases`); the revocation has to
    match the same alias set the login path does."""
    await _seed_admin_with_membership(db, user_id="roster-staff", membership_user_id="fb-staff")
    repo = MongoUserRepository(db, default_academy_id="academy-a")

    await repo.change_role(
        "roster-staff",
        "parent",
        academy_id="academy-a",
        actor_id="admin-1",
        reason="offboarded",
    )

    membership = await db["academy_memberships"].find_one({"membership_id": "m-staff"})
    assert membership["roles"] == ["parent"]


@pytest.mark.asyncio
async def test_role_change_mirrors_membership_keyed_by_the_document_id(db) -> None:
    """A legacy doc with no `user_id`/`auth_uid` is keyed by `str(_id)`.

    That is what `_to_domain` resolves as the user id and what the claims
    path aliases on, but it is not one of the three id *fields*
    `aliases_from_doc` reads — so revoking with that narrower set walks past
    the very row `LoadAuthClaims` is granting from.
    """
    result = await db["users"].insert_one(
        {
            "firebase_uid": "fb-legacy",
            "email": "legacy-staff@example.com",
            "display_name": "Legacy Staff",
            "role": "admin",
            "roles": ["admin"],
            "status": "active",
            "is_active": True,
            "academy_id": "academy-a",
        }
    )
    await db["academy_memberships"].insert_one(
        {
            "membership_id": "m-legacy",
            "academy_id": "academy-a",
            "user_id": str(result.inserted_id),
            "roles": ["admin"],
            "status": "active",
        }
    )
    repo = MongoUserRepository(db, default_academy_id="academy-a")

    await repo.change_role(
        str(result.inserted_id),
        "parent",
        academy_id="academy-a",
        actor_id="admin-1",
        reason="offboarded",
    )

    claims = await _claims_for(db, repo, "legacy-staff@example.com", academy_id="academy-a")
    assert claims.roles == ("parent",)


@pytest.mark.asyncio
async def test_role_change_mirrors_this_academy_only(db) -> None:
    """The mirror lands in the academy the change applies to, and only there.

    Both halves are asserted on purpose: the tenant-isolation half alone
    passes just as well with no mirror at all, so it proves nothing about
    scope on its own.
    """
    await _seed_admin_with_membership(db, user_id="u-staff", membership_user_id="u-staff")
    await db["academy_memberships"].insert_one(
        {
            "membership_id": "m-other",
            "academy_id": "academy-b",
            "user_id": "u-staff",
            "roles": ["admin"],
            "status": "active",
        }
    )
    repo = MongoUserRepository(db, default_academy_id="academy-a")

    await repo.change_role(
        "u-staff",
        "parent",
        academy_id="academy-a",
        actor_id="admin-1",
        reason="offboarded",
    )

    here = await db["academy_memberships"].find_one({"membership_id": "m-staff"})
    assert here["roles"] == ["parent"]
    other = await db["academy_memberships"].find_one({"membership_id": "m-other"})
    assert other["roles"] == ["admin"]


@pytest.mark.asyncio
async def test_role_change_does_not_rewrite_a_colliding_accounts_membership(db) -> None:
    """An alias of one account can be another account's primary `user_id`.

    Roster ids and Firebase uids are minted by different paths, so the
    demoted admin's `auth_uid` can equal a second account's `users.user_id`.
    Matching memberships by alias with an uncapped `update_many` flattens
    that second account's roles to the demoted role as well.
    """
    await _seed_admin_with_membership(db, user_id="u-staff", membership_user_id="shared-uid")
    await db["users"].insert_one(
        {
            "user_id": "shared-uid",
            "email": "other-admin@example.com",
            "display_name": "Other Admin",
            "role": "admin",
            "roles": ["admin"],
            "status": "active",
            "is_active": True,
            "academy_id": "academy-a",
        }
    )
    # `m-staff` is keyed by the demoted account's `auth_uid`; this row is the
    # other account's own membership, keyed by its primary `user_id` — the
    # same string.
    await db["academy_memberships"].insert_one(
        {
            "membership_id": "m-other-admin",
            "academy_id": "academy-a",
            "user_id": "shared-uid",
            "roles": ["admin"],
            "status": "active",
        }
    )
    repo = MongoUserRepository(db, default_academy_id="academy-a")

    # Both alias-matched rows are keyed by the shared id, which is the OTHER
    # account's primary `user_id`, so neither can be claimed. Previously the
    # demotion skipped both and reported success — leaving `u-staff`'s own row
    # at `admin`, which `LoadAuthClaims` still resolves through the same alias.
    # It now fails closed instead of reporting a demotion that never happened.
    with pytest.raises(RoleRevocationFailed):
        await repo.change_role(
            "u-staff",
            "parent",
            academy_id="academy-a",
            actor_id="admin-1",
            reason="offboarded",
        )

    bystander = await db["academy_memberships"].find_one({"membership_id": "m-other-admin"})
    assert bystander["roles"] == ["admin"]
    claims = await _claims_for(db, repo, "other-admin@example.com", academy_id="academy-a")
    assert claims.roles == ("admin",)


@pytest.mark.asyncio
async def test_role_change_reports_when_no_membership_row_matched(db, caplog) -> None:
    """A narrowing that reaches no membership row must be detectable.

    A row keyed outside every identity alias cannot be found from here — and
    cannot grant anything either, since `LoadAuthClaims` resolves through the
    same alias set. What is unacceptable is doing it silently: the operator
    is told the demotion happened, so the miss has to leave a trace.
    """
    await _seed_admin_with_membership(db, user_id="u-staff", membership_user_id="u-staff")
    await db["academy_memberships"].delete_one({"membership_id": "m-staff"})
    await db["academy_memberships"].insert_one(
        {
            "membership_id": "m-mis-keyed",
            "academy_id": "academy-a",
            "user_id": "roster-legacy-9",  # on neither the users doc nor the claims path
            "roles": ["admin"],
            "status": "active",
        }
    )
    repo = MongoUserRepository(db, default_academy_id="academy-a")

    with caplog.at_level(logging.WARNING, logger=user_repo_module.__name__):
        await repo.change_role(
            "u-staff",
            "parent",
            academy_id="academy-a",
            actor_id="admin-1",
            reason="offboarded",
        )

    assert [record.message for record in caplog.records] == [
        "role change matched no membership row to revoke"
    ]


class _LostMembershipWriteCollection:
    """Reports a membership write that matched nothing, without applying it."""

    def __init__(self, inner) -> None:
        self._inner = inner

    def __getattr__(self, name: str):
        return getattr(self._inner, name)

    async def update_many(self, *args, **kwargs):
        return SimpleNamespace(matched_count=0, modified_count=0)


class _LostMembershipWriteDb:
    def __init__(self, inner) -> None:
        self._inner = inner

    def __getitem__(self, name: str):
        collection = self._inner[name]
        if name == "academy_memberships":
            return _LostMembershipWriteCollection(collection)
        return collection


@pytest.mark.asyncio
async def test_role_change_aborts_when_the_revocation_write_is_lost(db) -> None:
    """A revocation that does not land fails the whole operation.

    The membership write is checked (`matched_count`) and runs *before* the
    directory write, so a lost revocation cannot leave the account listed as
    a parent, unaudited, and still holding live admin claims.
    """
    await _seed_admin_with_membership(db, user_id="u-staff", membership_user_id="u-staff")
    repo = MongoUserRepository(_LostMembershipWriteDb(db), default_academy_id="academy-a")

    with pytest.raises(RoleRevocationFailed):
        await repo.change_role(
            "u-staff",
            "parent",
            academy_id="academy-a",
            actor_id="admin-1",
            reason="offboarded",
        )

    directory = await db["users"].find_one({"user_id": "u-staff"})
    assert directory["roles"] == ["admin"]
    assert await db["audit_logs"].count_documents({}) == 0
    claims = await _claims_for(db, repo, "terminated-staff@example.com", academy_id="academy-a")
    assert claims.roles == ("admin",)


@pytest.mark.asyncio
async def test_role_change_fails_closed_when_the_only_row_is_alias_owned(db) -> None:
    """A demotion that cannot claim an alias-visible row must not report success.

    The staff account's membership row is keyed by its `auth_uid`, and that
    value is another account's primary `users.user_id`. The row is therefore
    skipped as foreign — rewriting it could flatten the other account's roles.

    But `LoadAuthClaims` resolves through the same alias set, so it still reads
    that row and keeps serving `admin`. Reporting the demotion as done would
    leave live admin claims behind an audit trail saying "parent", so the whole
    operation fails instead and asks a human to untangle the collision.
    """
    await _seed_admin_with_membership(db, user_id="u-staff", membership_user_id="shared-id")
    # Another account legitimately owns "shared-id" as its primary user_id.
    await db["users"].insert_one(
        {
            "user_id": "shared-id",
            "email": "other-account@example.com",
            "display_name": "Other Account",
            "role": "coach",
            "roles": ["coach"],
            "status": "active",
            "is_active": True,
            "academy_id": "academy-a",
        }
    )
    repo = MongoUserRepository(db, default_academy_id="academy-a")

    with pytest.raises(RoleRevocationFailed):
        await repo.change_role(
            "u-staff",
            "parent",
            academy_id="academy-a",
            actor_id="admin-1",
            reason="offboarded",
        )

    # Nothing was reported as done, and nothing was half-written.
    directory = await db["users"].find_one({"user_id": "u-staff"})
    assert directory["roles"] == ["admin"]
    assert await db["audit_logs"].count_documents({}) == 0
    # The other account's row is untouched — the skip did its job.
    row = await db["academy_memberships"].find_one({"membership_id": "m-staff"})
    assert row["roles"] == ["admin"]


@pytest.mark.asyncio
async def test_promotion_writes_the_directory_before_granting_the_membership(db) -> None:
    """A widening must never leave claims wider than the directory shows.

    Demotions revoke the membership first so a partial failure can only ever
    narrow access. A promotion has to run the other way round: granting the
    membership first and then failing the directory write would hand out live
    admin claims that the admin UI still renders as `parent` — fail-open, and
    invisible to whoever reads the directory.
    """
    await db["users"].insert_one(
        {
            "user_id": "u-parent",
            "auth_uid": "u-parent",
            "email": "promoted@example.com",
            "display_name": "Promoted Parent",
            "role": "parent",
            "roles": ["parent"],
            "status": "active",
            "is_active": True,
            "academy_id": "academy-a",
        }
    )
    await db["academy_memberships"].insert_one(
        {
            "membership_id": "m-parent",
            "academy_id": "academy-a",
            "user_id": "u-parent",
            "roles": ["parent"],
            "status": "active",
        }
    )
    repo = MongoUserRepository(db, default_academy_id="academy-a")

    order: list[str] = []
    real_replace = repo._replace_membership_roles
    real_update = repo.collection.find_one_and_update

    async def _tracked_replace(*args, **kwargs):
        order.append("membership")
        return await real_replace(*args, **kwargs)

    async def _tracked_update(*args, **kwargs):
        order.append("directory")
        return await real_update(*args, **kwargs)

    repo._replace_membership_roles = _tracked_replace  # type: ignore[method-assign]
    repo.collection.find_one_and_update = _tracked_update  # type: ignore[method-assign]
    try:
        await repo.change_role(
            "u-parent",
            "admin",
            academy_id="academy-a",
            actor_id="admin-1",
            reason="promoted to staff",
        )
    finally:
        repo.collection.find_one_and_update = real_update  # type: ignore[method-assign]

    assert order == ["directory", "membership"], (
        "a promotion must write the directory before granting the membership, "
        "so a partial failure cannot leave claims wider than the directory"
    )
    claims = await _claims_for(db, repo, "promoted@example.com", academy_id="academy-a")
    assert claims.roles == ("admin",)


@pytest.mark.asyncio
async def test_role_removal_mirrors_membership_keyed_by_an_identity_alias(db) -> None:
    """`remove_role` is the ONLY revocation the admin UI can perform.

    `change_role` — the endpoint the replacement path repairs — has no
    frontend caller; both admin surfaces use the additive endpoints, and
    `DELETE /admin/users/{id}/roles/{role}` lands here. So for exactly the
    population the replacement fix exists for (a membership row keyed by
    `auth_uid` rather than `users.user_id`), this is the path a real demotion
    takes. The previous exact-`user_id` `$pull` matched nothing while the
    directory, the audit row and the UI all reported the role removed, and
    `LoadAuthClaims` kept resolving through the alias and serving `admin`.
    """
    await _seed_admin_with_membership(db, user_id="roster-staff", membership_user_id="fb-staff")
    await db["users"].update_one(
        {"user_id": "roster-staff"}, {"$set": {"roles": ["admin", "parent"]}}
    )
    await db["academy_memberships"].update_one(
        {"membership_id": "m-staff"}, {"$set": {"roles": ["admin", "parent"]}}
    )
    repo = MongoUserRepository(db, default_academy_id="academy-a")

    await repo.remove_role(
        "roster-staff",
        "admin",
        academy_id="academy-a",
        actor_id="admin-1",
        reason="offboarded",
    )

    membership = await db["academy_memberships"].find_one({"membership_id": "m-staff"})
    assert membership["roles"] == ["parent"], "alias-keyed row must actually lose the role"


@pytest.mark.asyncio
async def test_role_removal_fails_closed_when_the_only_row_is_alias_owned(db) -> None:
    """A removal that cannot claim an alias-visible row must not report success.

    Same reasoning as the replacement path: the row is skipped as foreign
    (rewriting it could flatten another account's roles), but `LoadAuthClaims`
    resolves through the same alias set and keeps serving `admin`. Reporting
    the removal as done would leave live admin claims behind an audit trail
    saying otherwise.
    """
    await _seed_admin_with_membership(db, user_id="u-staff", membership_user_id="shared-id")
    await db["users"].update_one({"user_id": "u-staff"}, {"$set": {"roles": ["admin", "parent"]}})
    await db["users"].insert_one(
        {
            "user_id": "shared-id",
            "email": "other-account@example.com",
            "display_name": "Other Account",
            "role": "coach",
            "roles": ["coach"],
            "status": "active",
            "is_active": True,
            "academy_id": "academy-a",
        }
    )
    repo = MongoUserRepository(db, default_academy_id="academy-a")

    with pytest.raises(RoleRevocationFailed):
        await repo.remove_role(
            "u-staff",
            "admin",
            academy_id="academy-a",
            actor_id="admin-1",
            reason="offboarded",
        )

    # Nothing was reported as done, and nothing was half-written — the same
    # two assertions the replacement-path twin makes. Before the ordering fix
    # both of these failed: the directory `$set` had already landed, so the
    # account read as demoted while `LoadAuthClaims` (which resolves through
    # the same alias set) kept serving `admin`, and the audit insert after the
    # raise never ran, so nothing recorded it (issue #591).
    directory = await db["users"].find_one({"user_id": "u-staff"})
    assert directory["roles"] == ["admin", "parent"]
    assert await db["audit_logs"].count_documents({}) == 0
    # The other account's row is untouched — the skip did its job.
    row = await db["academy_memberships"].find_one({"membership_id": "m-staff"})
    assert row["roles"] == ["admin"]


@pytest.mark.asyncio
async def test_role_removal_revokes_the_membership_before_writing_the_directory(db) -> None:
    """A removal must narrow claims before it narrows the directory.

    `DELETE /admin/users/{id}/roles/{role}` is the only revocation the admin UI
    can reach. `_pull_membership_role` can raise — a foreign alias-matched row,
    or a revocation write that did not land — and nothing rolls a directory
    write back, so ordering is the entire safety property here: revoke first
    and a partial failure leaves access at what the actor asked for or less;
    write the directory first and it leaves live admin claims behind a
    directory that says `parent` (issue #591).

    Pinned as a call sequence rather than an end state, because the contract
    suite runs on mongomock and cannot demonstrate a torn write.
    """
    await _seed_admin_with_membership(db, user_id="u-staff", membership_user_id="u-staff")
    await db["users"].update_one({"user_id": "u-staff"}, {"$set": {"roles": ["admin", "parent"]}})
    await db["academy_memberships"].update_one(
        {"membership_id": "m-staff"}, {"$set": {"roles": ["admin", "parent"]}}
    )
    repo = MongoUserRepository(db, default_academy_id="academy-a")

    order: list[str] = []
    real_pull = repo._pull_membership_role
    real_update = repo.collection.find_one_and_update

    async def _tracked_pull(*args, **kwargs):
        order.append("membership")
        return await real_pull(*args, **kwargs)

    async def _tracked_update(*args, **kwargs):
        order.append("directory")
        return await real_update(*args, **kwargs)

    repo._pull_membership_role = _tracked_pull  # type: ignore[method-assign]
    repo.collection.find_one_and_update = _tracked_update  # type: ignore[method-assign]
    try:
        await repo.remove_role(
            "u-staff",
            "admin",
            academy_id="academy-a",
            actor_id="admin-1",
            reason="offboarded",
        )
    finally:
        repo.collection.find_one_and_update = real_update  # type: ignore[method-assign]

    assert order == ["membership", "directory"], (
        "a removal must revoke the membership before writing the directory, so a "
        "partial failure can only ever leave claims narrower than the directory"
    )
    claims = await _claims_for(db, repo, "terminated-staff@example.com", academy_id="academy-a")
    assert claims.roles == ("parent",)


@pytest.mark.asyncio
async def test_role_removal_aborts_when_the_revocation_write_is_lost(db) -> None:
    """A removal whose membership `$pull` did not land fails the operation.

    The removal twin of `test_role_change_aborts_when_the_revocation_write_is_lost`.
    Without it the `matched_count` check at the end of `_pull_membership_role`
    is vacuous on this path: neutering it to `if False:` left the whole suite
    green, so a lost revocation was reported as a completed demotion while the
    membership row — and therefore `claims.roles` — still said `admin`.
    """
    await _seed_admin_with_membership(db, user_id="u-staff", membership_user_id="u-staff")
    await db["users"].update_one({"user_id": "u-staff"}, {"$set": {"roles": ["admin", "parent"]}})
    await db["academy_memberships"].update_one(
        {"membership_id": "m-staff"}, {"$set": {"roles": ["admin", "parent"]}}
    )
    repo = MongoUserRepository(_LostMembershipWriteDb(db), default_academy_id="academy-a")

    with pytest.raises(RoleRevocationFailed):
        await repo.remove_role(
            "u-staff",
            "admin",
            academy_id="academy-a",
            actor_id="admin-1",
            reason="offboarded",
        )

    directory = await db["users"].find_one({"user_id": "u-staff"})
    assert directory["roles"] == ["admin", "parent"]
    assert await db["audit_logs"].count_documents({}) == 0
    claims = await _claims_for(db, repo, "terminated-staff@example.com", academy_id="academy-a")
    assert claims.roles == ("admin", "parent")


@pytest.mark.asyncio
async def test_role_removal_reports_when_no_membership_row_matched(db, caplog) -> None:
    """No reachable row is not a silent success.

    "No membership row at all" and "row keyed outside every alias" are
    indistinguishable from here and neither can keep a grant alive, so this
    does not raise — but it must be visible in ops rather than no-opping
    quietly, exactly like the replacement path's narrowing warning.
    """
    await db["users"].insert_one(
        {
            "user_id": "u-orphan",
            "email": "orphan@example.com",
            "display_name": "Orphan Staff",
            "role": "admin",
            "roles": ["admin", "parent"],
            "status": "active",
            "is_active": True,
            "academy_id": "academy-a",
        }
    )
    repo = MongoUserRepository(db, default_academy_id="academy-a")

    with caplog.at_level(logging.WARNING):
        await repo.remove_role(
            "u-orphan",
            "admin",
            academy_id="academy-a",
            actor_id="admin-1",
            reason="offboarded",
        )

    assert "role removal matched no membership row to revoke" in caplog.text


@pytest.mark.asyncio
async def test_user_edit_audit_row_carries_the_actor_roles(db, monkeypatch) -> None:
    """X3: "which non-owner changed an owner's email" must be answerable from
    the audit row itself, not from memberships as they are today."""
    from backend.v2.contexts.identity.application.use_cases.admin_directory import (
        UpdateAdminUserCommand,
    )

    monkeypatch.setattr(user_repo_module, "get_firebase_admin_adapter", _RecordingFirebase)
    await _seed_editable_parent(db)
    repo = MongoUserRepository(db, default_academy_id="academy-b")

    await repo.update_admin_user(
        "roster-parent-9",
        UpdateAdminUserCommand(
            display_name="Parent Renamed",
            actor_id="admin-1",
            actor_roles=("admin",),
            reason="name fix",
        ),
        academy_id="academy-b",
    )

    row = await db["audit_logs"].find_one({"action": "user.edited"})
    assert row["actor_id"] == "admin-1"
    assert row["metadata"] == {"actor_roles": ["admin"]}


@pytest.mark.asyncio
async def test_governance_audit_records_both_sides_roles(db) -> None:
    from backend.v2.contexts.identity.infrastructure.mongo_user_governance_audit import (
        MongoUserGovernanceAudit,
    )

    await MongoUserGovernanceAudit(db).record(
        academy_id="academy-b",
        actor_id="admin-1",
        actor_roles=("admin",),
        action="user.change_denied",
        target_id="owner-1",
        target_roles=("owner", "admin"),
        reason="takeover",
        detail={"attempted": "edit:email"},
    )

    row = await db["audit_logs"].find_one({"action": "user.change_denied"})
    assert row["academy_id"] == "academy-b"
    assert row["entity_type"] == "user"
    assert row["entity_id"] == "owner-1"
    assert row["metadata"] == {
        "actor_roles": ["admin"],
        "target_roles": ["owner", "admin"],
        "attempted": "edit:email",
    }


@pytest.mark.asyncio
async def test_admin_detail_carries_the_membership_roles(db) -> None:
    """X3 review: the rank check needs the roles auth actually grants, which
    live on the membership, not only the directory doc's `roles`."""
    await _seed_editable_parent(db)
    await db["academy_memberships"].update_one(
        {"user_id": "fb-uid-9"}, {"$set": {"roles": ["parent", "owner"]}}
    )
    repo = MongoUserRepository(db, default_academy_id="academy-b")

    detail = await repo.get_admin_user("roster-parent-9", academy_id="academy-b")

    assert detail is not None
    assert "owner" not in detail.roles
    assert detail.membership_roles == ("parent", "owner")


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["scheduled", "running"])
async def test_an_academy_admin_cannot_restore_a_pending_self_deletion(
    db, monkeypatch, status
) -> None:
    """Support-only restore (PR #1115): the person's request covers every
    academy, so an academy's Enable is refused before any write, in both."""
    from backend.v2.contexts.identity.application.use_cases.admin_directory import (
        UpdateAdminUserCommand,
    )
    from backend.v2.contexts.identity.domain.errors import AccountDeletionPending

    class _Firebase:
        async def set_user_disabled(self, uid: str, disabled: bool) -> None:
            raise AssertionError("a refused restore must not touch Firebase")

    monkeypatch.setattr(user_repo_module, "get_firebase_admin_adapter", lambda: _Firebase())
    await _seed_editable_parent(db)
    await db["users"].update_one({"user_id": "roster-parent-9"}, {"$set": {"status": "disabled"}})
    await db["users"].insert_one(
        {
            "user_id": "fb-uid-9",
            "academy_id": "academy-a",
            "email": "parent@example.com",
            "status": "disabled",
            "role": "parent",
        }
    )
    await db["academy_memberships"].update_one(
        {"user_id": "fb-uid-9"}, {"$set": {"status": "removed"}}
    )
    await db["academy_memberships"].insert_one(
        {"academy_id": "academy-a", "user_id": "fb-uid-9", "roles": ["parent"], "status": "removed"}
    )
    request_row = {
        "request_id": "r-9",
        "user_id": "roster-parent-9",
        "status": status,
        "aliases": ["roster-parent-9", "fb-uid-9"],
        "academy_ids": ["academy-a", "academy-b"],
    }
    await db["account_deletion_requests"].insert_one(dict(request_row))

    for academy_id, user_id in (("academy-b", "roster-parent-9"), ("academy-a", "fb-uid-9")):
        repo = MongoUserRepository(db, default_academy_id=academy_id)
        with pytest.raises(AccountDeletionPending):
            await repo.update_admin_user(
                user_id,
                UpdateAdminUserCommand(status="active", actor_id="admin-1", reason="asked us"),
                academy_id=academy_id,
            )

    assert {d["status"] async for d in db["users"].find({})} == {"disabled"}
    assert {d["status"] async for d in db["academy_memberships"].find({})} == {"removed"}
    row = await db["account_deletion_requests"].find_one({"request_id": "r-9"}, {"_id": 0})
    assert row == request_row
    assert await db["audit_logs"].count_documents({}) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("door", ["parent_login", "student_login"])
async def test_an_academy_login_invite_cannot_restore_a_pending_self_deletion(
    db, monkeypatch, door
) -> None:
    """Support-only restore (PR #1115): the Billing Setup login invite and the
    student login both upsert the membership as 'active', so they are refused
    before Firebase or any write while the person's deletion is pending."""
    from backend.v2.contexts.identity.domain.errors import AccountDeletionPending

    class _Firebase:
        async def ensure_user(self, **kwargs):
            raise AssertionError("a refused invite must not touch Firebase")

    monkeypatch.setattr(user_repo_module, "get_firebase_admin_adapter", lambda: _Firebase())
    await _seed_editable_parent(db)
    await db["academy_memberships"].update_one(
        {"user_id": "fb-uid-9"},
        {"$set": {"status": "removed", "status_before_deletion": "active"}},
    )
    await db["account_deletion_requests"].insert_one(
        {
            "request_id": "r-9",
            "user_id": "roster-parent-9",
            "status": "scheduled",
            "aliases": ["roster-parent-9", "fb-uid-9"],
            "academy_ids": ["academy-b"],
        }
    )
    repo = MongoUserRepository(db, default_academy_id="academy-b")

    with pytest.raises(AccountDeletionPending):
        if door == "parent_login":
            await repo.ensure_parent_login(
                parent_id="roster-parent-9",
                email="parent@example.com",
                display_name="Parent Nine",
                academy_id="academy-b",
                actor_id="admin-1",
            )
        else:
            await repo.ensure_student_login(
                student_id="s-9",
                email="parent@example.com",
                display_name="Parent Nine",
                academy_id="academy-b",
                actor_id="admin-1",
            )

    row = await db["academy_memberships"].find_one({"user_id": "fb-uid-9"}, {"_id": 0})
    assert row["status"] == "removed" and row["status_before_deletion"] == "active"
    assert "login_invite_pending" not in row
    assert await db["audit_logs"].count_documents({}) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("door", ["parent_login", "student_login"])
async def test_a_login_invite_is_refused_when_firebase_returns_a_pending_deletion_uid(
    db, monkeypatch, door
) -> None:
    """Firebase matches by email, so it can return a uid no Mongo doc links to
    this email. That uid's pending deletion must still block the invite."""
    from backend.v2.contexts.identity.domain.errors import AccountDeletionPending

    class _Firebase:
        async def ensure_user(self, **kwargs):
            return "fb-pending", False

    monkeypatch.setattr(user_repo_module, "get_firebase_admin_adapter", lambda: _Firebase())
    await db["account_deletion_requests"].insert_one(
        {
            "request_id": "r-10",
            "user_id": "fb-pending",
            "status": "scheduled",
            "aliases": ["fb-pending"],
            "academy_ids": ["academy-a"],
        }
    )
    repo = MongoUserRepository(db, default_academy_id="academy-b")

    with pytest.raises(AccountDeletionPending):
        if door == "parent_login":
            await repo.ensure_parent_login(
                parent_id="roster-new",
                email="moved@example.com",
                display_name="Moved Parent",
                academy_id="academy-b",
                actor_id="admin-1",
            )
        else:
            await repo.ensure_student_login(
                student_id="s-10",
                email="moved@example.com",
                display_name="Moved Student",
                academy_id="academy-b",
                actor_id="admin-1",
            )

    assert await db["academy_memberships"].count_documents({"user_id": "fb-pending"}) == 0
    assert await db["users"].count_documents({"firebase_uid": "fb-pending"}) == 0


# ---------------------------------------------------------------------------
# A later sign-up never overwrites a real parent name (real Mongo)
# ---------------------------------------------------------------------------


async def _seed_named_parent(real_db, display_name: str) -> None:
    await real_db["users"].insert_one(
        {
            "user_id": "roster-parent-7",
            "email": "seven@example.com",
            "normalized_email": "seven@example.com",
            "display_name": display_name,
            "role": "parent",
            "roles": ["parent"],
            "status": "active",
            "academy_id": "academy-b",
        }
    )


@pytest.mark.asyncio
async def test_sign_up_keeps_a_real_roster_name(real_db) -> None:
    await _seed_named_parent(real_db, "Priya Raman")
    repo = MongoUserRepository(real_db, default_academy_id="academy-b")

    user = await repo.ensure_parent_user(
        email="seven@example.com",
        display_name="seven@example.com",
        firebase_uid="fb-seven",
        academy_id="academy-b",
    )

    stored = await real_db["users"].find_one({"user_id": "roster-parent-7"})
    assert stored["display_name"] == "Priya Raman"
    assert user.display_name == "Priya Raman"
    assert stored["firebase_uid"] == "fb-seven"


@pytest.mark.parametrize("stored_name", ["", "  ", "SEVEN@example.com"])
@pytest.mark.asyncio
async def test_sign_up_fills_a_blank_or_email_only_name(real_db, stored_name: str) -> None:
    await _seed_named_parent(real_db, stored_name)
    repo = MongoUserRepository(real_db, default_academy_id="academy-b")

    await repo.ensure_parent_user(
        email="seven@example.com",
        display_name="Priya Raman",
        firebase_uid="fb-seven",
        academy_id="academy-b",
    )

    stored = await real_db["users"].find_one({"user_id": "roster-parent-7"})
    assert stored["display_name"] == "Priya Raman"


@pytest.mark.asyncio
async def test_sign_up_fills_a_name_the_doc_never_had(real_db) -> None:
    # The compare-and-set filter must still match a doc with no display_name key.
    await _seed_named_parent(real_db, "")
    await real_db["users"].update_one(
        {"user_id": "roster-parent-7"}, {"$unset": {"display_name": ""}}
    )
    repo = MongoUserRepository(real_db, default_academy_id="academy-b")

    user = await repo.ensure_parent_user(
        email="seven@example.com",
        display_name="Priya Raman",
        firebase_uid="fb-seven",
        academy_id="academy-b",
    )

    assert user.display_name == "Priya Raman"
