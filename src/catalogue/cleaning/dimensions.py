"""Dimensions: find width/depth/height in messy text, convert to centimetres, judge confidence.

Rules (SKILL.md section 8.2):
  * sources in priority order: structured spec table, description, title
  * labelled values ("W 200 D 90 H 80", "Height: 80 cm") beat positional ones ("200 x 90 x 80")
  * unlabelled "A x B x C" means Length x Width x Height  ->  width_cm=A, depth_cm=B, height_cm=C
  * units: mm, cm, m, in/inch/inches/", ft/feet/'  ->  always stored in cm, 1 decimal
  * packaging/carton sizes and weights are ignored
  * nothing is silently "fixed": every guess or fallback adds a review reason
  * missing axes are filled from the category's default size (confidence "low")
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

AXES = ("width", "depth", "height")

# ---- review reason codes (stored in products.review_reasons) ----
R_UNIT_ASSUMED = "dimension_unit_assumed_cm"
R_UNIT_GUESSED_INCHES = "dimension_unit_guessed_inches"
R_UNIT_GUESSED_MM = "dimension_unit_guessed_mm"
R_OUT_OF_RANGE = "dimension_out_of_range"  # followed by ":axis,axis"
R_FROM_DEFAULT = "dimension_from_category_default"  # followed by ":axis,axis"
R_MISSING = "dimensions_missing"  # followed by ":axis,axis"
R_RANGE_VALUE = "dimension_range_value"
R_MULTIPLE_SETS = "multiple_dimension_sets"
R_CONFLICT = "dimension_conflict"
R_AMBIGUOUS_AXES = "dimension_axes_ambiguous"

# ---- limits ----
MIN_CM = Decimal("0.5")
MAX_CM = Decimal("600")
RATIO_MIN = Decimal("0.4")  # a value below 0.4x the category default is suspicious
RATIO_MAX = Decimal("2.5")  # a value above 2.5x the category default is suspicious

_TO_CM = {
    "mm": Decimal("0.1"),
    "cm": Decimal(1),
    "m": Decimal(100),
    "in": Decimal("2.54"),
    "ft": Decimal("30.48"),
}

# Words that make a dimension NOT the product's overall size ("Seat height", "Leg height" ...)
_IGNORED_QUALIFIERS = {
    "seat", "seating", "arm", "arms", "armrest", "leg", "legs", "back", "backrest", "base",
    "cushion", "pillow", "mattress", "drawer", "shelf", "clearance", "frame", "package",
    "packaging", "packed", "carton", "box", "shipping", "gross", "net", "inner", "internal",
    "opening", "door", "handle", "foot", "footrest",
}  # fmt: skip

# ---------- regular expressions ----------

_NUM = r"\d+(?:[.,]\d+)?"
_UNIT = (
    r"(?:millimet(?:er|re)s?|centimet(?:er|re)s?|met(?:er|re)s?|"
    r"mm(?![a-z])|cms?(?![a-z])|inches|inch|ft(?![a-z])|feet|foot|"
    r"in(?![a-z])(?!\s+(?!x\b)[a-z])|m(?![a-z])|\"|″|”|'|′|’)"
)
_LABEL = r"width|depth|height|length|diameter|dia\.?|wide|deep|high|long|ht|w|d|h|l|ø|⌀"
_LABEL_B = r"width|depth|height|length|diameter|dia|wide|deep|high|long|w|d|h|l"
_RANGE_TAIL = rf"(?:\s*(?:-|–|—|to)\s*(?P<num2>{_NUM}))?"
_NOT_WEIGHT = r"(?!\d)(?!\s*(?:kgs?|lbs?|oz|watts?|volts?|hz|kw|mah|litres?|liters?|ltr)\b)"
_SEP = r"\s*(?:x|×|✕|\*|by)\s*"

# "Width: 200 cm", "W200", "H 80", "Height 100-110 cm"; optional qualifier word before the label
_A_RE = re.compile(
    rf"(?P<qual>(?:[a-z]+[\s\-]+){{0,2}})(?<![a-z])(?P<label>{_LABEL})(?![a-z])"
    rf"\s*[:=\-–]?\s*(?P<num>{_NUM}){_RANGE_TAIL}{_NOT_WEIGHT}\s*(?P<unit>{_UNIT})?",
    re.I,
)
# "200cm W", "90 cm (D)", "80 cm high" and also "48 L x 30 W x 36 H Inches" (unit only at the end)
_B_RE = re.compile(
    rf"(?P<num>{_NUM}){_RANGE_TAIL}(?!\d)\s*(?P<unit>{_UNIT})?\s*\(?\s*(?P<label>{_LABEL_B})\)?(?![a-z])"
    r"(?!\s+(?:quality|density|gloss|resilience|grade|back|end|performance))"
    rf"(?:\s*(?P<unit2>{_UNIT}))?",
    re.I,
)
# "200 x 90 x 80 cm", "6ft x 3ft", "78.7 x 35.4 x 31.5 in", "200*90*80"
_C_RE = re.compile(
    rf"(?<![\d.,])(?P<n1>{_NUM})\s*(?P<u1>{_UNIT})?{_SEP}(?P<n2>{_NUM})\s*(?P<u2>{_UNIT})?"
    rf"(?:{_SEP}(?P<n3>{_NUM})\s*(?P<u3>{_UNIT})?)?(?!\d)",
    re.I,
)
# "74.5 W | 83 D | 35 H" and, typed as a letter, "40 D I 35 H": the bar stands for "x"
_AXIS_BAR = re.compile(r"(?<=[WDHLwdhl])[ \t]*[|Il][ \t]*(?=\d)")
# "28 W x 28 Seat H x 34 Overall H": the seat's height is not the sofa's, "overall" is only a word
_PART_AXIS = re.compile(
    rf"(?:[ \t]*[x×][ \t]*)?(?<![\d.,]){_NUM}[ \t]*(?:{_UNIT})?[ \t]*"
    r"(?:seat|seating|arm|back|leg)[ \t]*(?:height|h|w|d)(?![a-z])(?![ \t]*[:=])",
    re.I,
)
_OVERALL = re.compile(
    rf"(?<=\d)([ \t]*(?:{_UNIT})?[ \t]*)(?:overall|total)[ \t]+(?=(?:{_LABEL_B})\b)(?!\w+[ \t]*[:=])",
    re.I,
)
# "62 W (Day Bed) x 31 H": a remark between an axis and the next number
_REMARK = re.compile(r"(?<=\b[WDHL])[ \t]*\([a-z][a-z \t]*\)(?=[ \t]*[x×][ \t]*\d)", re.I)
_HINT_RE = re.compile(
    r"[\(\[]?\s*(?<![a-z])(?P<h>[lwdh](?:\s*[x×*/]\s*[lwdh]){1,2})(?![a-z])\s*[\)\]]?", re.I
)
_UNIT_HINT_RE = re.compile(
    r"\(\s*(?P<a>mm|cm|in|inch|inches|ft)\s*\)|"
    r"\bin\s+(?P<b>mm|cm|inches|inch|feet|ft|meters|metres)\b",
    re.I,
)
_IGNORE_KEYWORDS = re.compile(
    r"\b(?:packag\w*|packing|packed|carton|shipping|shipment|gross|boxed|box\s+(?:size|dimensions?))\b",
    re.I,
)
_LABEL_START = re.compile(r"^\s*(?:w|d|h|l|width|depth|height|length)\b", re.I)
_BARE_NUMBER = re.compile(r"^\s*[\d.,\s]*(?:mm|cm|m|in|inch|inches|ft)?\s*$", re.I)

_LABELS = {
    "width": "width", "wide": "width", "w": "width",
    "depth": "depth", "deep": "depth", "d": "depth",
    "height": "height", "high": "height", "h": "height", "ht": "height",
    "length": "length", "long": "length", "l": "length",
    "diameter": "diameter", "dia": "diameter", "ø": "diameter", "⌀": "diameter",
}  # fmt: skip


# ---------- small value types ----------


@dataclass(frozen=True)
class AxisValue:
    cm: Decimal
    assumed: bool = False  # True when the text gave no unit and we assumed centimetres


@dataclass
class _Measure:
    label: str
    value: Decimal
    unit: str | None
    start: int
    end: int
    ranged: bool = False


@dataclass
class ParsedDimensions:
    axes: dict[str, AxisValue] = field(default_factory=dict)
    reasons: list[str] = field(default_factory=list)


@dataclass
class DimensionResult:
    width_cm: Decimal | None = None
    depth_cm: Decimal | None = None
    height_cm: Decimal | None = None
    source: str | None = None  # scraped_spec | parsed_text | category_default
    confidence: str | None = None  # high | medium | low
    reasons: list[str] = field(default_factory=list)


# ---------- helpers ----------


def _num(token: str) -> Decimal:
    if "," in token:
        head, tail = token.split(",", 1)
        token = head + tail if (len(tail) == 3 and len(head) <= 3) else head + "." + tail
    return Decimal(token)


def _canon_unit(raw: str | None) -> str | None:
    if not raw:
        return None
    u = raw.lower()
    if u == "mm" or u.startswith("mill"):
        return "mm"
    if u in ("cm", "cms") or u.startswith("centi"):
        return "cm"
    if u == "m" or u.startswith("met"):
        return "m"
    if u in ("in", "inch", "inches", '"', "″", "”"):
        return "in"
    if u in ("ft", "feet", "foot", "'", "′", "’"):
        return "ft"
    return None


def _canon_label(raw: str) -> str:
    return _LABELS[raw.lower().rstrip(".")]


def _q(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)


def _drop_ignored_clauses(text: str) -> str:
    """Remove packaging/shipping clauses so their sizes are never mistaken for the product's."""
    clauses = re.split(r"[\n\r;|•]+|(?<=[a-z\)])\.\s+(?=[A-Z])", text)
    kept: list[str] = []
    for clause in clauses:
        if not _IGNORE_KEYWORDS.search(clause):
            kept.append(clause)
            continue
        dropping = False
        for piece in re.split(r"(?:(?<!\d),|,(?!\d))", clause):
            if _IGNORE_KEYWORDS.search(piece):
                dropping = True
                continue
            if dropping and (_LABEL_START.match(piece) or _BARE_NUMBER.match(piece)):
                continue  # the rest of a packaging size list: "..., D 95, H 30 cm"
            dropping = False
            kept.append(piece)
    return "\n".join(kept)


def _unit_hint(text: str) -> str | None:
    """A unit announced in the text itself: 'Dimensions (cm):' or 'sizes in inches'."""
    m = _UNIT_HINT_RE.search(text)
    return _canon_unit(m.group("a") or m.group("b")) if m else None


def _order_hint(text: str, start: int, end: int, count: int) -> list[str] | None:
    """Axis order given next to the numbers: '200 x 90 x 80 cm (W x D x H)' or '(L x W x H): ...'."""
    after = _HINT_RE.match(text[end : end + 30].lstrip(" ,:-"))
    candidates = [after.group("h")] if after else []
    line_start = text.rfind("\n", 0, start) + 1
    before = text[max(line_start, start - 60) : start]
    for m in _HINT_RE.finditer(before):
        if not re.search(r"\d", before[m.end() :]) and len(before[m.end() :]) <= 12:
            candidates.append(m.group("h"))
    for raw in candidates:
        letters = [x.lower() for x in re.findall(r"[lwdh]", raw, re.I)]
        if len(letters) == count and len(set(letters)) == count:
            return letters
    return None


def _inherit_units(measures: list[_Measure], text: str) -> None:
    """Unit-less values in a group like 'W 200 x D 90 x H 80 cm' share the group's unit."""
    groups: list[list[_Measure]] = []
    for m in sorted(measures, key=lambda x: x.start):
        if groups and re.fullmatch(r"[^\d.;\n|]{0,14}", text[groups[-1][-1].end : m.start]):
            groups[-1].append(m)
        else:
            groups.append([m])
    for group in groups:
        for i, m in enumerate(group):
            if m.unit:
                continue
            later = next((g.unit for g in group[i + 1 :] if g.unit), None)
            earlier = next((g.unit for g in reversed(group[:i]) if g.unit), None)
            m.unit = later or earlier


_CHAIN_GAP = re.compile(r"\s*(?:x|×|✕|\*|,|/|&|\+|-|and|by|\|)?\s*", re.I)


def _chains(measures: list[_Measure], text: str) -> list[list[_Measure]]:
    """Runs of measures separated only by 'x', ',', '/' ... e.g. '48 L x 30 W x 36 H'."""
    chains: list[list[_Measure]] = []
    for m in sorted(measures, key=lambda x: x.start):
        if chains and _CHAIN_GAP.fullmatch(text[chains[-1][-1].end : m.start]):
            chains[-1].append(m)
        else:
            chains.append([m])
    return chains


def _find_labelled(text: str, hint: str | None) -> list[_Measure]:
    a_hits: list[_Measure] = []
    for m in _A_RE.finditer(text):
        qualifiers = {w.lower() for w in re.split(r"[\s\-]+", m.group("qual") or "") if w}
        if qualifiers & _IGNORED_QUALIFIERS:
            continue
        a_hits.append(_to_measure(m))

    # "number + label" hits. A lone hit needs an explicit unit (or a unit hint in the text), so
    # "3 D printing" or "2 L bottle" is never a size; two or more DIFFERENT labels
    # ("48 L x 30 W x 36 H Inches") are accepted, the unit is inherited from the group.
    b_all = [_to_measure(m) for m in _B_RE.finditer(text)]
    chained = [
        m for chain in _chains(b_all, text) if len({x.label for x in chain}) >= 2 for m in chain
    ]
    b_hits = chained or [m for m in b_all if m.unit or hint]

    if len({m.label for m in a_hits}) >= 2:
        return a_hits
    if len({m.label for m in b_hits}) >= 2:
        return b_hits
    return a_hits or b_hits


def _to_measure(m: re.Match[str]) -> _Measure:
    value = _num(m.group("num"))
    ranged = False
    if m.group("num2"):
        value, ranged = min(value, _num(m.group("num2"))), True
    return _Measure(
        label=_canon_label(m.group("label")),
        value=value,
        unit=_canon_unit(m.group("unit") or m.groupdict().get("unit2")),
        start=m.start("num"),
        end=m.end(),
        ranged=ranged,
    )


def _axis_value(value: Decimal, unit: str | None, hint: str | None) -> AxisValue:
    unit = unit or hint
    if unit:
        return AxisValue(value * _TO_CM[unit], assumed=False)
    return AxisValue(value, assumed=True)


def _axes_from_labels(
    by_label: dict[str, AxisValue], reasons: list[str], *, lies_lengthwise: bool = False
) -> dict[str, AxisValue]:
    width, depth = by_label.get("width"), by_label.get("depth")
    height, length, diameter = (
        by_label.get("height"),
        by_label.get("length"),
        by_label.get("diameter"),
    )
    axes: dict[str, AxisValue] = {}
    if length is not None:  # Length is the long horizontal side -> our width_cm
        if width is not None and depth is None and lies_lengthwise:
            axes["width"], axes["depth"] = width, length  # a bed's length runs away from the wall
        elif width is not None and depth is None:
            # "32 W x 28.5 L": the side called length is the short one, so it runs front to back
            longer, shorter = (length, width) if length.cm >= width.cm else (width, length)
            axes["width"], axes["depth"] = longer, shorter
        elif depth is not None and width is None:
            axes["width"], axes["depth"] = length, depth
        elif width is not None and depth is not None:
            if abs(length.cm - depth.cm) <= Decimal("0.5"):
                axes["width"], axes["depth"] = (
                    width,
                    depth,
                )  # length and depth are the same side, said twice
            else:
                axes["width"], axes["depth"] = length, depth
                reasons.append(R_AMBIGUOUS_AXES)
        else:
            axes["width"] = length
    else:
        if width is not None:
            axes["width"] = width
        if depth is not None:
            axes["depth"] = depth
    if height is not None:
        axes["height"] = height
    if diameter is not None:  # round items are as wide as they are deep
        axes.setdefault("width", diameter)
        axes.setdefault("depth", diameter)
    return axes


@dataclass
class _Positional:
    values: list[AxisValue]
    letters: list[str] | None
    start: int
    end: int


def _find_positional(text: str, hint: str | None) -> list[_Positional]:
    found: list[_Positional] = []
    for m in _C_RE.finditer(text):
        numbers = [g for g in (m.group("n1"), m.group("n2"), m.group("n3")) if g]
        units = [m.group("u1"), m.group("u2"), m.group("u3")][: len(numbers)]
        canon = [_canon_unit(u) for u in units]
        explicit = [u for u in canon if u]
        values_raw = [_num(n) for n in numbers]
        # "2 x 3 cushions" is not a size: unit-less numbers must look like centimetres (>= 10)
        if not explicit and not hint and any(v < 10 for v in values_raw):
            continue
        resolved: list[str | None] = []
        for i, u in enumerate(canon):
            later = next((x for x in canon[i + 1 :] if x), None)
            earlier = next((x for x in reversed(canon[:i]) if x), None)
            resolved.append(u or later or earlier)
        values = [_axis_value(v, u, hint) for v, u in zip(values_raw, resolved, strict=True)]
        letters = _order_hint(text, m.start(), m.end(), len(values))
        found.append(_Positional(values, letters, m.start(), m.end()))
    return found


def _axes_from_positional(
    pos: _Positional,
    placement_type: str | None,
    reasons: list[str],
    *,
    lies_lengthwise: bool = False,
) -> dict[str, AxisValue]:
    if pos.letters:
        names = {"l": "length", "w": "width", "d": "depth", "h": "height"}
        return _axes_from_labels(
            {names[ch]: v for ch, v in zip(pos.letters, pos.values, strict=True)},
            reasons,
            lies_lengthwise=lies_lengthwise,
        )
    if len(pos.values) == 3:
        return dict(zip(AXES, pos.values, strict=True))
    if placement_type == "wall":  # mirrors, wall art: width x height
        return {"width": pos.values[0], "height": pos.values[1]}
    return {"width": pos.values[0], "depth": pos.values[1]}


# ---------- public: parse one piece of text ----------


def parse_dimensions(
    text: str | None, *, placement_type: str | None = None, lies_lengthwise: bool = False
) -> ParsedDimensions:
    """Find dimensions in one text. Values are in cm; unit-less values are marked `assumed`.
    `lies_lengthwise`: for a bed, "length" is front to back, not the long side along the wall."""
    result = ParsedDimensions()
    if not text:
        return result
    text = _REMARK.sub("", _OVERALL.sub(r"\1", _PART_AXIS.sub("", text)))
    text = _drop_ignored_clauses(_AXIS_BAR.sub(" x ", text))
    hint = _unit_hint(text)

    positional = _find_positional(text, hint)
    labelled = _find_labelled(text, hint)
    # A labelled hit that sits inside a positional match is just part of it ("L 200 x 90 x 80")
    labelled = [m for m in labelled if not any(p.start <= m.start < p.end for p in positional)]
    _inherit_units(labelled, text)

    by_label: dict[str, AxisValue] = {}
    for m in labelled:
        if m.value <= 0:
            continue
        value = _axis_value(m.value, m.unit, hint)
        if m.label in by_label:
            if abs(by_label[m.label].cm - value.cm) > Decimal("0.5"):
                _add(result.reasons, R_MULTIPLE_SETS)
            continue
        by_label[m.label] = value
        if m.ranged:
            _add(result.reasons, R_RANGE_VALUE)
    labelled_axes = _axes_from_labels(by_label, result.reasons, lies_lengthwise=lies_lengthwise)

    if len(labelled_axes) >= 2 or not positional:
        result.axes = labelled_axes
    else:  # positional is the base; the labelled values override it
        first = positional[0]
        if any(p.values != first.values for p in positional[1:]):
            _add(result.reasons, R_MULTIPLE_SETS)
        axes = _axes_from_positional(
            first, placement_type, result.reasons, lies_lengthwise=lies_lengthwise
        )
        for axis, value in labelled_axes.items():
            if axis in axes and abs(axes[axis].cm - value.cm) > Decimal(1):
                _add(result.reasons, R_CONFLICT)
            axes[axis] = value
        result.axes = axes

    result.axes = {a: v for a, v in result.axes.items() if v.cm > 0}
    return result


def _add(reasons: list[str], reason: str) -> None:
    if reason not in reasons:
        reasons.append(reason)


# ---------- unit guessing and range checks ----------

Default = dict[str, Decimal]  # axis -> default size in cm


def apply_unit_guess(
    axes: dict[str, AxisValue], default: Default | None
) -> tuple[dict[str, AxisValue], list[str]]:
    """For values that came WITHOUT a unit, decide between cm (default), mm and inches by
    checking which interpretation fits the category's usual size. Ties keep centimetres."""
    assumed = {a: v for a, v in axes.items() if v.assumed}
    if not assumed:
        return axes, []

    def score(factor: Decimal) -> int:
        points = 0
        for axis, v in assumed.items():
            cm = v.cm * factor
            if not (MIN_CM <= cm <= MAX_CM):
                continue
            if default and default.get(axis):
                if RATIO_MIN <= cm / default[axis] <= RATIO_MAX:
                    points += 1
            else:
                points += 1
        return points

    candidates = [
        (Decimal(1), None),
        (Decimal("0.1"), R_UNIT_GUESSED_MM),
        (Decimal("2.54"), R_UNIT_GUESSED_INCHES),
    ]
    best_factor, best_reason, best_score = candidates[0][0], R_UNIT_ASSUMED, score(candidates[0][0])
    for factor, reason in candidates[1:]:
        s = score(factor)
        if s > best_score:
            best_factor, best_reason, best_score = factor, reason, s
    guessed = {
        a: (AxisValue(v.cm * best_factor, assumed=True) if a in assumed else v)
        for a, v in axes.items()
    }
    return guessed, [best_reason]


def out_of_range_axes(values: dict[str, Decimal], default: Default | None) -> list[str]:
    bad = []
    for axis in AXES:
        cm = values.get(axis)
        if cm is None:
            continue
        outside = not (MIN_CM <= cm <= MAX_CM)
        if not outside and default and default.get(axis):
            outside = not (RATIO_MIN <= cm / default[axis] <= RATIO_MAX)
        if outside:
            bad.append(axis)
    return bad


# ---------- public: resolve everything for one product ----------

_DIMENSION_KEY = re.compile(
    r"dimension|size|measure|width|depth|height|length|diameter|(?<![a-z])[wdhl](?![a-z])", re.I
)
_SKIPPED_KEY = re.compile(
    r"packag|packing|packed|carton|shipping|gross|weight|capacity|mattress", re.I
)


def spec_table_text(spec_table: dict[str, str]) -> str:
    """The dimension-related rows of a spec table as 'Key: value' lines."""
    lines = []
    for key, value in spec_table.items():
        if _DIMENSION_KEY.search(key) and not _SKIPPED_KEY.search(key):
            lines.append(f"{key}: {value}")
    return "\n".join(lines)


def resolve_dimensions(
    *,
    spec_table: dict[str, str] | None,
    description: str | None,
    title: str | None,
    default: Default | None,
    placement_type: str | None = None,
    lies_lengthwise: bool = False,
) -> DimensionResult:
    """Combine spec table -> description -> title, then fall back to the category default."""
    reasons: list[str] = []
    found: dict[str, tuple[Decimal, str]] = {}  # axis -> (cm, source)
    uncertain_unit = False

    sources = [
        ("scraped_spec", spec_table_text(spec_table or {})),
        ("parsed_text", description or ""),
        ("parsed_text", title or ""),
    ]
    for source, text in sources:
        if len(found) == len(AXES) or not text.strip():
            continue
        parsed = parse_dimensions(
            text, placement_type=placement_type, lies_lengthwise=lies_lengthwise
        )
        axes, guess_reasons = apply_unit_guess(parsed.axes, default)
        new_axes = {a: v for a, v in axes.items() if a not in found}
        if not new_axes:
            continue
        for axis, value in new_axes.items():
            found[axis] = (value.cm, source)
            uncertain_unit = uncertain_unit or value.assumed
        for reason in parsed.reasons + guess_reasons:
            _add(reasons, reason)

    bad = out_of_range_axes({a: cm for a, (cm, _) in found.items()}, default)
    if bad:
        _add(reasons, f"{R_OUT_OF_RANGE}:{','.join(bad)}")

    missing = [a for a in AXES if a not in found]
    from_default: list[str] = []
    if missing and default:
        for axis in missing:
            if default.get(axis):
                found[axis] = (default[axis], "category_default")
                from_default.append(axis)
        if from_default:
            _add(reasons, f"{R_FROM_DEFAULT}:{','.join(from_default)}")
        missing = [a for a in AXES if a not in found]
    if missing:
        _add(reasons, f"{R_MISSING}:{','.join(missing)}")

    result = DimensionResult(reasons=reasons)
    if not found:
        return result

    for axis, (cm, _) in found.items():
        setattr(result, f"{axis}_cm", _q(cm))

    origins = {src for _, src in found.values()}
    if "category_default" in origins:
        result.source, result.confidence = "category_default", "low"
    else:
        result.source = "parsed_text" if "parsed_text" in origins else "scraped_spec"
        if len(found) < len(AXES):
            result.confidence = "low"
        elif origins == {"scraped_spec"}:
            result.confidence = "high"
        else:
            result.confidence = "medium"
    if uncertain_unit and result.confidence in ("high", "medium"):
        result.confidence = "medium" if result.confidence == "high" else "low"
    if bad:  # a value that cannot be right must never look trustworthy
        result.confidence = "low"
    return result
