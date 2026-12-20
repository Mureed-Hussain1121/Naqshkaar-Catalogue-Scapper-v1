"""Does the size make sense for what the name says? Flags only: a size is never corrected here.

A wrong size is worse than none. The app says "Everything fits" from these numbers, and the 3D model
is stretched to them, so a size that fails a check waits for a person (`set-dimensions`).

Every code starts with "dimension": it is cleared when a person sets the size by hand.
"""

from __future__ import annotations

import re
from decimal import Decimal
from pathlib import Path

import yaml

from catalogue.cleaning.dimensions import parse_dimensions
from catalogue.cleaning.variants import bed_size, seats

R_IMPLAUSIBLE = "dimension_implausible"  # :axes outside the category's range
R_NAME = "dimension_name_mismatch"  # :seats | king | queen ... | doors
R_SWAPPED = "dimension_axes_swapped"  # :axis/axis would fit if exchanged
R_INCHES = "dimension_looks_like_inches"  # fits only when read as inches
R_NOT_NAMED = "dimension_size_not_named"  # several sizes sold, one size line that names none
R_ONE_MODULE = "dimension_one_module"  # one seat's size on a whole sofa
R_NO_MIRROR = "dimension_without_mirror"  # "Dresser with Mirror", and only the dresser's height
R_PART_TALLER = "dimension_part_taller"  # the back is higher than the whole

Size = dict[str, Decimal]
Ranges = dict[str, tuple[Decimal, Decimal]]

_IN = Decimal("2.54")
_SOFAS = {"sofa", "sofa_set_l_corner", "sofa_cum_bed"}
# bed widths in cm, frame included: a king mattress is 183, queen 152, double 137, single 91 to 107
_BED_WIDTH = {"king": (175, 235), "queen": (145, 200), "double": (130, 200), "single": (85, 140)}


def load_ranges(config_dir: Path, slugs: set[str]) -> dict[str, Ranges]:
    path = config_dir / "size_ranges.yaml"
    if not path.exists():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    out: dict[str, Ranges] = {}
    for slug, axes in (data.get("ranges") or {}).items():
        if slug not in slugs:
            raise ValueError(f"size_ranges.yaml: unknown category '{slug}'")
        out[slug] = {a: (Decimal(str(lo)), Decimal(str(hi))) for a, (lo, hi) in axes.items()}
        if any(lo <= 0 or lo >= hi for lo, hi in out[slug].values()):
            raise ValueError(f"size_ranges.yaml: '{slug}' needs 0 < smallest < largest")
    return out


_WITH_MIRROR = re.compile(r"(?:\bwith|&|\+|\band)\s+(?:a\s+)?mirror", re.I)
MIRROR_STANDS = Decimal(100)  # cm: no dresser with its mirror up is lower
_PART_HEIGHT = re.compile(r"^(?:back|backrest|headboard|overall|total)\b.*\bheight\b", re.I)


def part_taller(spec: dict[str, str], height: Decimal | None) -> bool:
    """ "Dimensions: 47 L x 28 W x 28 H" and "Back Height: 34 inches" cannot both be true."""
    if height is None:
        return False
    for key, value in spec.items():
        if _PART_HEIGHT.search(key):
            part = parse_dimensions(f"Height: {value}").axes.get("height")
            if part and not part.assumed and part.cm > height + 1:
                return True
    return False


def _outside(size: Size, ranges: Ranges) -> list[str]:
    return [a for a, (lo, hi) in ranges.items() if a in size and not lo <= size[a] <= hi]


def check(
    *, name: str | None, label: str | None, slug: str | None, size: Size, ranges: Ranges | None
) -> list[str]:
    """Reasons to doubt `size` (width, depth, height in cm, all three known). Empty: it makes sense."""
    if len(size) < 3:
        return []
    reasons: list[str] = []
    bad = _outside(size, ranges) if ranges else []
    if bad and ranges:
        reasons.append(f"{R_IMPLAUSIBLE}:{','.join(bad)}")
        for a, b in (("width", "depth"), ("depth", "height"), ("width", "height")):
            swapped = {**size, a: size[b], b: size[a]}
            if not _outside(swapped, ranges):
                reasons.append(f"{R_SWAPPED}:{a}/{b}")
                break
        if not _outside({a: v * _IN for a, v in size.items()}, ranges):
            reasons.append(R_INCHES)
    text = f"{name or ''} {label or ''}"
    width, depth = size["width"], size["depth"]
    if slug in _SOFAS:
        reasons += _sofa(text, label, slug, width, depth)
    elif slug and slug.startswith("bed"):
        word = bed_size(label) or bed_size(name)
        if word in _BED_WIDTH:
            lo, hi = _BED_WIDTH[word]
            if not lo <= width <= hi:
                reasons.append(f"{R_NAME}:{word}")
    elif slug in ("wardrobe", "wardrobe_wooden"):
        doors = _count(text, "door")
        if doors and not 28 * doors <= width <= 85 * doors:
            reasons.append(f"{R_NAME}:doors")
    elif slug in ("dresser", "chest"):
        # its picture shows the mirror on top: a model pressed into the dresser's height is wrong
        if _WITH_MIRROR.search(text) and size["height"] < MIRROR_STANDS:
            reasons.append(R_NO_MIRROR)
    elif slug == "dining_table":
        places = (seats(label) or seats(name) or [0])[0]
        smallest = {4: 70, 6: 120, 8: 160, 10: 200}.get(places)
        if smallest and max(width, depth) < smallest:
            reasons.append(f"{R_NAME}:seats")
    return reasons


def _sofa(text: str, label: str | None, slug: str, width: Decimal, depth: Decimal) -> list[str]:
    named = seats(label) or seats(text)
    count = max(named) if named else 0
    # 45 cm is the narrowest real seat; a corner sofa seats people along both sides
    run = width + depth if slug == "sofa_set_l_corner" or count >= 5 else width
    modular = "modular" in text.casefold()
    if (count >= 4 or modular) and width < 130 and depth < 130:
        return [R_ONE_MODULE]
    if count and (run < 45 * count + 10 or run > 115 * count + 60 + (depth if run > width else 0)):
        return [f"{R_NAME}:seats"]
    if slug == "sofa_set_l_corner" and width < 180 and depth < 180:
        return [f"{R_NAME}:corner"]
    return []


def _count(text: str, what: str) -> int | None:
    m = re.search(rf"\b(\d|two|three|four|five|six|single)\s*-?\s*{what}s?\b", text, re.I)
    if not m:
        return None
    words = {"single": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6}
    return int(m.group(1)) if m.group(1).isdigit() else words[m.group(1).casefold()]
