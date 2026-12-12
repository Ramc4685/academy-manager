"""A users row whose name is just the email reads as "no name"."""

from __future__ import annotations

from backend.v2.contexts.identity.domain.identity_aliases import parent_alias_set


def test_email_only_name_reads_as_missing() -> None:
    alias = parent_alias_set(
        {"user_id": "u1", "email": "Pat@Example.com", "display_name": "pat@example.com"}
    )
    assert alias.display_name is None


def test_real_name_is_kept() -> None:
    alias = parent_alias_set({"user_id": "u1", "email": "pat@example.com", "name": "Pat Lee"})
    assert alias.display_name == "Pat Lee"
