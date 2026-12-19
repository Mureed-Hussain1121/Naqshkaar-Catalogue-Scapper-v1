"""Which products get a 3D model first: the best of each group in config/targets.yaml.

Only products with nothing left to check are picked. When a group has too few, the report says so
and lists what holds the others back; the bar is never lowered to reach a number.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from catalogue.contract import blocking_reasons
from catalogue.db.models import Category, Product, Store
from catalogue.seed import flatten_categories


@dataclass
class Target:
    product: Product
    store: str
    category: str
    picture_px: int


@dataclass
class Group:
    name: str
    wanted: int
    picked: list[Target] = field(default_factory=list)
    spare: int = 0  # ready, but beyond the number wanted
    held_back: Counter[str] = field(default_factory=Counter)


def pick(session: Session, config_dir: Path) -> list[Group]:
    config = yaml.safe_load((config_dir / "targets.yaml").read_text(encoding="utf-8"))
    published = {c["slug"]: c["published"] for c in flatten_categories(config_dir) if c["is_leaf"]}
    rows = session.execute(
        select(Product, Store.slug, Category.slug)
        .join(Store, Store.id == Product.store_id)
        .join(Category, Category.id == Product.category_id)
        .options(selectinload(Product.images))
        .order_by(Product.id)
    ).all()
    groups = []
    for spec in config["groups"]:
        unknown = set(spec["categories"]) - set(published)
        if unknown:
            raise ValueError(f"targets.yaml: unknown categories {', '.join(sorted(unknown))}")
        group = Group(spec["name"], int(spec["count"]))
        ready: list[Target] = []
        for product, store, slug in rows:
            if slug not in spec["categories"]:
                continue
            why = blocking_reasons(
                product,
                category_published=published[slug],
                minimum_picture_px=int(config["minimum_picture_px"]),
            )
            if why:
                group.held_back.update({r.split(":", 1)[0] for r in why})
                continue
            main = next(i for i in product.images if i.is_primary)
            ready.append(Target(product, store, slug, min(main.width_px or 0, main.height_px or 0)))
        # trusted sizes first, then the sharpest picture; the id keeps the choice repeatable
        ready.sort(
            key=lambda t: (t.product.dimension_confidence != "high", -t.picture_px, t.product.id)
        )
        lines: Counter[str] = Counter()
        for target in ready:
            line = target.product.line_id or target.product.source_product_id
            if len(group.picked) < group.wanted and lines[line] < int(config["per_line"]):
                lines[line] += 1
                group.picked.append(target)
            else:
                group.spare += 1
        groups.append(group)
    return groups


def id_lines(groups: list[Group]) -> str:
    """The picked products, one per line: the id first, then its name for whoever reads the file."""
    return "".join(f"{t.product.id}  {t.product.title}\n" for g in groups for t in g.picked)


def render(groups: list[Group]) -> str:
    total, wanted = sum(len(g.picked) for g in groups), sum(g.wanted for g in groups)
    out = ["# Target products", "", f"{total} of {wanted} picked.", ""]
    for g in groups:
        short = f" ({g.wanted - len(g.picked)} short)" if len(g.picked) < g.wanted else ""
        out += [f"## {g.name}: {len(g.picked)} of {g.wanted}{short}", ""]
        if g.picked:
            out.append("| id | product | category | W x D x H (cm) | price (PKR) | picture |")
            out.append("|---|---|---|---|---|---|")
        for t in g.picked:
            p = t.product
            out.append(
                f"| {p.id} | [{p.title.replace('|', '/')}]({p.product_url}) | {t.category} | "
                f"{p.width_cm} x {p.depth_cm} x {p.height_cm} | {p.price:,.0f} | {t.picture_px} px |"
            )
        if g.spare:
            out += ["", f"{g.spare} more are ready."]
        if g.held_back:
            why = ", ".join(f"{reason} x{n}" for reason, n in g.held_back.most_common())
            out += ["", f"Held back: {why}."]
        out.append("")
    return "\n".join(out)
