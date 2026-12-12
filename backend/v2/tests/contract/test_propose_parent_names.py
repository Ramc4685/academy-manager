"""scripts/prod/propose_parent_names.py: ranking, and an apply that never
overwrites a real name."""

from __future__ import annotations

import argparse
import csv
import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

_SCRIPT = Path(__file__).resolve().parents[4] / "scripts" / "prod" / "propose_parent_names.py"
_spec = importlib.util.spec_from_file_location("propose_parent_names", _SCRIPT)
assert _spec is not None and _spec.loader is not None
names = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = names
_spec.loader.exec_module(names)

C = names.Candidate
A = "academy-a"


def test_registration_form_outranks_every_other_source() -> None:
    proposal = names.propose(
        [C("import", "Pat P"), C("waiver", "Pat Parent"), C("registration_form", "Pat Parent")],
        "pat@example.com",
    )
    assert (proposal.name, proposal.apply_eligible, proposal.why) == (
        "Pat Parent",
        True,
        "registration_form",
    )


def test_trusted_sources_that_disagree_are_left_for_a_human() -> None:
    proposal = names.propose(
        [C("waiver", "Pat Parent"), C("guardian", "Sam Parent")], "pat@example.com"
    )
    assert proposal.name == "Pat Parent"
    assert not proposal.apply_eligible
    assert proposal.why == "trusted sources disagree"


def test_a_first_name_alone_or_a_weak_source_is_never_eligible() -> None:
    assert not names.propose([C("guardian", "Pat")], "p@example.com").apply_eligible
    weak = names.propose([C("family_contact", "Pat Parent")], "p@example.com")
    assert (weak.name, weak.apply_eligible) == ("Pat Parent", False)


def test_email_shaped_candidates_are_not_names() -> None:
    proposal = names.propose(
        [C("guardian", "pat@example.com"), C("import", "other@example.com")], "pat@example.com"
    )
    assert proposal.name is None


def test_apply_guard_only_replaces_a_blank_or_email_name() -> None:
    assert names.name_is_missing("", "pat@example.com")
    assert names.name_is_missing(None, "pat@example.com")
    assert names.name_is_missing("PAT@example.com", "pat@example.com")
    assert not names.name_is_missing("Pat Parent", "pat@example.com")


def _parent(user_id: str, email: str, display_name: str | None) -> dict[str, Any]:
    return {
        "user_id": user_id,
        "email": email,
        "normalized_email": email,
        "display_name": display_name,
        "role": "parent",
        "roles": ["parent"],
        "status": "active",
        "academy_id": A,
    }


@pytest.mark.asyncio
async def test_apply_writes_eligible_names_and_never_overwrites_a_real_one(
    db: Any, tmp_path: Path
) -> None:
    await db["users"].insert_many(
        [
            _parent("u-email", "one@example.com", "one@example.com"),
            _parent("u-blank", "two@example.com", ""),
            _parent("u-real", "three@example.com", "Real Name"),
            _parent("u-weak", "four@example.com", "four@example.com"),
            # A real name kept only in the legacy `name` field is still a name.
            {**_parent("u-legacy", "six@example.com", None), "name": "Lee Legacy"},
            # Another academy's parent is out of scope.
            {**_parent("u-other", "five@example.com", ""), "academy_id": "academy-b"},
        ]
    )
    await db["onboarding_applications"].insert_one(
        {
            "academy_id": A,
            "parent_user_id": "u-email",
            "parent_profile": {"first_name": "Alex", "last_name": "One"},
        }
    )
    await db["waiver_signatures"].insert_one(
        {"academy_id": A, "parent_user_id": "u-blank", "signer_name": "Blair Two"}
    )
    await db["students"].insert_many(
        [
            {"academy_id": A, "parent_user_id": "u-real", "parent_name": "Someone Else"},
            {"academy_id": "academy-b", "parent_user_id": "u-other", "parent_name": "Out Of"},
        ]
    )
    await db["waiver_signatures"].insert_one(
        {"academy_id": A, "parent_user_id": "u-legacy", "signer_name": "Other Person"}
    )
    await db["family_contacts"].insert_one(
        {"academy_id": A, "parent_id": "u-weak", "relationship": "parent", "name": "Dee Four"}
    )

    out = tmp_path / "names.csv"
    args = argparse.Namespace(academy_id=A, out=str(out), apply=True, firebase=False)
    rows = await names.run(db, args)

    users = {u["user_id"]: u async for u in db["users"].find({})}
    # u-real already has a name and u-other is another academy: neither is proposed.
    assert {r["email"] for r in rows} == {"one@example.com", "two@example.com", "four@example.com"}
    assert users["u-email"]["display_name"] == "Alex One"
    assert users["u-blank"]["display_name"] == "Blair Two"
    assert users["u-real"]["display_name"] == "Real Name"
    assert users["u-legacy"]["display_name"] is None
    assert users["u-weak"]["display_name"] == "four@example.com"
    assert users["u-other"]["display_name"] == ""
    audits = [a async for a in db["audit_logs"].find({"action": "user.edited"})]
    assert len(audits) == 2
    assert {a["actor_id"] for a in audits} == {names.ACTOR_ID}
    with out.open(encoding="utf-8") as handle:
        assert len(list(csv.DictReader(handle))) == 3


@pytest.mark.asyncio
async def test_a_parent_from_another_home_academy_is_found_and_named(
    db: Any, tmp_path: Path
) -> None:
    # Account created at academy-b, now an active parent member of A.
    await db["users"].insert_one({**_parent("u-moved", "m@example.com", ""), "academy_id": "b"})
    await db["academy_memberships"].insert_one(
        {"academy_id": A, "user_id": "u-moved", "roles": ["parent"], "status": "active"}
    )
    # Waiver rows may key the parent as parent_id.
    await db["waiver_signatures"].insert_one(
        {"academy_id": A, "parent_id": "u-moved", "signer_name": "Morgan Moved"}
    )
    args = argparse.Namespace(academy_id=A, out=str(tmp_path / "n.csv"), apply=True, firebase=False)
    await names.run(db, args)
    user = await db["users"].find_one({"user_id": "u-moved"})
    assert user is not None and user["display_name"] == "Morgan Moved"


@pytest.mark.asyncio
async def test_a_roster_name_is_trusted_only_when_the_roster_email_is_the_account(
    db: Any, tmp_path: Path
) -> None:
    await db["users"].insert_many(
        [_parent("u-dad", "dad@example.com", ""), _parent("u-mum", "mum@example.com", "")]
    )
    await db["students"].insert_many(
        [
            # Dad's account, but the roster names Mum: never written.
            {
                "academy_id": A,
                "parent_user_id": "u-dad",
                "parent_name": "Mum Smith",
                "parent_email": "mum@example.com",
            },
            {
                "academy_id": A,
                "parent_user_id": "u-mum",
                "parent_name": "Mum Smith",
                "parent_email": "MUM@example.com",
            },
        ]
    )
    await db["family_contacts"].insert_one(
        {
            "academy_id": A,
            "parent_id": "u-dad",
            "relationship": "parent",
            "name": "Mum Smith",
            "email": "mum@example.com",
        }
    )
    args = argparse.Namespace(academy_id=A, out=str(tmp_path / "n.csv"), apply=True, firebase=False)
    rows = {r["email"]: r for r in await names.run(db, args)}
    assert rows["dad@example.com"]["apply_eligible"] == "no"
    assert "family_contact" not in rows["dad@example.com"]["candidates"]
    users = {u["user_id"]: u async for u in db["users"].find({})}
    assert users["u-dad"]["display_name"] == ""
    assert users["u-mum"]["display_name"] == "Mum Smith"


@pytest.mark.asyncio
async def test_dry_run_writes_nothing(db: Any, tmp_path: Path) -> None:
    await db["users"].insert_one(_parent("u-email", "one@example.com", "one@example.com"))
    await db["waiver_signatures"].insert_one(
        {"academy_id": A, "parent_user_id": "u-email", "signer_name": "Alex One"}
    )
    args = argparse.Namespace(
        academy_id=A, out=str(tmp_path / "n.csv"), apply=False, firebase=False
    )
    rows = await names.run(db, args)
    assert [(r["proposed_name"], r["apply_eligible"]) for r in rows] == [("Alex One", "yes")]
    user = await db["users"].find_one({"user_id": "u-email"})
    assert user is not None and user["display_name"] == "one@example.com"
