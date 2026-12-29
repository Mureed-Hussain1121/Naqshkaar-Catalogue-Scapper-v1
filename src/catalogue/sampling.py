"""Measure how accurate the scraped data really is.

1. `pick_sample` selects random active products and `write_sample_csv` saves them with empty
   columns for a person to fill in after comparing each one with the store's own page.
2. `score_csv` reads the filled-in file and reports the accuracy of each field, with a 95%
   confidence interval, and how accurate sizes are for each confidence level.

The accuracy figures belong in the project report: they are an evaluation of the scraper.
"""

from __future__ import annotations

import csv
import math
import random
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

# columns the scraper fills in
AUTO_COLUMNS = [
    "product_id", "store", "title", "category", "product_url", "image_url",
    "our_width_cm", "our_depth_cm", "our_height_cm", "dimension_source", "dimension_confidence",
    "our_price", "our_currency", "in_stock",
]  # fmt: skip
# columns a person fills in
HUMAN_COLUMNS = [
    "store_width_cm", "store_depth_cm", "store_height_cm", "store_price",
    "dimensions_correct", "price_correct", "category_correct", "image_correct", "notes",
]  # fmt: skip
COLUMNS = AUTO_COLUMNS + HUMAN_COLUMNS
JUDGED = {
    "dimensions_correct": "Dimensions",
    "price_correct": "Price",
    "category_correct": "Category",
    "image_correct": "Main image",
}
_YES = {"y", "yes", "1", "true", "t", "correct", "ok", "x"}
_NO = {"n", "no", "0", "false", "f", "wrong"}
DIMENSION_TOLERANCE_NOTE = (
    "Dimensions count as correct when all three are within about 2 cm of the store's page."
)


class SampleError(ValueError):
    """The sample file cannot be read or has no answers."""


# ---------------------------------------------------------------- creating the sample


def pick_sample(
    session: Session, n: int, *, store: str | None = None, seed: int | None = None
) -> list[dict[str, Any]]:
    """n random active products (all of them if there are fewer). A seed makes it repeatable."""
    sf = "AND s.slug = :store" if store else ""
    params: dict[str, Any] = {"store": store} if store else {}
    ids = [
        r[0]
        for r in session.execute(
            text(
                f"SELECT p.id FROM products p JOIN stores s ON s.id = p.store_id AND s.slug <> 'own' WHERE p.is_active {sf} ORDER BY p.id"
            ),
            params,
        )
    ]
    chosen = sorted(random.Random(seed).sample(ids, min(n, len(ids))))
    if not chosen:
        return []
    rows = session.execute(
        text(
            """SELECT p.id AS product_id, s.slug AS store, p.title, COALESCE(c.name, '(unmapped)') AS category,
                      p.product_url,
                      (SELECT i.source_url FROM product_images i
                        WHERE i.product_id = p.id AND i.is_primary LIMIT 1) AS image_url,
                      p.width_cm AS our_width_cm, p.depth_cm AS our_depth_cm, p.height_cm AS our_height_cm,
                      p.dimension_source, p.dimension_confidence,
                      p.price AS our_price, p.currency AS our_currency, p.in_stock
               FROM products p JOIN stores s ON s.id = p.store_id AND s.slug <> 'own'
               LEFT JOIN categories c ON c.id = p.category_id
               WHERE p.id = ANY(:ids) ORDER BY p.id"""
        ),
        {"ids": chosen},
    )
    return [dict(r._mapping) for r in rows]


def write_sample_csv(rows: list[dict[str, Any]], path: Path) -> None:
    """UTF-8 with a BOM so that Excel shows every character correctly."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=COLUMNS)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: ("" if v is None else v) for k, v in row.items()})


# ---------------------------------------------------------------- scoring


@dataclass
class FieldScore:
    label: str
    answered: int = 0
    correct: int = 0

    @property
    def accuracy(self) -> float | None:
        return self.correct / self.answered if self.answered else None

    @property
    def interval(self) -> tuple[float, float] | None:
        return wilson_interval(self.correct, self.answered)


@dataclass
class SampleScore:
    rows: int = 0
    fields: dict[str, FieldScore] = field(default_factory=dict)
    dimensions_by_confidence: dict[str, FieldScore] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)


def wilson_interval(correct: int, total: int, z: float = 1.96) -> tuple[float, float] | None:
    """95% confidence interval for a proportion (Wilson score). Sound even for small samples."""
    if total == 0:
        return None
    p = correct / total
    denominator = 1 + z * z / total
    centre = (p + z * z / (2 * total)) / denominator
    half = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / denominator
    return max(0.0, centre - half), min(1.0, centre + half)


def parse_answer(value: str | None) -> bool | None:
    """y/yes/1/true -> True, n/no/0/false -> False, empty or anything else -> None."""
    word = (value or "").strip().lower()
    if word in _YES:
        return True
    if word in _NO:
        return False
    return None


def read_sample_csv(path: Path) -> list[dict[str, str]]:
    """Read the file, whatever delimiter Excel saved it with (comma, semicolon or tab)."""
    if not path.exists():
        raise SampleError(f"File not found: {path}")
    raw = path.read_text(encoding="utf-8-sig")
    header = raw.splitlines()[0] if raw.strip() else ""
    delimiter = max(",;\t", key=header.count)
    rows = list(csv.DictReader(raw.splitlines(), delimiter=delimiter))
    missing = [c for c in ("product_id", *JUDGED) if rows and c not in rows[0]]
    if not rows or missing:
        raise SampleError(
            f"{path.name} does not look like a sample-check file (missing columns: {', '.join(missing) or 'all'})."
        )
    return rows


def score_csv(path: Path) -> SampleScore:
    rows = read_sample_csv(path)
    score = SampleScore(rows=len(rows))
    score.fields = {column: FieldScore(label) for column, label in JUDGED.items()}
    for row in rows:
        for column, field_score in score.fields.items():
            answer = parse_answer(row.get(column))
            if answer is None:
                continue
            field_score.answered += 1
            field_score.correct += answer
        dims = parse_answer(row.get("dimensions_correct"))
        if dims is not None:
            level = (row.get("dimension_confidence") or "none").strip().lower() or "none"
            bucket = score.dimensions_by_confidence.setdefault(
                level, FieldScore(f"Dimensions, {level} confidence")
            )
            bucket.answered += 1
            bucket.correct += dims
    if not any(f.answered for f in score.fields.values()):
        raise SampleError("No answers found. Fill the *_correct columns with y or n first.")
    for f in score.fields.values():
        if 0 < f.answered < score.rows:
            missing = score.rows - f.answered
            score.notes.append(
                f"{f.label}: {missing} of {score.rows} row(s) have no answer and are not counted."
            )
    return score


def render_score(score: SampleScore) -> str:
    def line(f: FieldScore) -> str:
        if not f.answered:
            return f"| {f.label} | 0 | - | - |"
        low, high = f.interval  # type: ignore[misc]
        return f"| {f.label} | {f.answered} | {f.correct}/{f.answered} = {f.accuracy:.0%} | {low:.0%} to {high:.0%} |"

    out = [
        "# Sample check: accuracy of the scraped data",
        "",
        f"{score.rows} products were compared by hand with the store's own pages. {DIMENSION_TOLERANCE_NOTE}",
        "The interval is a 95% confidence interval (Wilson): with a small sample it is wide, and that is the honest answer.",
        "",
        "| Field | Checked | Correct | 95% interval |",
        "|---|---|---|---|",
        *[line(f) for f in score.fields.values()],
    ]
    if score.dimensions_by_confidence:
        out += ["", "Are the confidence labels honest? Dimension accuracy per label:", "",
                "| Label | Checked | Correct | 95% interval |", "|---|---|---|---|"]  # fmt: skip
        order = {"high": 0, "medium": 1, "low": 2, "none": 3}
        out += [
            line(f)
            for level, f in sorted(
                score.dimensions_by_confidence.items(), key=lambda kv: order.get(kv[0], 9)
            )
        ]
    out += ["", *[f"Note: {n}" for n in score.notes]]
    return "\n".join(out).rstrip() + "\n"
