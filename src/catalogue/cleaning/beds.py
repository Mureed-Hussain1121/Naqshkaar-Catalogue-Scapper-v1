"""Which side of a bed is which, when its page says what mattress it takes.

"King Dimensions: 85.2 W x 73.2 D" and "Recommended Mattress Size: 78 L x 72 W" cannot both be read as written: a mattress of
78 inches does not lie in 73.2. Read the other way round it does. That is no guess: only one reading is possible. Without a
mattress on the page, or when both readings are possible, nothing is changed.
"""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Any

from catalogue.cleaning.dimensions import DimensionResult, parse_dimensions
from catalogue.cleaning.variants import bed_size

_MATTRESS = re.compile(r"mattress", re.I)
_LABEL_MATTRESS = re.compile(
    r"\((\d+(?:\.\d+)?\s*[x×]\s*\d+(?:\.\d+)?\s*(?:inches|inch|in|cm|ft|feet))\)", re.I
)
SPARE = Decimal(1)  # cm: "78 inches" in a bed of 78 inches


def mattress(spec: dict[str, str], label: str | None) -> tuple[Decimal, Decimal] | None:
    """(length, width) in cm of the mattress this bed takes, the longer side first. None: not said, or said twice."""
    wanted, sizes = bed_size(label), set()
    lines = [(k, v) for k, v in spec.items() if _MATTRESS.search(k)]
    named = [(k, v) for k, v in lines if wanted and bed_size(k) == wanted]
    others = [(k, v) for k, v in lines if wanted is None or bed_size(k) is None]
    for _, value in named or others:
        # its thickness does not matter; "L" and "W" are often mixed up, and a mattress is always longer than wide
        axes = parse_dimensions(value).axes
        sides = [v for a, v in axes.items() if a != "height" and not v.assumed]
        if len(sides) == 2:
            sizes.add((max(s.cm for s in sides), min(s.cm for s in sides)))
    said = _LABEL_MATTRESS.search(
        label or ""
    )  # "Queen Size (78 x 60 Inches)" is the mattress, and names this very choice
    if said:
        axes = parse_dimensions(said.group(1)).axes
        if len(axes) == 2 and not any(v.assumed for v in axes.values()):
            sizes = {(max(v.cm for v in axes.values()), min(v.cm for v in axes.values()))}
    return sizes.pop() if len(sizes) == 1 else None


def turn_to_its_mattress(dims: DimensionResult, spec: dict[str, str], label: str | None) -> bool:
    """Exchange width and depth when the mattress fits only that way round."""
    size = mattress(spec, label)
    if (
        size is None
        or dims.width_cm is None
        or dims.depth_cm is None
        or dims.source == "category_default"
    ):
        return False
    length, width = size

    def takes(across: Decimal, along: Decimal) -> bool:
        return across + SPARE >= width and along + SPARE >= length

    if takes(dims.width_cm, dims.depth_cm) or not takes(dims.depth_cm, dims.width_cm):
        return False
    dims.width_cm, dims.depth_cm = dims.depth_cm, dims.width_cm
    return True


def disagrees(label: str | None, part: dict[str, Any]) -> bool:
    """ "KING SIZE BED (W:75 x D:80 x H:55.5 Inches)" and "Bed Dimensions: 120.6 W x 81 D x 66.6 H" for the same bed."""
    axes = parse_dimensions(label or "").axes
    if (
        len(axes) != 3
        or not str(part.get("category") or "").startswith("bed")
        or not bed_size(label)
    ):
        return False
    return any(abs(axes[a].cm - Decimal(part[a])) > 2 for a in axes)


__all__ = ["disagrees", "mattress", "turn_to_its_mattress"]
