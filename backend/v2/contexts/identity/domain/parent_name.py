"""One rule for a parent's display name, shared by every write path.

A stored name equal to the login email is the old "no name given" fallback,
not a real name: readers treat it as missing and writers may replace it.
"""

from __future__ import annotations

import unicodedata

#: Upper bound for a parent name; longer input is truncated.
MAX_PARENT_NAME = 120

#: Unicode control (Cc) and format (Cf) characters: NUL, ESC, zero-width
#: joiners, bidi overrides. None belong in a name a staff screen renders.
_DROPPED_CATEGORIES = frozenset({"Cc", "Cf"})


def clean_parent_name(value: object) -> str:
    """A client-influenced name, cleaned and bounded; "" if unusable.

    Whitespace becomes single spaces, control/format characters are dropped,
    length is capped at ``MAX_PARENT_NAME``.
    """
    if not isinstance(value, str):
        return ""
    visible = "".join(
        " " if ch.isspace() else ch
        for ch in value
        if ch.isspace() or unicodedata.category(ch) not in _DROPPED_CATEGORIES
    )
    return " ".join(visible.split())[:MAX_PARENT_NAME].strip()


def real_parent_name(value: object, email: object) -> str:
    """The cleaned name, or "" when it is blank or just the email again."""
    name = clean_parent_name(value)
    if isinstance(email, str) and name.casefold() == email.strip().casefold():
        return ""
    return name
