"""Sets: "King Bed & 2 Side Tables", "3+2 Seater Sofa Set". Each part needs its own size.

A set measured as one box could be said to fit a room when one of its parts does not. The parts come
from the NAME, or from the page's own list ("Set Includes: Dining Table | 6 Upholstered Chairs"), and their sizes from
the store's size lines. When any part has no size of its own the set is flagged (`set_parts_missing`) and is never
published; nothing is guessed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from catalogue.cleaning.dimensions import _DIMENSION_KEY, AXES, parse_dimensions
from catalogue.cleaning.variants import _doors, bed_size, seats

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
_PLUS = re.compile(r"(?<![\d.])(\d(?:\.5)?(?:\s*\+\s*\d(?:\.5)?){1,3})(?![\d.])")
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
    text = re.sub(r"[\s-]+", " ", word.casefold())
    if "seater" in text or "sofa" in text:
        return "sofa"
    if "wardrobe" in text:
        return "wardrobe"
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
        counts = re.findall(r"\d(?:\.5)?", plus.group(1))
        sofas = [_seater(n, counts.count(n)) for n in sorted(set(counts), key=float, reverse=True)]
        # "... & Honey Comb Coffee Table": a part is named that the pattern did not catch
        if len(re.findall(rf"\b(?:{_PART})\b", title[plus.end() :], re.I)) != len(extras):
            return []
        return _with_extras(sofas, extras, main)
    if not extras or main is None:
        return []
    head = title[: extras[0].start()].strip(" -,&+")
    word = {"bed": "bed", "dining_table": "table", "sofa": "sofa", "armchair": "chair"}.get(
        "bed" if main.startswith("bed") else "sofa" if main.startswith("sofa") else main, ""
    )
    piece = Part(head, main, 1, re.compile(rf"\b{word}\b(?!\s*side)" if word else r"$^", re.I))
    return _with_extras([piece], extras, main)


def _seater(count: str, quantity: int) -> Part:
    """ "3" or "2.5" of "3+2.5 Seater"."""
    if count == "1":
        return Part("Single sofa", "sofa", quantity, re.compile(r"\b(1|single|one)\b", re.I))
    words = rf"(?<![\d.]){re.escape(count)}\s*-?\s*seat"
    return Part(f"{count} seater sofa", "sofa", quantity, re.compile(words, re.I))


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


# "Set Includes: 1 × Coffee Table & 4 × Pouf Stools", "Dining Table | 6 Upholstered Chairs"
_INCLUDES = re.compile(r"\bincludes?\b|\bpackage contents?\b", re.I)
_ITEM = re.compile(
    r"^(?:(?P<n>\d{1,2})(?![\d.-])\s*[x×]?\s*(?!seater)|(?P<word>a|one|two|three|four|five|six|eight)\s+)?(?P<what>[a-z0-9][a-z0-9 .\-]*?)"
    r"(?:\s*[x×]\s*(?P<after>\d{1,2}))?$",
    re.I,
)  # fmt: skip
_SEATS = re.compile(r"\b(\d(?:\.5)?)\s*-?\s*seater\b", re.I)


def parts_included(spec: dict[str, str], main: str | None) -> list[Part]:
    """The parts the page itself lists, with how many of each. Empty unless every item is a piece we know, said with its
    number or in the singular."""
    listed = [v for k, v in spec.items() if _INCLUDES.search(k)]
    if len(listed) != 1:
        return []
    out: list[Part] = []
    for item in re.split(r"\s*(?:\||&|\+|,|;|\band\b)\s*", listed[0].strip(" ."), flags=re.I):
        found = _ITEM.match(item.strip())
        if not found:
            return []
        what = found.group("what").strip()
        before = int(found.group("n") or 0) or _NUMBERS.get(
            (found.group("word") or "").casefold(), 0
        )
        if before and found.group("after"):
            return []  # "2 Chairs x 6": two numbers for one thing
        count = before or int(found.group("after") or 0)
        rest = _SEATS.sub(" ", what)
        if re.search(r"\d", rest):
            return []  # a number that we do not understand may be the count
        seat = _SEATS.match(what)
        if pieces_in(rest) - {"sofa"}:
            seat = None  # "6 Seater Dining Table" is a table
        plural = bool(re.search(r"(?<!s)s$", what, re.I))
        if (plural and not count) or (seat and not count and len(seats(what)) != 1):
            return []
        if seat:
            out.append(_seater(seat.group(1), count or 1))
            continue
        kinds = pieces_in(rest)
        if len(kinds) != 1:  # "Dresser with Mirror" is two sizes, or one: not said
            return []
        kind = kinds.pop()
        mine = _FAMILY.get(main or "", (main or "").split("_")[0]) == kind
        singular = re.sub(r"(?<=[^s])s$", "", what, flags=re.I)
        category = main if mine and main else _category(what, main)
        out.append(
            Part(singular[:1].upper() + singular[1:].lower(), category, count or 1, _PIECES[kind])
        )
    return out if sum(p.quantity for p in out) > 1 else []


_NEST = re.compile(r"\bnest(?:ed|ing)?\s+(?:of\s+)?tables?\b", re.I)
_PIECE_COUNT = re.compile(r"\b(\d)\s*-?\s*(?:pieces?|pcs|tables?|round tables?)\b", re.I)
_NEST_NAME = re.compile(r"\b(large|big|medium|small|table\s*(\d))\b", re.I)
_NEST_FAMILIES = [
    {"large", "small"},
    {"big", "small"},
    {"large", "medium", "small"},
    {"big", "medium", "small"},
]


def nest_parts(
    title: str, main: str | None, spec: dict[str, str]
) -> list[tuple[Part, dict[str, Decimal]]]:
    """ "Nest of Tables (3 Pieces)" with one size line for each table, or "Table 1 + Table 2". Every line must name its
    table, give its whole size with a unit, and the lines must be all the tables there are."""
    numbered = re.search(r"\btable\s*1\s*\+\s*table\s*2(?:\s*\+\s*table\s*3)?", title, re.I)
    if not _NEST.search(title) and not numbered:
        return []
    found: dict[str, dict[str, Decimal]] = {}
    for key, value in spec.items():
        if not _DIMENSION_KEY.search(key) or _INCLUDES.search(key):
            continue
        named = _NEST_NAME.search(f"{key}: {value}")
        axes = parse_dimensions(f"{key}: {value}").axes
        if named is None or set(axes) != set(AXES) or any(v.assumed for v in axes.values()):
            return []  # a line we cannot place: then we do not know all the tables
        name = re.sub(r"\s+", " ", named.group(1).casefold())
        if name in found:
            return []
        found[name] = {a: axes[a].cm.quantize(Decimal("0.1")) for a in AXES}
    stated = {int(n) for n in _PIECE_COUNT.findall(title)}
    stated |= {
        int(n) for k, v in spec.items() if _INCLUDES.search(k) for n in _PIECE_COUNT.findall(v)
    }
    all_named = set(found) in _NEST_FAMILIES or set(found) == {
        f"table {n + 1}" for n in range(len(found))
    }
    if len(found) < 2 or not all_named or (stated and stated != {len(found)}):
        return []
    order = sorted(found, key=lambda n: -_volume(found[n]))
    kind = main if main in ("coffee_table", "side_table") else "side_table"
    if numbered:
        kind = "coffee_table" if re.search(r"coffee|cent(?:er|re)", title, re.I) else kind
    return [
        (
            Part(
                n.capitalize() if n.startswith("table") else f"{n.capitalize()} table",
                kind,
                1,
                re.compile(n),
            ),
            found[n],
        )
        for n in order
    ]


def _not_of_another_size(spec: dict[str, str], label: str | None) -> dict[str, str]:
    """Without the size lines that name another bed size, seat count or number of doors than the choice that is sold. The
    only size on the page is not ours when it says "King" and we sell the Queen."""
    bed, doors = bed_size(label), _doors(label)
    sitting = set() if _PLUS.search(label or "") else set(seats(label))

    def other(key: str) -> bool:
        return bool(
            (bed and bed_size(key) and bed_size(key) != bed)
            or (doors and _doors(key) and not doors & _doors(key))
            or (sitting and seats(key) and not sitting & set(seats(key)))
        )

    return {k: v for k, v in spec.items() if not (_DIMENSION_KEY.search(k) and other(k))}


_ONLY = re.compile(r"\bonly\b|\bwithout\b|\bw/o\b|\bno\s+(?:side|chairs?|stools?|mirror)", re.I)


def a_part_only(label: str | None, title: str, main: str | None, spec: dict[str, str]) -> bool:
    """Is this choice one part of the set? "Table Only", "Without Chairs", the "Small" of nesting tables, "Dining Table"
    beside "With 6 Chairs"."""
    text = re.sub(r"\([^()]*\)", "", label or "").strip()
    if not text:
        return False
    if _ONLY.search(text):
        return True
    if len(_NEST_NAME.findall(text)) == 1 and nest_parts(title, main, spec):
        return True
    return pieces_in(text) == {"table"} and main == "dining_table" and not _SET.search(text) and not seats(text)  # fmt: skip


def components(
    title: str,
    main: str | None,
    spec: dict[str, str],
    *,
    whole: dict[str, str] | None = None,
    label: str | None = None,
) -> tuple[list[dict[str, Any]] | None, dict[str, Decimal] | None]:
    """The parts with their sizes (contract v1) and the largest part's size, or (None, None). `spec` holds the size lines
    of the colour or size that is sold; `whole` the whole table, for a set whose name or list says more than its label."""
    everything = _not_of_another_size(whole or spec, label)
    if a_part_only(label, title, main, everything):
        return None, None
    named = parts_named(title, main)
    # the whole table names other colours' and sizes' lines too: there, two sizes for one part decide nothing
    found = _sized(named, spec, only_one=False)
    if not found[0]:
        found = _sized(named, everything, only_one=True)
    if not found[0]:
        nest = nest_parts(title, main, everything)
        if nest:
            return [_component(part, size) for part, size in nest], nest[0][1]
        found = _sized(parts_included(everything, main), everything, only_one=True)
    return found


def main_of(parts: list[dict[str, Any]], main: str | None) -> dict[str, Any]:
    """The part that the choice's label is about: the bed of a bed set, else the one of the product's own kind, else the
    first. The page may list the side tables first."""
    family = (main or "").split("_")[0]
    return next((p for p in parts if family and str(p["category"]).startswith(family)), parts[0])


def _component(part: Part, size: dict[str, Decimal]) -> dict[str, Any]:
    return {"name": part.name, "category": part.category, "quantity": part.quantity} | {
        a: str(size[a]) for a in AXES
    }


def _sized(
    parts: list[Part], spec: dict[str, str], *, only_one: bool
) -> tuple[list[dict[str, Any]] | None, dict[str, Decimal] | None]:
    """`only_one`: two different sizes for one part mean that we do not know which it is."""
    lines = {k: v for k, v in spec.items() if _DIMENSION_KEY.search(k) and not _INCLUDES.search(k)}
    out: list[dict[str, Any]] = []
    biggest: dict[str, Decimal] | None = None
    for part in parts:
        size: dict[str, Decimal] | None = None
        for key, value in lines.items():
            others = [p for p in parts if p is not part and p.key.search(key)]
            if not part.key.search(key) or (others and part is parts[0]):
                continue
            lengthwise = (part.category or "").startswith("bed")
            axes = parse_dimensions(f"{key}: {value}", lies_lengthwise=lengthwise).axes
            if set(axes) == set(AXES) and not any(v.assumed for v in axes.values()):
                this = {a: axes[a].cm.quantize(Decimal("0.1")) for a in AXES}
                if size is not None and size != this:
                    return None, None
                size = this
                if not only_one:
                    break
            elif only_one and axes:
                return (
                    None,
                    None,
                )  # a line for this part that we cannot read whole: which size is it?
        if size is None:
            return None, None
        out.append(_component(part, size))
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
    "stool": re.compile(r"stool|ottoman|pouf|puff|bench", re.I),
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


_WITH = re.compile(r"\bwith\b", re.I)
_SIZE_WORDS = re.compile(r"\b(?:size|sizes|dimensions?|inches|inch|cm)\b|[^a-z ]", re.I)


def the_whole(spec: dict[str, str]) -> dict[str, str]:
    """ "Desk Top Size", "Side Rack Size" and "Desk with Side Rack Size": the last one is the product. Only when every
    other size line names one of the things that line joins."""

    def words(text: str) -> set[str]:
        return set(_SIZE_WORDS.sub(" ", text.casefold()).split())

    sizes = [k for k in spec if _DIMENSION_KEY.search(k)]
    joined = [k for k in sizes if _WITH.search(k)]
    if len(joined) != 1 or len(sizes) < 3:
        return spec
    things = [words(t) for t in _WITH.split(joined[0])]
    others = [words(k) for k in sizes if k != joined[0]]
    if not all(any(t and t <= o for t in things) for o in others) or not all(
        any(t and t <= o for o in others) for t in things
    ):
        return spec
    return {k: v for k, v in spec.items() if k not in sizes or k == joined[0]}


def named_piece(label: str | None, spec: dict[str, str]) -> dict[str, str]:
    """ "Clara Accent Chair or Puff" sold as "Chair" takes "Chair Dimensions", not "Puff Dimensions"."""
    mine = pieces_in(re.sub(r"\([^()]*\)", "", label or ""))
    sizes = {k: pieces_in(k) for k in spec if _DIMENSION_KEY.search(k)}
    if len(mine) != 1 or not any(named == mine for named in sizes.values()):
        return spec
    return {k: v for k, v in spec.items() if k not in sizes or not sizes[k] or sizes[k] & mine}


def sold_alone(label: str | None, spec: dict[str, str]) -> bool:
    """ "Romano Sofa Set" sold as "2 Seater" is the two-seater, when the page gives that one's size."""
    named = seats(label)
    if len(named) != 1 or _PLUS.search(label or "") or _SET.search(label or ""):
        return False
    return any(seats(k) == named for k in spec if _DIMENSION_KEY.search(k))


def _volume(size: dict[str, Decimal]) -> Decimal:
    return size["width"] * size["depth"] * size["height"]


__all__ = [
    "R_PARTS_MISSING",
    "components",
    "is_set",
    "nest_parts",
    "parts_included",
    "parts_named",
    "seats",
    "the_whole",
]
