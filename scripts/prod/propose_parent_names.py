#!/usr/bin/env python3
"""Propose — and, only when explicitly told to, write — real names for parent
accounts whose stored name is blank or just their login email.

Read-only by default: it prints a summary and writes a CSV of proposals to
``--out``, which must sit outside the repository (the CSV holds parent PII and
is never committed).

Candidate names, best source first:

1. ``registration_form`` — ``onboarding_applications.parent_profile`` first + last name
2. ``waiver``            — ``waiver_signatures.signer_name``
3. ``guardian``          — ``students.parent_name`` / ``guardian_name`` where the
                           row's ``parent_email`` is the account's email
4. ``import``            — ``import_batches.rows[].parent_name``
5. ``guardian_unverified`` — the same roster names without that email match
6. ``family_contact``    — ``family_contacts.name``, only the account holder's own row
7. ``firebase``          — Firebase ``displayName`` (only with ``--firebase``)

Parents are found as the family index finds them: roster refs and active
parent memberships, resolved over every id alias.

Stripe is deliberately not a source.

``--apply`` writes a name only when every candidate from the first three
sources is a full name (two or more words) and they all agree, and only while
the stored name is still blank or the email. Writes go through
``MongoUserRepository.update_admin_user``, the same path as the staff edit,
which cleans the name and writes a ``user.edited`` audit row.

    # read-only proposal against a copy/staging restore
    scripts/prod/propose_parent_names.py --mongo-url mongodb://127.0.0.1:27017 \
        --db-name academy_manager_saas_staging --academy-id blno --out /tmp/names.csv

    # after review, apply the unambiguous ones
    scripts/prod/propose_parent_names.py ... --apply --i-know-this-is-production
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import os
import sys
from dataclasses import dataclass
from typing import Any

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from backend.v2.contexts.identity.domain.parent_name import (  # noqa: E402
    clean_parent_name,
    real_parent_name,
)

#: Source rank: lower is better. The first three are trusted for --apply.
SOURCE_RANK = {
    "registration_form": 0,
    "waiver": 1,
    "guardian": 2,
    "import": 3,
    "guardian_unverified": 4,
    "family_contact": 5,
    "firebase": 6,
}
APPLY_SOURCES = frozenset({"registration_form", "waiver", "guardian"})
ACTOR_ID = "script:propose_parent_names"
REASON = "Corrected parent name"
_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "mongo"})


@dataclass(frozen=True)
class Candidate:
    source: str
    name: str


@dataclass(frozen=True)
class Proposal:
    name: str | None
    apply_eligible: bool
    why: str


def is_full_name(name: str) -> bool:
    return len(name.split()) >= 2


def propose(candidates: list[Candidate], email: str) -> Proposal:
    """Pick the best name and say whether it is safe to write unattended."""
    usable = sorted(
        {
            Candidate(c.source, n)
            for c in candidates
            if (n := real_parent_name(c.name, email)) and "@" not in n
        },
        key=lambda c: (SOURCE_RANK[c.source], c.name.casefold()),
    )
    if not usable:
        return Proposal(None, False, "no candidate")
    best = usable[0]
    trusted = [c for c in usable if c.source in APPLY_SOURCES]
    if not trusted:
        return Proposal(best.name, False, f"only {best.source}")
    if not all(is_full_name(c.name) for c in trusted):
        return Proposal(best.name, False, "trusted source is not a full name")
    if len({c.name.casefold() for c in trusted}) > 1:
        return Proposal(best.name, False, "trusted sources disagree")
    return Proposal(best.name, True, best.source)


def name_is_missing(stored: object, email: object) -> bool:
    """The apply guard: only a blank or email-as-name may be replaced."""
    return real_parent_name(stored, email) == ""


def _stored_name(user: dict[str, Any]) -> object:
    # Readers fall back to the legacy `name` field (MongoUserRepository._to_domain).
    return user.get("display_name") or user.get("name")


def _aliases(user: dict[str, Any]) -> set[str]:
    keys = ("user_id", "auth_uid", "firebase_uid", "_id")
    return {str(user[k]) for k in keys if user.get(k)}


def _host_is_local(mongo_url: str) -> bool:
    import urllib.parse

    parsed = urllib.parse.urlparse(mongo_url)
    hosts = [
        p.strip().split(":", 1)[0].strip("[]").lower()
        for p in parsed.netloc.rsplit("@", 1)[-1].split(",")
    ]
    return parsed.scheme == "mongodb" and bool(hosts) and all(h in _LOCAL_HOSTS for h in hosts)


_ENDED_MEMBERSHIP_STATUSES = ["removed", "suspended"]


async def _missing_name_parents(db: Any, academy_id: str) -> list[dict[str, Any]]:
    """This academy's parents, found the way the family index finds them.

    ``users.academy_id`` is only the academy an account was created in, so a
    parent who joined from another academy is reached through roster refs and
    active parent memberships, resolved over every id alias.
    """
    refs: set[str] = set()
    async for stu in db["students"].find({"academy_id": academy_id, "is_deleted": {"$ne": True}}):
        refs.update(str(r) for r in (stu.get("parent_id"), stu.get("parent_user_id")) if r)
    async for m in db["academy_memberships"].find(
        {
            "academy_id": academy_id,
            "roles": "parent",
            "status": {"$nin": _ENDED_MEMBERSHIP_STATUSES},
        }
    ):
        if m.get("user_id"):
            refs.add(str(m["user_id"]))
    from bson import ObjectId

    ids: list[object] = [*refs, *(ObjectId(r) for r in refs if ObjectId.is_valid(r))]
    query = {
        "$or": [
            {"user_id": {"$in": list(refs)}},
            {"auth_uid": {"$in": list(refs)}},
            {"firebase_uid": {"$in": list(refs)}},
            {"_id": {"$in": ids}},
            {"academy_id": academy_id, "$or": [{"roles": "parent"}, {"role": "parent"}]},
        ]
    }
    users = {str(u["_id"]): u async for u in db["users"].find(query)}
    return [u for u in users.values() if name_is_missing(_stored_name(u), u.get("email"))]


def _same_email(left: object, right: object) -> bool:
    return bool(left) and str(left).strip().casefold() == str(right or "").strip().casefold()


async def _collect(
    db: Any, academy_id: str, owner_of: dict[str, str], email_of: dict[str, str]
) -> dict[str, list[Candidate]]:
    """Every candidate name, keyed by the canonical user id it belongs to."""
    found: dict[str, list[Candidate]] = {}

    def account_email(alias: object) -> str:
        return email_of.get(owner_of.get(str(alias or ""), ""), "")

    def add(alias: object, source: str, name: object) -> None:
        owner = owner_of.get(str(alias or ""))
        cleaned = clean_parent_name(name)
        if owner and cleaned:
            found.setdefault(owner, []).append(Candidate(source, cleaned))

    scope = {"academy_id": academy_id}
    async for app in db["onboarding_applications"].find(scope):
        profile = app.get("parent_profile") or {}
        full = f"{profile.get('first_name') or ''} {profile.get('last_name') or ''}"
        add(app.get("parent_user_id"), "registration_form", full)
    async for sig in db["waiver_signatures"].find(scope):
        add(sig.get("parent_id") or sig.get("parent_user_id"), "waiver", sig.get("signer_name"))
    async for stu in db["students"].find(scope):
        for alias in (stu.get("parent_id"), stu.get("parent_user_id")):
            # The roster name may be the other parent: trust it only when the
            # roster's parent email is this account's.
            source = (
                "guardian"
                if _same_email(stu.get("parent_email"), account_email(alias))
                else "guardian_unverified"
            )
            add(alias, source, stu.get("parent_name"))
            add(alias, source, stu.get("guardian_name"))
    async for batch in db["import_batches"].find(scope):
        for row in batch.get("rows") or ():
            for alias in (row.get("family_id"), row.get("new_family_id")):
                add(alias, "import", row.get("parent_name"))
    async for contact in db["family_contacts"].find({**scope, "relationship": "parent"}):
        # Contacts are other adults on the family; only the account holder counts.
        if _same_email(contact.get("email"), account_email(contact.get("parent_id"))):
            add(contact.get("parent_id"), "family_contact", contact.get("name"))
    return found


def _firebase_names(uids: list[str]) -> dict[str, str]:
    import firebase_admin
    from firebase_admin import auth

    if not firebase_admin._apps:
        firebase_admin.initialize_app()
    names: dict[str, str] = {}
    for uid in uids:
        try:
            names[uid] = auth.get_user(uid).display_name or ""
        except auth.UserNotFoundError:
            continue
    return names


def _write_csv(path: str, rows: list[dict[str, str]]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]) if rows else ["user_id"])
        writer.writeheader()
        writer.writerows(rows)


async def main_async(args: argparse.Namespace) -> int:
    from motor.motor_asyncio import AsyncIOMotorClient

    client = AsyncIOMotorClient(args.mongo_url)
    db = client[args.db_name]
    print(f"Mongo : {args.mongo_url.rsplit('@', 1)[-1]}")
    print(f"DB    : {args.db_name}   academy: {args.academy_id}")
    print(f"Mode  : {'APPLY (writes)' if args.apply else 'READ-ONLY proposal'}")
    try:
        await run(db, args)
    finally:
        client.close()
    return 0


async def run(db: Any, args: argparse.Namespace) -> list[dict[str, str]]:
    """Scan, write the CSV, and with ``args.apply`` write eligible names."""
    parents = await _missing_name_parents(db, args.academy_id)
    owner_of = {alias: str(p["_id"]) for p in parents for alias in _aliases(p)}
    email_of = {str(p["_id"]): str(p.get("email") or "") for p in parents}
    candidates = await _collect(db, args.academy_id, owner_of, email_of)
    if args.firebase:
        uids = [
            str(p.get("firebase_uid") or p.get("auth_uid"))
            for p in parents
            if p.get("firebase_uid") or p.get("auth_uid")
        ]
        for uid, name in _firebase_names(uids).items():
            if owner_of.get(uid) and clean_parent_name(name):
                candidates.setdefault(owner_of[uid], []).append(
                    Candidate("firebase", clean_parent_name(name))
                )

    rows = []
    for p in parents:
        pid = str(p["_id"])
        cands = candidates.get(pid, [])
        prop = propose(cands, str(p.get("email") or ""))
        rows.append(
            {
                "user_id": pid,
                "email": p.get("email") or "",
                "stored_name": str(_stored_name(p) or ""),
                "proposed_name": prop.name or "",
                "apply_eligible": "yes" if prop.apply_eligible else "no",
                "why": prop.why,
                "candidates": "; ".join(
                    f"{c.source}={c.name}"
                    for c in sorted(set(cands), key=lambda c: SOURCE_RANK[c.source])
                ),
            }
        )
    _write_csv(args.out, rows)

    eligible = [r for r in rows if r["apply_eligible"] == "yes"]
    print(f"\nParents with no real name : {len(rows)}")
    print(f"Apply-eligible proposals  : {len(eligible)}")
    print(f"Left for a human          : {len(rows) - len(eligible)}")
    print(f"CSV                       : {args.out}")

    if args.apply:
        from backend.v2.contexts.identity.application.use_cases.admin_directory import (
            UpdateAdminUserCommand,
        )
        from backend.v2.contexts.identity.infrastructure.mongo_user_repo import (
            MongoUserRepository,
        )

        repo = MongoUserRepository(db, default_academy_id=args.academy_id)
        by_id = {str(p["_id"]): p for p in parents}
        written = 0
        for row in eligible:
            # Re-read right before writing: a name typed since the scan wins.
            fresh = await db["users"].find_one({"_id": by_id[row["user_id"]]["_id"]})
            if fresh is None or not name_is_missing(_stored_name(fresh), fresh.get("email")):
                print(f"  SKIP {row['user_id']}: name set since the scan")
                continue
            # shortcut: re-read then write is not compare-and-set; a staff edit in
            # the gap is lost. Fine for a one-off supervised run.
            updated = await repo.update_admin_user(
                row["user_id"],
                UpdateAdminUserCommand(
                    display_name=row["proposed_name"], actor_id=ACTOR_ID, reason=REASON
                ),
                # The users doc lives under its home academy, not always this one.
                academy_id=str(fresh.get("academy_id") or args.academy_id),
            )
            if updated is None:
                print(f"  SKIP {row['user_id']}: edit found no user")
                continue
            written += 1
        print(f"\nWrote {written} name(s) through the audited admin edit.")
    else:
        print("\nNothing was written. Re-run with --apply to write the eligible names.")
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--mongo-url", default=os.environ.get("MONGO_URL", "mongodb://127.0.0.1:27017")
    )
    parser.add_argument("--db-name", default=os.environ.get("DB_NAME", "academy_manager_local"))
    parser.add_argument("--academy-id", required=True)
    parser.add_argument("--out", required=True, help="CSV path; must be outside the repository")
    parser.add_argument("--firebase", action="store_true", help="also read Firebase displayName")
    parser.add_argument(
        "--apply", action="store_true", help="write eligible names (default: report)"
    )
    parser.add_argument(
        "--i-know-this-is-production",
        action="store_true",
        help="required with --apply when the Mongo URL is not loopback",
    )
    args = parser.parse_args()

    out = os.path.realpath(args.out)
    if out == os.path.realpath(_REPO_ROOT) or out.startswith(os.path.realpath(_REPO_ROOT) + os.sep):
        raise SystemExit("REFUSING: --out is inside the repository; the CSV holds parent PII.")
    if args.apply and not _host_is_local(args.mongo_url) and not args.i_know_this_is_production:
        raise SystemExit(
            "REFUSING: --apply against a non-local Mongo URL also requires "
            "--i-know-this-is-production. Take a backup first."
        )
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    raise SystemExit(main())
