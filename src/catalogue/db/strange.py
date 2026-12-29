"""Changes that are held back until a person has seen them.

A shop types 4,500 for 45,000, or uses the page of an old sofa for a new lamp. Taken over at once, the app would show it and
the 3D model would be of another thing. So the product keeps what it had, is flagged `change_held:<what>` (it is not published
like that), and both values are kept in `attributes.held` until a person accepts the change (`accept-change`) or refuses it
(`refuse-change`). When the store takes it back by itself, the flag goes away.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from datetime import datetime
from decimal import Decimal
from difflib import SequenceMatcher
from typing import Any

R_CHANGE_HELD = "change_held"  # :price | name | pictures
WHAT = ("price", "name", "pictures")

MOST_MOVE = Decimal("0.60")  # of the old price, up or down
LEAST_PRICE = Decimal(500)  # rupees: no furniture costs less

_COMMON = frozenset(
    "the a and with of in for set size seater sofa bed table chair king queen single double by inch inches "
    "door doors drawer drawers piece pieces pcs seat seats".split()
)


def is_held_reason(reason: str) -> bool:
    return reason.split(":", 1)[0] == R_CHANGE_HELD


def price(old: Decimal | None, new: Decimal | None) -> bool:
    if not old or new is None or old == new:
        return False
    return abs(new - old) > MOST_MOVE * old or (new < LEAST_PRICE <= old)


def _called_by(title: str) -> set[str]:
    """The words a product is called by: not its kind, and not the colour or size of a choice, which stands in brackets."""
    words = set(re.findall(r"[a-z0-9]+", re.sub(r"\([^()]*\)", " ", title.casefold())))
    return {
        w for w in words if not w.isdigit()
    } - _COMMON  # "3 Seater" and "3 Drawer" share no name


def name(old: str | None, new: str | None) -> bool:
    """Is it the name of another product? "Billy Sofa" and "Billy 2 Seater Sofa (Grey)" are the same one: they share what
    it is called by. "Billy Sofa" and "Nimoy Lamp" share nothing, and neither is a typing mistake of the other."""
    if not old or not new or old == new:
        return False
    a, b = _called_by(old), _called_by(new)
    if not a or not b or a & b:
        return False
    return max(SequenceMatcher(None, x, y).ratio() for x in a for y in b) < 0.75


def pictures(old_keys: Collection[str], new_keys: Collection[str]) -> bool:
    """Every picture is another one. A single picture that is exchanged for a better one is everyday work."""
    return len(old_keys) >= 2 and len(new_keys) >= 1 and not set(old_keys) & set(new_keys)


def hold(
    attributes: dict[str, Any],
    what: str,
    old: Any,
    new: Any,
    now: datetime,
    *,
    first: dict[str, Any] | None = None,
    **more: Any,
) -> None:
    """Write both values down. The day it was first seen stays while the store says the same. `first`: known when it is
    held for the first time, and kept as long as it is."""
    held = dict(attributes.get("held") or {})
    before = held.get(what) or {}
    same = before.get("new") == new
    held[what] = {
        **(first or {}),
        **{k: before[k] for k in first or {} if k in before},
        **more,
        "old": old,
        "new": new,
        "since": before["since"] if same and "since" in before else now.isoformat(),
    }
    attributes["held"] = held


def was_refused(attributes: dict[str, Any], what: str, new: Any) -> bool:
    return (attributes.get("refused") or {}).get(what) == new


def reasons(attributes: dict[str, Any]) -> list[str]:
    return [f"{R_CHANGE_HELD}:{what}" for what in WHAT if what in (attributes.get("held") or {})]
