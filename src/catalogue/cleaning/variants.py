"""One colour or size of a product: its own name, its own size line, its own colour.

A store describes every size on one page ("2 Seater Dimensions: ...", "3 Seater Dimensions: ...").
A variant must take the line that names IT, and nothing when only other sizes are named: a 3-seater
never gets the 2-seater's width.
"""

from __future__ import annotations

import re
from decimal import Decimal

from catalogue.cleaning.dimensions import _DIMENSION_KEY, AXES, parse_dimensions

_WORDS = {"single": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7}
_SEATS = re.compile(
    r"(?<![\d.])(\d{1,2}(?:\.\d{1,2})?|single|one|two|three|four|five|six|seven)\s*-?\s*seat(?:er|s)?\b",
    re.I,
)
_BED = re.compile(r"\b(king|queen|double|single|twin|bunk)\b", re.I)
_SIZE_WORD = re.compile(r"\b(small|medium|large|x{1,2}l|[1-9]\d?\s*doors?)\b", re.I)
_DOORS = re.compile(r"\b[1-9]\s*-?\s*doors?\b", re.I)
_MEASURED = re.compile(r"\d+(?:\.\d+)?(?:\s*[x×]\s*\d+(?:\.\d+)?)+", re.I)
_COLOUR_OPTION = re.compile(r"colou?r|finish|shade", re.I)
_SEVERAL_SEATS = re.compile(
    r"\d(?:\.\d+)?(?:\s*-?\s*seater)?(?:\s*(?:/|&|,|and|or)\s*\d(?:\.\d+)?)+\s*-?\s*seater\b", re.I
)
_PARENS = re.compile(r"\s*\(([^()]*)\)")


def seats(text: str | None) -> list[int | Decimal]:
    """The seat counts a text names: '2 & 3 Seater' -> [3], 'Single Seater' -> [1], '3+2 Seater' -> [2]."""
    return [_count(m) for m in _SEATS.findall(text or "")]


def _count(word: str) -> int | Decimal:
    """'3' -> 3, 'two' -> 2, '2.5' -> 2.5: a "2.5 seater" is a size of its own."""
    if not word[0].isdigit():
        return _WORDS[word.casefold()]
    number = Decimal(word)
    return int(number) if number == int(number) else number


def bed_size(text: str | None) -> str | None:
    """'king', 'queen', 'double', 'single' or 'bunk' when the text names exactly one; else None."""
    found = {m.casefold().replace("twin", "single") for m in _BED.findall(text or "")}
    return found.pop() if len(found) == 1 else None


def size_words(text: str | None) -> frozenset[str]:
    """Everything in a text that names a size: '3 Seater / Red' -> {'3 seats'}, 'Large' -> {'large'}."""
    named = {f"{n} seats" for n in seats(text)} | {m.casefold() for m in _BED.findall(text or "")}
    named |= {m.casefold() for m in _SIZE_WORD.findall(text or "")}
    return frozenset(
        named | {re.sub(r"\s+", "", m.casefold()) for m in _MEASURED.findall(text or "")}
    )


def colour(options: dict[str, str]) -> str | None:
    return next((v for k, v in options.items() if _COLOUR_OPTION.search(k)), None)


def short_label(label: str | None, title: str | None) -> str | None:
    """What the label adds to the title: '2 Seater / Red' on 'Billy 2 Seater Sofa' is 'Red', and
    '3-Seater (W:70 x D:27 x H:38.5 Inches)' is '3-Seater'."""
    if not label:
        return None
    known = re.sub(r"[^a-z0-9]+", " ", (title or "").casefold())
    parts = []
    for part in label.split(" / "):
        text = _PARENS.sub(
            lambda m: "" if re.search(r"\d", m.group(1)) else m.group(0), part
        ).strip()
        key = re.sub(r"[^a-z0-9]+", " ", text.casefold()).strip()
        if key and not re.search(rf"\b{re.escape(key)}\b", known):
            parts.append(text)
    return ", ".join(parts) or None


def name(title: str | None, label: str | None) -> str | None:
    """'Hestin Sofa (Single, 2 & 3 Seater)' sold as '3-Seater (W:70 ...)' -> 'Hestin Sofa (3-Seater)'."""
    if not title or not label:
        return title
    base = title
    if seats(label) or bed_size(label):  # the title lists every size; this is one of them
        base = _PARENS.sub(
            lambda m: "" if seats(m.group(1)) or _BED.search(m.group(1)) else m.group(0), title
        ).strip()
        named = seats(label)
        if len(named) == 1:  # "Noirline 2.5/3 Seater Sofa" sold as "3-Seater"
            base = _SEVERAL_SEATS.sub(f"{named[0]} Seater", base)
    extra = short_label(label, base)
    return f"{base} ({extra})" if extra else base


def size_not_named(sizes: dict[str, str], label: str | None) -> bool:
    """Choices that differ in size, and no size line says it is this one's: it may be another's."""
    if set(parse_dimensions(label or "").axes) == set(AXES):
        return False
    mine = size_words(label)
    lines = [f"{k} {v}" for k, v in sizes.items() if _DIMENSION_KEY.search(k)]
    return not any(mine & size_words(line) for line in lines)


def _doors(text: str | None) -> set[str]:
    return {re.sub(r"\D", "", m) for m in _DOORS.findall(text or "")}


def own_doors(spec: dict[str, str], title: str | None) -> dict[str, str]:
    """For a product without variants: "Linea 2 Door Wardrobe" does not take "3 Door Wardrobe Size"."""
    wanted = _doors(title)
    return {
        k: v
        for k, v in spec.items()
        if not (wanted and _DIMENSION_KEY.search(k) and _doors(k) and not wanted & _doors(k))
    }


def own_sizes(spec: dict[str, str], title: str | None, label: str | None) -> dict[str, str]:
    """The spec table with only this variant's size lines.

    1. A size written in the variant's own label wins over the table.
    2. Otherwise, when lines name a seat count, bed size or number of doors, only those naming this
       variant's stay.
    3. Lines that name no size stay as they are."""
    if label and set(parse_dimensions(label).axes) == set(AXES):
        rest = {k: v for k, v in spec.items() if not _DIMENSION_KEY.search(k)}
        return {"Dimensions": label, **rest}
    wanted_seats = (seats(label) or seats(title) or [None])[0]
    wanted_bed = bed_size(label) or bed_size(title)
    wanted_doors = _doors(label) or _doors(title)
    kept: dict[str, str] = {}
    for key, value in spec.items():
        if _DIMENSION_KEY.search(key):
            named_seats, named_bed = seats(key), bed_size(key)
            if named_seats and wanted_seats not in named_seats:
                continue
            if not named_seats and named_bed and wanted_bed and named_bed != wanted_bed:
                continue
            if wanted_doors and _doors(key) and not wanted_doors & _doors(key):
                continue
        kept[key] = value
    return kept
