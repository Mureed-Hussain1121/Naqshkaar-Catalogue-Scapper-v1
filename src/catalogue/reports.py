"""Data-quality report: what is in the catalogue and how far it can be trusted.

Every number comes straight from the database. The report only covers ACTIVE products unless
a line says otherwise.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

Row = dict[str, Any]

SUSPICIOUS_PRICE_FACTOR = 5  # a price this many times above/below its category's median looks wrong
SUSPICIOUS_MIN_PRODUCTS = 5  # ...but only judge categories with at least this many products
SUSPICIOUS_FLOOR = 100  # any price below this is suspicious on its own


@dataclass
class QualityReport:
    store: str | None = None
    overview: Row = field(default_factory=dict)
    categories: list[Row] = field(default_factory=list)
    suspicious_prices: list[Row] = field(default_factory=list)
    confidence: list[Row] = field(default_factory=list)
    sources: list[Row] = field(default_factory=list)
    confidence_by_category: list[Row] = field(default_factory=list)
    images: Row = field(default_factory=dict)
    reasons: list[Row] = field(default_factory=list)
    models: list[Row] = field(default_factory=list)
    runs: list[Row] = field(default_factory=list)
    latest_run_changes: list[Row] = field(default_factory=list)


def _rows(session: Session, sql: str, params: dict[str, Any]) -> list[Row]:
    return [dict(r._mapping) for r in session.execute(text(sql), params)]


def collect_quality(session: Session, store: str | None = None) -> QualityReport:
    """Run every query of the report. `store` limits it to one store slug."""
    sf = "AND s.slug = :store" if store else ""
    params: dict[str, Any] = {"store": store} if store else {}
    base = "FROM products p JOIN stores s ON s.id = p.store_id"
    report = QualityReport(store=store)

    report.overview = _rows(
        session,
        f"""SELECT count(*) FILTER (WHERE p.is_active) AS active,
                   count(*) FILTER (WHERE NOT p.is_active) AS inactive,
                   count(*) FILTER (WHERE p.is_active AND p.needs_review) AS needs_review,
                   count(*) FILTER (WHERE p.is_active AND p.category_id IS NULL) AS unmapped
            {base} WHERE true {sf}""",
        params,
    )[0]

    report.categories = _rows(
        session,
        f"""SELECT COALESCE(c.name, '(unmapped)') AS category, count(*) AS products,
                   min(p.price) AS price_min,
                   percentile_cont(0.5) WITHIN GROUP (ORDER BY p.price) AS price_median,
                   max(p.price) AS price_max
            {base} LEFT JOIN categories c ON c.id = p.category_id
            WHERE p.is_active {sf} GROUP BY 1 ORDER BY products DESC, category""",
        params,
    )

    report.suspicious_prices = _rows(
        session,
        f"""WITH med AS (
                SELECT p.category_id, count(*) AS n,
                       percentile_cont(0.5) WITHIN GROUP (ORDER BY p.price) AS median
                {base} WHERE p.is_active {sf} GROUP BY p.category_id)
            SELECT p.id, p.title, COALESCE(c.name, '(unmapped)') AS category, p.price, med.median
            {base}
            JOIN med ON med.category_id IS NOT DISTINCT FROM p.category_id
            LEFT JOIN categories c ON c.id = p.category_id
            WHERE p.is_active {sf}
              AND ((med.n >= {SUSPICIOUS_MIN_PRODUCTS}
                    AND (p.price < med.median / {SUSPICIOUS_PRICE_FACTOR}
                         OR p.price > med.median * {SUSPICIOUS_PRICE_FACTOR}))
                   OR p.price < {SUSPICIOUS_FLOOR})
            ORDER BY p.id LIMIT 20""",
        params,
    )

    report.confidence = _rows(
        session,
        f"""SELECT COALESCE(p.dimension_confidence, 'none') AS level, count(*) AS products
            {base} WHERE p.is_active {sf} GROUP BY 1
            ORDER BY array_position(ARRAY['high','medium','low','none'], COALESCE(p.dimension_confidence, 'none'))""",
        params,
    )
    report.sources = _rows(
        session,
        f"""SELECT COALESCE(p.dimension_source, 'none') AS source, count(*) AS products
            {base} WHERE p.is_active {sf} GROUP BY 1 ORDER BY products DESC, source""",
        params,
    )
    report.confidence_by_category = _rows(
        session,
        f"""SELECT COALESCE(c.name, '(unmapped)') AS category, count(*) AS products,
                   count(*) FILTER (WHERE p.dimension_confidence = 'high') AS high,
                   count(*) FILTER (WHERE p.dimension_confidence = 'medium') AS medium,
                   count(*) FILTER (WHERE p.dimension_confidence = 'low') AS low,
                   count(*) FILTER (WHERE p.dimension_confidence IS NULL) AS none
            {base} LEFT JOIN categories c ON c.id = p.category_id
            WHERE p.is_active {sf} GROUP BY 1 ORDER BY products DESC, category""",
        params,
    )

    report.images = _rows(
        session,
        f"""SELECT count(*) AS products,
                   count(*) FILTER (WHERE EXISTS (SELECT 1 FROM product_images i
                       WHERE i.product_id = p.id AND i.is_primary)) AS with_primary,
                   count(*) FILTER (WHERE EXISTS (SELECT 1 FROM product_images i
                       WHERE i.product_id = p.id AND i.is_primary AND i.cloudinary_url IS NOT NULL)) AS primary_uploaded,
                   COALESCE(avg((SELECT count(*) FROM product_images i WHERE i.product_id = p.id)), 0) AS avg_images,
                   count(*) FILTER (WHERE NOT EXISTS (SELECT 1 FROM product_images i
                       WHERE i.product_id = p.id)) AS without_images
            {base} WHERE p.is_active {sf}""",
        params,
    )[0]

    report.reasons = _rows(
        session,
        f"""SELECT split_part(r, ':', 1) AS reason, count(*) AS products
            {base}, unnest(p.review_reasons) AS r
            WHERE p.is_active {sf} GROUP BY 1 ORDER BY products DESC, reason LIMIT 20""",
        params,
    )
    report.models = _rows(
        session,
        f"""SELECT p.model_status AS status, count(*) AS products,
                   count(*) FILTER (WHERE p.needs_model_refresh) AS refresh_requested
            {base} WHERE p.is_active {sf} GROUP BY 1 ORDER BY products DESC, status""",
        params,
    )

    report.runs = _rows(
        session,
        f"""SELECT r.id, s.slug AS store, r.status, r.started_at, r.finished_at, r.urls_found,
                   r.products_new AS new, r.products_updated AS updated,
                   r.products_unchanged AS unchanged, r.products_failed AS failed,
                   r.products_flagged AS flagged, r.notes
            FROM scrape_runs r JOIN stores s ON s.id = r.store_id
            WHERE true {sf} ORDER BY r.id DESC LIMIT 5""",
        params,
    )
    report.latest_run_changes = _rows(
        session,
        f"""WITH latest AS (
                SELECT DISTINCT ON (r.store_id) r.store_id, r.id AS run_id, r.started_at
                FROM scrape_runs r JOIN stores s ON s.id = r.store_id
                WHERE true {sf} ORDER BY r.store_id, r.id DESC)
            SELECT s.slug AS store, latest.run_id,
                   count(*) FILTER (WHERE p.first_seen_at >= latest.started_at) AS new_products,
                   count(*) FILTER (WHERE p.first_seen_at < latest.started_at
                                      AND p.updated_at >= latest.started_at) AS updated_products
            FROM latest JOIN stores s ON s.id = latest.store_id
            LEFT JOIN products p ON p.store_id = latest.store_id
            GROUP BY s.slug, latest.run_id ORDER BY s.slug""",
        params,
    )
    return report


# ---------------------------------------------------------------- rendering


def _pct(part: int, whole: int) -> str:
    return f"{part / whole:.0%}" if whole else "-"


def _money(value: Decimal | None) -> str:
    return "-" if value is None else f"{Decimal(value):,.0f}"


def _table(headers: list[str], rows: list[list[Any]]) -> str:
    if not rows:
        return "_none_\n"
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    lines += ["| " + " | ".join(str(cell) for cell in row) + " |" for row in rows]
    return "\n".join(lines) + "\n"


def _when(value: datetime | None) -> str:
    return value.strftime("%Y-%m-%d %H:%M") if value else "-"


def render_markdown(report: QualityReport, generated_at: datetime) -> str:
    o = report.overview
    active = o.get("active", 0)
    scope = f"store `{report.store}`" if report.store else "all stores"
    out = [
        "# Catalogue quality report",
        "",
        f"Generated {generated_at:%Y-%m-%d %H:%M} for {scope}. Figures cover ACTIVE products unless stated.",
        "",
        "## 1. Overview",
        "",
        _table(
            ["Measure", "Products", "Share of active"],
            [
                ["Active", active, "100%" if active else "-"],
                ["Inactive (no longer listed by the store)", o.get("inactive", 0), "-"],
                ["Need review", o.get("needs_review", 0), _pct(o.get("needs_review", 0), active)],
                ["Category not mapped", o.get("unmapped", 0), _pct(o.get("unmapped", 0), active)],
            ],
        ),
    ]
    if not active:
        out += ["No active products yet. Run a scrape first, for example:", "",
                "    python -m catalogue.cli scrape habitt --limit 20 --category Sofas", ""]  # fmt: skip
        return "\n".join(out)

    out += [
        "## 2. Products and prices by category",
        "",
        _table(
            ["Category", "Products", "Min price", "Median price", "Max price"],
            [
                [
                    r["category"],
                    r["products"],
                    _money(r["price_min"]),
                    _money(r["price_median"]),
                    _money(r["price_max"]),
                ]
                for r in report.categories
            ],
        ),  # fmt: skip
        f"### Prices that look wrong (below {SUSPICIOUS_FLOOR}, or more than {SUSPICIOUS_PRICE_FACTOR}x "
        f"above/below the median of a category with at least {SUSPICIOUS_MIN_PRODUCTS} products)",
        "",
        _table(
            ["Product id", "Title", "Category", "Price", "Category median"],
            [
                [
                    r["id"],
                    str(r["title"])[:50],
                    r["category"],
                    _money(r["price"]),
                    _money(r["median"]),
                ]
                for r in report.suspicious_prices
            ],
        ),  # fmt: skip
        "## 3. Dimensions",
        "",
        "How trustworthy are the sizes? `high` = all three read from the store's spec list, `medium` = read from "
        "free text, `low` = at least one value estimated from a category default, `none` = no size at all.",
        "",
        _table(
            ["Confidence", "Products", "Share"],
            [[r["level"], r["products"], _pct(r["products"], active)] for r in report.confidence],
        ),
        _table(
            ["Source", "Products", "Share"],
            [[r["source"], r["products"], _pct(r["products"], active)] for r in report.sources],
        ),
        "By category:",
        "",
        _table(
            ["Category", "Products", "High", "Medium", "Low", "None", "Low or none"],
            [
                [
                    r["category"],
                    r["products"],
                    r["high"],
                    r["medium"],
                    r["low"],
                    r["none"],
                    _pct(r["low"] + r["none"], r["products"]),
                ]
                for r in report.confidence_by_category
            ],
        ),  # fmt: skip
        "## 4. Images",
        "",
        _images_table(report.images),
        "## 5. Review queue",
        "",
        _table(["Reason", "Products"], [[r["reason"], r["products"]] for r in report.reasons]),
        "## 6. 3D pipeline queue",
        "",
        _table(
            ["model_status", "Products", "Refresh requested"],
            [[r["status"], r["products"], r["refresh_requested"]] for r in report.models],
        ),
        "## 7. Latest runs",
        "",
        _table(
            [
                "Run",
                "Store",
                "Status",
                "Started",
                "Found",
                "New",
                "Updated",
                "Unchanged",
                "Failed",
                "Flagged",
            ],
            [
                [
                    r["id"],
                    r["store"],
                    r["status"],
                    _when(r["started_at"]),
                    r["urls_found"],
                    r["new"],
                    r["updated"],
                    r["unchanged"],
                    r["failed"],
                    r["flagged"],
                ]
                for r in report.runs
            ],
        ),  # fmt: skip
    ]
    notes = [r for r in report.runs if r["notes"]]
    if notes:
        out += (
            ["Notes of the latest runs:", ""]
            + [f"- Run {r['id']} ({r['status']}): {r['notes']}" for r in notes]
            + [""]
        )
    out += [
        "### Changes made by the latest run of each store",
        "",
        _table(
            ["Store", "Run", "New products", "Updated products"],
            [[r["store"], r["run_id"], r["new_products"], r["updated_products"]] for r in report.latest_run_changes],
        ),
    ]  # fmt: skip
    return "\n".join(out)


def _images_table(i: Row) -> str:
    n = i.get("products", 0)
    return _table(
        ["Measure", "Products", "Share"],
        [
            ["With a primary image row", i["with_primary"], _pct(i["with_primary"], n)],
            ["Primary image on Cloudinary", i["primary_uploaded"], _pct(i["primary_uploaded"], n)],
            ["Without any image", i["without_images"], _pct(i["without_images"], n)],
            ["Average images per product", f"{float(i['avg_images']):.1f}", "-"],
        ],
    )
