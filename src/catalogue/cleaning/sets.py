"""Sets: "King Bed & 2 Side Tables", "3+2 Seater Sofa Set". Each part needs its own size.

A set measured as one box could be said to fit a room when one of its parts does not. The parts come
from the NAME and their sizes from the store's size lines. When any part has no size of its own the set
is flagged (`set_parts_missing`) and is never published; nothing is guessed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from catalogue.cleaning.dimensions import _DIMENSION_KEY, AXES, parse_dimensions
from catalogue.cleaning.variants import seats

R_PARTS_MISSING = "set_parts_missing"

_NUMBERS = {"a": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5}
_NUMBERS |= {"six": 6, "seven": 7, "eight": 8, "ten": 10, "pair of": 2}
_PART = (
    r"coffee\s*tables?|cent(?:er|re)\s*tables?|side\s*tables?|bed\s*side\s*tables?|night\s*stands?|dining\s*chairs?|chairs?|stools?|ottomans?|"
    r"pouf+e?s?|puffs?|bench(?:es)?|tables?|mirrors?|dressers?"
)
_EXTRA = re.compile(
    r"(?:&|\+|\band\b|\bwith\b)\s*"
    r"(?:(?P<n>\d+|a|one|two|three|four|five|six|seven|eight|ten|pair\s+of)\b\s*(?:[a-z-]+\s+){0,2}?)?"
    rf"(?P<part>{_PART})\b",
    re.I,
)
_PLUS = re.compile(r"\b(\d(?:\s*\+\s*\d){1,3})\b")
_SET = re.compile(r"\b(set|bundle|combo)\b|\bpair of\b", re.I)


@dataclass(frozen=True)
class Part:
    name: str
    category: str
    quantity: int
    key: re.Pattern[str]  # which size line is this part's


def is_set(title: str | None) -> bool:
    text = title or ""
    # "Dresser with mirror" is one piece of furniture; "& 2 side tables" is not
    extra = any(not m.group("part").casefold().startswith("mirror") for m in _EXTRA.finditer(text))
    return bool(_SET.search(text) or _PLUS.search(text) or extra)


def comes_with_chairs(spec: dict[str, str], slug: str | None) -> bool:
    """ "Nerra 6-Person Dining Table" does not say it, but a page that measures the chairs sells them too. How many
    is not said, so the set cannot be listed part by part."""
    return slug == "dining_table" and any(
        "chair" in pieces_in(k) for k in spec if _DIMENSION_KEY.search(k)
    )


def _category(word: str, main: str | None) -> str:
    text = re.sub(r"\s+", " ", word.casefold())
    if "stand" in text or "bed side" in text or "bedside" in text:
        return "nightstand"
    if "side table" in text:
        return "nightstand" if (main or "").startswith("bed") else "side_table"
    if "mirror" in text:
        return "mirror"
    if "dresser" in text:
        return "dresser"
    return "coffee_table" if "table" in text else "chair"


def parts_named(title: str, main: str | None) -> list[Part]:
    """The parts the name lists, the main piece first. Empty when it only says 'set'."""
    plus = _PLUS.search(title)
    extras = list(_EXTRA.finditer(title))
    if plus:
        counts = [int(n) for n in re.findall(r"\d", plus.group(1))]
        sofas = [
            Part(
                f"{n} seater sofa" if n > 1 else "Single sofa",
                "sofa",
                counts.count(n),
                re.compile(rf"(?<![\d.]){n}\s*-?\s*seat" if n > 1 else r"\b(1|single|one)\b", re.I),
            )
            for n in sorted(set(counts), reverse=True)
        ]
        # "... & Honey Comb Coffee Table": a part is named that the pattern did not catch
        if len(re.findall(rf"\b(?:{_PART})\b", title[plus.end() :], re.I)) != len(extras):
            return []
        return _with_extras(sofas, extras, main)
    if not extras or main is None:
        return []
    head = title[: extras[0].start()].strip(" -,&+")
    word = {"bed": "bed", "dining_table": "table", "sofa": "sofa"}.get(
        "bed" if main.startswith("bed") else "sofa" if main.startswith("sofa") else main, ""
    )
    piece = Part(head, main, 1, re.compile(rf"\b{word}\b(?!\s*side)" if word else r"$^", re.I))
    return _with_extras([piece], extras, main)


def _with_extras(parts: list[Part], extras: list[re.Match[str]], main: str | None) -> list[Part]:
    for m in extras:
        count = (m.group("n") or "").casefold()
        count = re.sub(r"\s+", " ", count)
        plural = m.group("part").casefold().endswith("s")
        if not count and plural:
            return []  # "with side tables": how many is not said
        quantity = int(count) if count.isdigit() else _NUMBERS.get(count, 1)
        singular = re.sub(r"(?<=[^s])e?s$", "", m.group("part").strip(), flags=re.I)
        singular = re.sub(r"(?i)tabl$", "table", singular)
        # "Dining Chairs" is also the line "Chair Dimensions"; never the dining table's
        words = re.sub(r"(?i)^bedside", "bed side", singular).split()
        stem = r"\s*".join(re.escape(w) + r"\w*" for w in words)
        if words[0].casefold() in ("bed", "dining") and len(words) > 1:
            stem = r"\s*".join(re.escape(w) + r"\w*" for w in words[1:])
        parts.append(
            Part(
                singular.capitalize(),
                _category(m.group("part"), main),
                quantity,
                re.compile(stem, re.I),
            )
        )
    return parts


def components(
    title: str, main: str | None, spec: dict[str, str]
) -> tuple[list[dict[str, Any]] | None, dict[str, Decimal] | None]:
    """The parts with their sizes (contract v1) and the largest part's size, or (None, None)."""
    parts = parts_named(title, main)
    lines = {k: v for k, v in spec.items() if _DIMENSION_KEY.search(k)}
    out: list[dict[str, Any]] = []
    biggest: dict[str, Decimal] | None = None
    for part in parts:
        size = None
        for key, value in lines.items():
            others = [p for p in parts if p is not part and p.key.search(key)]
            if not part.key.search(key) or (others and part is parts[0]):
                continue
            lengthwise = (part.category or "").startswith("bed")
            axes = parse_dimensions(f"{key}: {value}", lies_lengthwise=lengthwise).axes
            if set(axes) == set(AXES) and not any(v.assumed for v in axes.values()):
                size = {a: axes[a].cm.quantize(Decimal("0.1")) for a in AXES}
                break
        if size is None:
            return None, None
        out.append(
            {"name": part.name, "category": part.category, "quantity": part.quantity}
            | {a: str(size[a]) for a in AXES}
        )
        if biggest is None or _volume(size) > _volume(biggest):
            biggest = size
    return (out, biggest) if out else (None, None)


# What a size line can be for, by the words in its name. A bed's page also gives the matching dresser's size.
_PIECES: dict[str, re.Pattern[str]] = {
    "mattress": re.compile(r"mattress", re.I),
    "nightstand": re.compile(r"bed\s*-?\s*side|night\s*stand|\bside\s*table", re.I),
    "dresser": re.compile(r"\bdress(?:er|ing)", re.I),
    "mirror": re.compile(r"mirror", re.I),
    "wardrobe": re.compile(r"wardrobe|cupboard", re.I),
    "stool": re.compile(r"stool|ottoman|pouf|bench", re.I),
    "chair": re.compile(r"chair", re.I),
    "bed": re.compile(r"\bbed\b(?!\s*-?\s*side)", re.I),
    "sofa": re.compile(r"sofa|seater|chaise", re.I),
    "table": re.compile(r"(?<!side )(?<!dressing )\btable|desk", re.I),
}
_FAMILY = {"coffee_table": "table", "dining_table": "table", "desk": "table", "chest": "dresser"}
_FAMILY |= {"side_table": "nightstand", "armchair": "chair", "study_chair": "chair"}


def pieces_in(text: str | None) -> set[str]:
    return {name for name, words in _PIECES.items() if words.search(text or "")}


def only_its_own(spec: dict[str, str], slug: str | None) -> dict[str, str]:
    """The spec table without the size lines of OTHER pieces ("Dresser Size" on a bed's page). They
    go only when a line for this piece, or one that names no piece, is there."""
    mine = _FAMILY.get(slug or "", (slug or "").split("_")[0])
    sizes = {k: pieces_in(k) for k in spec if _DIMENSION_KEY.search(k)}
    own = {k for k, named in sizes.items() if mine in named}
    keep = own or {k for k, named in sizes.items() if not named}
    if mine not in _PIECES or not keep:
        return spec
    return {k: v for k, v in spec.items() if k not in sizes or k in keep or not sizes[k]}


def sold_alone(label: str | None, spec: dict[str, str]) -> bool:
    """ "Romano Sofa Set" sold as "2 Seater" is the two-seater, when the page gives that one's size."""
    named = seats(label)
    if len(named) != 1 or _PLUS.search(label or "") or _SET.search(label or ""):
        return False
    return any(seats(k) == named for k in spec if _DIMENSION_KEY.search(k))


def _volume(size: dict[str, Decimal]) -> Decimal:
    return size["width"] * size["depth"] * size["height"]


__all__ = ["R_PARTS_MISSING", "components", "is_set", "parts_named", "seats"]
